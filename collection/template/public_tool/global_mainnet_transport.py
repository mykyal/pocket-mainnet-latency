"""Global SSH transport; only callable by a separately approved lifecycle runner.
No CLI, no AWS mutation. Never persist application keys. The runner owns cleanup.
"""
import base64, hashlib, ipaddress, json, math, os, re, subprocess, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import discover, launch, mainnet_worker as worker
import global_mainnet_infrastructure as infra
import global_mainnet_lifecycle as life
import mainnet_aws_lifecycle as pilot_aws
from run_mainnet_pilot import audit_batch, FILES
from global_mainnet_resilience import audit_partial, audit_stream

need=infra.require
HERE=Path(__file__).resolve().parent
REMOTE='mainnetpilot'  # reuse proven pilot remote directory on fresh nodes
STAGING_WORKERS=4
SCP_TIMEOUT=300


class StageFailure(ValueError):
    """Allowlisted staging diagnostics: never include command, stdout or stderr."""
    def __init__(self,operation,error_type,timings,total_bytes):
        super().__init__('Global staging operation failed')
        self.operation=operation;self.error_type=error_type;self.timings=dict(timings);self.total_bytes=total_bytes


def node_inventory(nodes):
    expected={(r,k) for r in infra.REGIONS for k in ('probe','reference')}
    need(len(nodes)==62 and {(n['region'],n['role']) for n in nodes}==expected,'Incomplete global node inventory')
    need(len({n['instance_id'] for n in nodes})==62 and len({n['public_ip'] for n in nodes})==62,'Duplicate global node identity')
    for n in nodes:
        need(re.fullmatch(r'i-[0-9a-f]+',n['instance_id']) and ipaddress.IPv4Address(n['public_ip']).is_global,'Invalid node identity')
    return sorted([n for n in nodes if n['role']=='probe'],key=lambda n:n['region']),{n['region']:n['public_ip'] for n in nodes if n['role']=='reference'}


def fingerprint_match(console,scan,ip):
    start='BEGIN SSH HOST KEY FINGERPRINTS'; end='END SSH HOST KEY FINGERPRINTS'
    if start not in console:
        try:console=base64.b64decode(console,validate=True).decode('utf-8',errors='replace')
        except (ValueError,TypeError):return None
    # Accept only fingerprints explicitly labelled ED25519 inside a complete block.
    blocks=re.findall(re.escape(start)+r'(.*?)'+re.escape(end),console,re.S)
    if len(blocks)!=1:return None
    fps={m.group(1) for line in blocks[0].splitlines() if 'ED25519' in line.upper() for m in re.finditer(r'(?<!\S)(SHA256:[A-Za-z0-9+/]{43})(?!\S)',line)}
    if len(fps)!=1:return None
    for line in scan.splitlines():
        parts=line.split()
        if len(parts)!=3 or parts[:2]!=[ip,'ssh-ed25519']:continue
        try:
            blob=base64.b64decode(parts[2],validate=True)
            # SSH wire format: string algorithm, string 32-byte public key.
            if len(blob)!=51 or blob[:15]!=b'\x00\x00\x00\x0bssh-ed25519' or blob[15:19]!=b'\x00\x00\x00\x20':continue
            fp='SHA256:'+base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip('=')
            if fp in fps:return line
        except (ValueError,TypeError):continue
    return None


def ssh_options(work):
    return ['-F','/dev/null','-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','StrictHostKeyChecking=yes','-o','HostKeyAlgorithms=ssh-ed25519','-o','UpdateHostKeys=no','-o','GlobalKnownHostsFile=/dev/null','-o','UserKnownHostsFile='+str(work/'known_hosts'),'-o','ConnectTimeout=8','-o','ServerAliveInterval=10','-o','ServerAliveCountMax=2','-o','ForwardAgent=no','-o','ForwardX11=no','-o','ClearAllForwardings=yes','-i',str(work/'controller_ssh')]


def checked_command(argv,timeout):
    p=subprocess.run(argv,env=discover.public_env(),stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=timeout)
    need(p.returncode==0,'Remote command failed')
    return p.stdout


