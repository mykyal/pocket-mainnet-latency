"""Prepare each EC2 identity independently. Every SSH/SCP session uses a verified pin."""
import base64
import concurrent.futures as cf
import hashlib
import math
import os
from pathlib import Path
import re
import subprocess
import threading
import time

import discover
import global_mainnet_infrastructure as infra
import global_mainnet_transport as transport
import mainnet_aws_lifecycle as pilot
from campaign_diagnostics import Fault, fault, load, process_failure, sync_dir, write_json


ED_PREFIX = b'\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20'
BEGIN = 'BEGIN SSH HOST KEY FINGERPRINTS'
END = 'END SSH HOST KEY FINGERPRINTS'


def command(argv, timeout):
    if timeout <= 0:
        raise Fault(Path(argv[0]).name,'deadline')
    p = subprocess.run(argv, env=discover.public_env(), stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=timeout)
    if p.returncode and argv[0]=='ssh-keyscan' and p.returncode==1 and not p.stdout.strip():
        raise Fault('ssh-keyscan','no_key_returned',status=p.returncode,retryable=True)
    if p.returncode:
        raise process_failure(Path(argv[0]).name,p.returncode,p.stderr)
    return p.stdout


def console_fingerprint(output):
    if not isinstance(output,str) or not output.strip():
        raise Fault('console','console_empty',retryable=True)
    if BEGIN not in output:
        try:
            output=base64.b64decode(output.strip(),validate=True).decode('utf8',errors='replace')
        except ValueError:
            pass
    if BEGIN not in output or END not in output:
        raise Fault('console','fingerprint_block_pending',retryable=True)
    blocks=re.findall(BEGIN+'(.*?)'+END,output,re.S)
    if len(blocks)!=1 or output.count(BEGIN)!=1 or output.count(END)!=1:
        raise Fault('console','ambiguous_console_block')
    lines=[line for line in blocks[0].splitlines() if '(ED25519)' in line.upper()]
    if not lines:
        raise Fault('console','no_ed25519_in_completed_block')
    # Ignore unrelated log prefixes. Require the key length, entire digest and typed key line.
    matches=[re.search(r'(?<!\S)256\s+(SHA256:[A-Za-z0-9+/]{43})\s+.*\(ED25519\)\s*$', line,re.I)
             for line in lines]
    if len(matches)!=1 or not matches[0]:
        raise Fault('console','malformed_ed25519_line')
    return matches[0][1]


def authenticate_once(n, read, run=command, timeout=10):
    reply=read(n['region'],'ec2','get-console-output','--instance-id',n['instance_id'],'--latest')
    if reply.get('InstanceId') != n['instance_id']:
        raise Fault('console','console_instance_identity')
    expected=console_fingerprint(reply.get('Output'))
    ip=n['public_ip']
    scan=run(['ssh-keyscan','-T','5','-t','ed25519',ip],timeout)
    lines={line for line in scan.splitlines() if line.strip() and not line.startswith('#')}
    if not lines:
        raise Fault('ssh-keyscan','scan_empty',retryable=True)
    if len(lines)!=1:
        raise Fault('ssh-keyscan','ambiguous_scanned_keys')
    fields=lines.pop().split()
    if len(fields)!=3 or fields[:2]!=[ip,'ssh-ed25519']:
        raise Fault('ssh-keyscan','unexpected_scan_identity')
    try:
        blob=base64.b64decode(fields[2],validate=True)
    except ValueError:
        raise Fault('ssh-keyscan','malformed_public_key') from None
    if len(blob)!=51 or not blob.startswith(ED_PREFIX):
        raise Fault('ssh-keyscan','malformed_public_key')
    actual='SHA256:'+base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip('=')
    if actual!=expected:
        raise Fault('authenticate','fingerprint_mismatch')
    return ' '.join(fields)


def bounded(operation, node, limit, attempts, action, journal, pause=5):
    for i in range(1,attempts+1):
        start=time.monotonic()
        if start>=limit:
            err=Fault(operation,'deadline')
            journal.record(operation,node['region'],node.get('role','region'),i,start,err)
            raise err
        try:
            result=action(limit-start)
        except Exception as exc:
            err=fault(operation,exc)
            journal.record(operation,node['region'],node.get('role','region'),i,start,err,source=err.operation)
            if not err.retryable or i==attempts:
                raise err from None
            time.sleep(min(pause,max(0,limit-time.monotonic())))
        else:
            journal.record(operation,node['region'],node.get('role','region'),i,start)
            return result


class HostPreparation:
    def __init__(self,work,nodes,deadline,read,journal,binary,*,challenge=False):
        self.work,self.nodes,self.deadline,self.read,self.journal=work,nodes,deadline,read,journal
        self.lock=threading.Lock()
        self.upload_slots=threading.BoundedSemaphore(4)
        self.auth_slots=threading.BoundedSemaphore(16)
        self.pins={}
        self.challenge=challenge
        self.withheld=False
        self.probe_staged=threading.Event()

    def pin(self,n,line):
        receipt=self.work/n['region']/(n['role']+'-pin.json')
        value={'instance_id':n['instance_id'],'line':line}
        with self.lock:
            if receipt.exists() and load(receipt)!=value:
                raise Fault('pin','verified_key_changed')
            write_json(receipt,value)
            self.pins[n['public_ip']]=line
            path=self.work/'known_hosts'
            tmp=self.work/'known_hosts.new'
            with tmp.open('w') as f:
                f.write('\n'.join(sorted(self.pins.values()))+'\n')
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp,path)
            sync_dir(self.work)

    def ssh(self,n,cmd,timeout):
        return command(['ssh',*transport.ssh_options(self.work),'ec2-user@'+n['public_ip'],cmd],timeout)

    def prepare(self):
        results=[]; failures=[]
        with cf.ThreadPoolExecutor(max_workers=len(self.nodes)) as pool:
            fs={pool.submit(self.prepare_one,n):n for n in self.nodes}
            for f in cf.as_completed(fs):
                n=fs[f]
                try:results.append(f.result())
                except Exception as exc:
                    err=fault('host_preparation',exc)
                    failures.append(dict(region=n['region'],role=n['role'],operation=err.operation,code=err.code))
        return sorted(results,key=lambda x:(x['region'],x['role'])),failures