def authenticate(n,deadline,read=life.aws_read,command=checked_command):
    while time.monotonic()+15<deadline:
        try:
            console=read(n['region'],'ec2','get-console-output','--instance-id',n['instance_id'],'--latest').get('Output') or ''
            scan=command(['ssh-keyscan','-T','5','-t','ed25519',n['public_ip']],10)
            matched=fingerprint_match(console,scan,n['public_ip'])
            if matched:return matched
        except (ValueError,RuntimeError,OSError,subprocess.SubprocessError,KeyError,TypeError):pass
        time.sleep(min(5,max(0,deadline-time.monotonic())))
    raise ValueError('EC2 console host key verification failed')


def parallel_nodes(nodes,fn,workers=16):
    result=[]
    def safe(n):
        try:return {'region':n['region'],'role':n['role'],'ok':True,'result':fn(n)}
        except StageFailure as e:return {'region':n['region'],'role':n['role'],'ok':False,'error_type':e.error_type,'failed_operation':e.operation,'operation_elapsed_s':e.timings,'source_bytes':e.total_bytes}
        except Exception as e:return {'region':n['region'],'role':n['role'],'ok':False,'error_type':type(e).__name__}
    with ThreadPoolExecutor(max_workers=workers) as pool:result=list(pool.map(safe,nodes))
    return result


def validate_smoke(report):
    need(report.get('ready') is True and re.fullmatch(r'3\.\d+\.\d+',report['python_version']) is not None,'Remote smoke test failed')
    need(type(report['height']) is int and report['height']>0 and type(report['timestamp_fraction_digits']) is int and 0<=report['timestamp_fraction_digits']<=9,'Invalid smoke status')
    for k,lo,hi in [('chain_age_s',-5,180),('clock_bound_s',0,.05)]:
        need(type(report[k]) in (int,float) and math.isfinite(report[k]) and lo<=report[k]<=hi,'Invalid smoke timing')
    return {k:report[k] for k in ('ready','python_version','height','timestamp_fraction_digits','chain_age_s','clock_bound_s')}


class Transport:
    def __init__(self,work,out,nodes,plan,deadline,*,read=life.aws_read,command=checked_command,popen=subprocess.Popen,resilient=False):
        self.work=Path(work).resolve();self.out=Path(out).resolve();self.nodes=nodes;self.plan=plan;self.deadline=deadline;self.read=read;self.command=command;self.popen=popen
        self.probes,self.refs=node_inventory(nodes);need(plan['regions']==infra.REGIONS,'Wrong transport regions')
        self.resilient=resilient;self.prepared=False;self.dispatched=set();self.rpc_complete=set();self.rtt_complete=set();self.bin=HERE.parent/'.tools/pocket-ap-mainnet'
    def guard(self,seconds=0):need(time.monotonic()+seconds<self.deadline,'Transport campaign deadline')
    def ssh(self,n,cmd,timeout=60):
        self.guard(timeout);return self.command(['ssh',*ssh_options(self.work),'ec2-user@'+n['public_ip'],cmd],timeout)
    def smoke(self,n):
        s=self.ssh(n,"cd ~/mainnetpilot && python3 -c 'import json; from mainnet_worker import readiness_probe; print(json.dumps(readiness_probe()))'",15)
        return validate_smoke(json.loads(s))
    def stage(self,n):
        files=[HERE/f for f in FILES]+[self.bin]
        total_bytes=sum(p.stat().st_size for p in files)
        timings={}
        def op(name,fn):
            start=time.monotonic()
            try:
                result=fn()
            except Exception as e:
                timings[name]=time.monotonic()-start
                raise StageFailure(name,type(e).__name__,timings,total_bytes) from None
            timings[name]=time.monotonic()-start
            return result
        op('mkdir',lambda:self.ssh(n,'umask 077; mkdir -p ~/mainnetpilot; chmod 700 ~/mainnetpilot'))
        def transfer():
            self.guard(SCP_TIMEOUT)
            return self.command(['scp','-C',*ssh_options(self.work),*[str(p) for p in files],'ec2-user@'+n['public_ip']+':mainnetpilot/'],SCP_TIMEOUT)
        op('scp',transfer)
        def verify():
            got=self.ssh(n,'cd ~/mainnetpilot && chmod 700 pocket-ap-mainnet && sha256sum '+' '.join(p.name for p in files))
            need({a.split()[1]:a.split()[0] for a in got.splitlines()}=={p.name:infra.digest(p) for p in files},'Remote software checksum mismatch')
        op('checksum',verify)
        result=op('smoke',lambda:self.smoke(n))
        return {**result,'operation_elapsed_s':timings,'source_bytes':total_bytes}
    def prepare(self):
        # Caller must have authenticated AWS inventory via lifecycle.verify_node.
        need(not self.prepared and not (self.work/'known_hosts').exists(),'Transport already prepared')
        need(self.bin.is_file() and infra.digest(self.bin)==launch.CLIENT_SHA,'Wrong guarded binary')
        self.guard(600)
        host_deadline=min(self.deadline-300,time.monotonic()+420)
        # Limit concurrent console/API requests; check all fingerprints before trusting any.
        auth=parallel_nodes(self.nodes,lambda n:authenticate(n,host_deadline,self.read,self.command),16)
        infra.write_json(self.out/'host-authentication.json',[{k:v for k,v in r.items() if k!='result'} for r in auth])
        need(all(r['ok'] for r in auth),'Host authentication incomplete')
        with (self.work/'known_hosts').open('x') as f:
            f.write('\n'.join(r['result'] for r in auth)+'\n');f.flush();os.fsync(f.fileno())
        ready_deadline=min(self.deadline-180,time.monotonic()+300)
        # Reuse pilot's actual readiness checks (same bootstrap units and clock limits).
        # Its strict known_hosts verification is retained; no application key involved.
        rows=parallel_nodes(self.nodes,lambda n:pilot_aws.ready(self.work,n,ready_deadline),31)
        infra.write_json(self.out/'readiness.json',rows)
        need(all(r['ok'] and r['result']['ready'] is True for r in rows),'Global readiness failed')
        # Bound simultaneous uploads; checkpoint after every wave, never retry a failed wave.
        staged=[]
        for i in range(0,len(self.probes),STAGING_WORKERS):
            self.guard(SCP_TIMEOUT+60+60+15+5)
            rows=parallel_nodes(self.probes[i:i+STAGING_WORKERS],self.stage,STAGING_WORKERS)
            staged.extend(rows);infra.write_json(self.out/'staging.json',staged)
            for row in rows:
                print('STAGING',row['region'],'PASS' if row['ok'] else 'FAILED '+row.get('failed_operation','unknown')+' '+row.get('error_type','unknown'),flush=True)
            need(all(r['ok'] for r in rows),'Global staging failed')
        need(len(staged)==31,'Global staging incomplete')
        # Three bounded, read-only bursts using same status/clock path as live slots.
        rounds=[]
        for i in range(3):
            self.guard(30);t=time.monotonic()
            batch=parallel_nodes(self.probes,self.smoke,31)
            rounds.append({'round':i+1,'elapsed_s':time.monotonic()-t,'nodes':batch})
            infra.write_json(self.out/'status-load-test.json',rounds)
            need(all(r['ok'] for r in batch),'Read-only status load test failed')
            if i<2:time.sleep(max(0,12-(time.monotonic()-t)))
        self.prepared=True
        return {'authenticated':62,'ready':62,'staged':31,'read_only_smoke_samples':93}
    def dispatch(self,mode,jobs,key=None):
        need(self.prepared and mode in ('rpc','rtt'),'Transport not prepared or invalid mode')
        need(len(jobs)==31 and [j['region'] for j in jobs]==infra.REGIONS,'Invalid batch region coverage')
        j0=jobs[0];w=j0['window'];need((w,mode) not in self.dispatched,'Batch already dispatched; no retries')
        need(w==len(self.rpc_complete)+(1 if mode=='rpc' else 0),'Unexpected window order')
        need(mode=='rpc' or (w,'rpc') in self.dispatched and w in self.rpc_complete,'RTT before successful RPC')
        if mode=='rpc':
            need(all(v in self.rtt_complete for v in range(1,w)),'Previous RTT not dispatched')
            need(isinstance(key,str) and discover.address_from_key(key)==self.plan['application_address'],'Wrong application key')
        else:need(key is None,'RTT must not receive key')
        for j in jobs:
            worker.validate_job(j)
            need(all(j[k]==j0[k] for k in ('campaign','window','application','session','block','start','deadline','targets','regions')) and j['application']==self.plan['application_address'] and j['campaign']==self.work.name,'Batch geometry mismatch')
            expected=[r for r in self.plan['request_schedule'] if r['window']==w and r['region']==j['region']]
            er=[r for r in self.plan['rtt_schedule'] if r['window']==w and r['region']==j['region']]
            need(j['rows']==expected and j['rtt_rows']==er,'Batch differs from reviewed plan')
        now=time.time();end=j0['deadline'] if mode=='rtt' else j0['start']+576+5
        late = now>j0['start']-6 if mode=='rpc' else now+49>end
        if mode=='rtt':need(now>=j0['start']+576,'RTT before RPC interval')
        if late and not self.resilient:raise ValueError('Insufficient dispatch lead')
        self.guard(end-now+5);mono0=time.monotonic();stop=mono0+end-now+5
        rtt_start=now+45 if mode=='rtt' else None
        self.dispatched.add((w,mode))
        # Durable marker precedes process creation. A failed batch cannot be replayed.
        with (self.out/f'{mode}-{w}-dispatch.reserved').open('x') as f:
            f.write('reserved\n');f.flush();os.fsync(f.fileno())
        from campaign_diagnostics import sync_dir
        sync_dir(self.out)
        if late:
            rows=[];reports=[]
            for j in jobs:
                lost,report=audit_partial([],j,mode)
                report.update(transport_error='missed_dispatch_lead',returncode=None)
                rows.extend(lost);reports.append(report)
            infra.write_json(self.out/f'audit-{mode}-{w}.json',reports)
            infra.write_json(self.out/f'eligible-{mode}-{w}.json',rows)
            (self.rpc_complete if mode=='rpc' else self.rtt_complete).add(w)
            return rows
        if self.resilient:return self.dispatch_partial(mode,jobs,key,w,now,mono0,stop,rtt_start)
        processes=[];pool=ThreadPoolExecutor(max_workers=31);futures=[]
        try:
            for n,j in zip(self.probes,jobs):
                path=self.out/f'{mode}-{w}-{j["region"]}.jsonl';stream=path.open('x')
                try:p=self.popen(['ssh',*ssh_options(self.work),'ec2-user@'+n['public_ip'],'ulimit -c 0; python3 -u ~/mainnetpilot/mainnet_worker.py'],env=discover.public_env(),stdin=subprocess.PIPE,stdout=stream,stderr=subprocess.DEVNULL,text=True)
                except BaseException:stream.close();raise
                processes.append((p,stream,path,j))
            for p,_,_,j in processes:
                packet={'mode':mode,'job':j}
                if mode=='rpc':packet['key']=key
                else:packet.update(references=self.refs,rtt_start=rtt_start,rtt_deadline=j['deadline'])
                futures.append(pool.submit(p.communicate,input=json.dumps(packet,allow_nan=False)+'\n'));packet.pop('key',None)
            while True:
                need(time.monotonic()<=stop and time.monotonic()<self.deadline,'Remote batch deadline exceeded')
                need(abs((time.time()-now)-(time.monotonic()-mono0))<=1,'Controller wall clock moved during transport')
                for f in futures:
                    if f.done():f.result()
                need(all(p.poll() in (None,0) for p,*_ in processes),'Worker stopped; no retry')
                if all(f.done() for f in futures):break
                time.sleep(.1)
            result=[]
            for p,s,path,j in processes:
                s.flush();need(p.returncode==0,'Worker failed')
                result+=audit_batch([json.loads(x) for x in path.read_text().splitlines()],j,mode)
            if mode=='rpc':self.rpc_complete.add(w)
            else:self.rtt_complete.add(w)
            return result
        finally:
            for p,*_ in processes:
                if p.poll() is None:p.terminate()
            for p,*_ in processes:
                try:p.wait(timeout=5)
                except subprocess.TimeoutExpired:p.kill();p.wait()
            pool.shutdown(wait=True,cancel_futures=True)
            for p,s,*_ in processes:
                if p.stdin is not None and not p.stdin.closed:p.stdin.close()
                s.close()

    def dispatch_partial(self,mode,jobs,key,w,now,mono0,stop,rtt_start):
        # Called only after the original schedule, host and one-shot dispatch checks.
        processes=[]; spawn_errors={}; pool=ThreadPoolExecutor(max_workers=31)
        def terminate():
            for p,*_ in processes:
                if p.poll() is None:p.terminate()
            until=time.monotonic()+1
            while time.monotonic()<until and any(p.poll() is None for p,*_ in processes):time.sleep(.05)
            for p,*_ in processes:
                if p.poll() is None:p.kill()
            for p,*_ in processes:p.wait()
        try:
            for n,j in zip(self.probes,jobs):
                path=self.out/f'{mode}-{w}-{j["region"]}.jsonl';stream=path.open('x')
                try:p=self.popen(['ssh',*ssh_options(self.work),'ec2-user@'+n['public_ip'],'ulimit -c 0; python3 -u ~/mainnetpilot/mainnet_worker.py'],env=discover.public_env(),stdin=subprocess.PIPE,stdout=stream,stderr=subprocess.DEVNULL,text=True)
                except OSError:
                    stream.close();spawn_errors[j['region']]='spawn_failure';continue
                except BaseException:stream.close();raise
                processes.append((p,stream,path,j))
            futures={}
            for p,_,_,j in processes:
                packet={'mode':mode,'job':j,'resilient':True}
                if mode=='rpc':packet['key']=key
                else:packet.update(references=self.refs,rtt_start=rtt_start,rtt_deadline=j['deadline'])
                futures[j['region']]=pool.submit(p.communicate,input=json.dumps(packet,allow_nan=False)+'\n');packet.pop('key',None)
            inspected=set()
            while not all(f.done() for f in futures.values()):
                need(time.monotonic()<self.deadline,'Campaign deadline exceeded')
                need(abs((time.time()-now)-(time.monotonic()-mono0))<=1,'Controller wall clock moved during transport')
                # Stop hung local SSH clients shortly BEFORE the window deadline;
                # leave margin to parse logs and proceed. Never reissue a job.
                if time.monotonic()>=stop-4:terminate();break
                for p,stream,path,job in processes:
                    region=job['region']
                    if region not in inspected and p.poll() is not None:
                        inspected.add(region)
                        # Review systemic evidence as soon as an individual worker exits.
                        audit_stream(path.read_bytes(),job,mode)
                time.sleep(.15)
            result=[]; reports=[]; by_region={j['region']:(p,s,path) for p,s,path,j in processes}
            for j in jobs:
                region=j['region']; events=[]; error=spawn_errors.get(region); rc=None
                if region in by_region:
                    p,s,path=by_region[region];s.flush();os.fsync(s.fileno());rc=p.poll()
                    try:futures[region].result(timeout=2)
                    except (OSError,subprocess.SubprocessError,TimeoutError):error='ssh_communication_failure'
                    if rc!=0 and error is None:error='worker_exit'
                raw=path.read_bytes() if region in by_region else b''
                rows,report,damage=audit_stream(raw,j,mode)
                if damage:error=damage
                report.update(transport_error=error,returncode=rc)
                reports.append(report);result+=rows
            infra.write_json(self.out/f'audit-{mode}-{w}.json',reports)
            # Persist normalized rows (including missing/rejected) independently of raw JSONL.
            infra.write_json(self.out/f'eligible-{mode}-{w}.json',result)
            if mode=='rpc':self.rpc_complete.add(w)
            else:self.rtt_complete.add(w)
            return result
        finally:
            terminate();pool.shutdown(wait=True,cancel_futures=True)
            for p,s,*_ in processes:
                if p.stdin is not None and not p.stdin.closed:p.stdin.close()
                s.close()
