import os
from pathlib import Path
import resource
import select
import subprocess
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parent))
from protocol import CLIENT,MAX_LINE,NS,Log,ROOT,hash_obj,digest,encode,decode,need,validate_job
from probe_runtime import StatusMonitor
class RegionalStatus(StatusMonitor):
    """Offset the first public poll within a 4-second cycle. No change to lease validity."""
    def __init__(self,session,read,region,job):
        super().__init__(session,read)
        origins=sorted(job['references'])
        # Spread phases relative to the common first slot, not SSH launch order.
        delay_ns=4*NS*origins.index(region)//len(origins)
        self.delay=((job['start_ns']-self.now()+delay_ns)%(4*NS))/NS

    def _run(self):
        if not self.stop.wait(self.delay):
            super()._run()


def write(obj):
    line=encode(obj)+b'\n'
    need(len(line)<MAX_LINE,'event_size')
    sys.stdout.buffer.write(line)
    sys.stdout.buffer.flush()


def read():
    data=sys.stdin.buffer.readline(MAX_LINE)
    need(data.endswith(b'\n'),'controller_unavailable')
    return decode(data)


def check_pipe():
    # Only a permit reply may be on stdin, synchronously read by authorize.
    # Any intervening input (STOP) or EOF cancels this origin.
    need(not select.select([0],[],[],0)[0],'controller_stop')


class Wire:
    def __init__(self,path):
        self.log=Log(path)
        self.chain='0'*64
        self.number=0

    def send(self,event):
        self.chain=hash_obj([self.chain,event])
        self.number+=1
        record=dict(seq=self.number,digest=self.chain,event=event)
        self.log.append(record)
        write(record)

class Clock:
    now=staticmethod(time.time_ns)

    def wait(self,until):
        start=time.monotonic_ns()
        initial=self.now()
        while True:
            check_pipe()
            delta=until-self.now()
            need(abs(self.now()-initial-(time.monotonic_ns()-start))<=NS//20,'clock_step')
            if delta<=0:
                return
            time.sleep(min(delta/NS,.05))


def references(job,region,wire,clock,check=check_pipe,connector=None):
    import socket
    d=validate_job(job,region)

    deadline=job['rtt_end_ns']
    for r in d['rtt']:
        if r['window']!=job['window'] or r['region']!=region:
            continue
        check()
        start=clock.now()
        record=dict(r,started_ns=start,accepted=False,tcp_ns=None)
        if start+4*NS>deadline:
            record['failure_code']='rtt_deadline'
        else:
            try:
                ip=job['references'][r['destination']]
                if connector is None:
                    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as sock:
                        sock.settimeout(3)
                        before=time.perf_counter_ns()
                        sock.connect((ip,443))
                        elapsed=time.perf_counter_ns()-before
                else:
                    elapsed=connector(ip)
                need(type(elapsed) is int and elapsed>0 and clock.now()<=deadline,'rtt')
                record.update(accepted=True,tcp_ns=elapsed)
            except (OSError,ValueError):
                record['failure_code']='rtt_failed'
        wire.send(dict(kind='rtt',record=dict(record,ended_ns=clock.now())))
    wire.send(dict(kind='done',job=hash_obj(job)))


def check_stage(path,expected):
    manifest=decode((path/'files.json').read_bytes())
    need(hash_obj(manifest)==expected and manifest['client']==CLIENT,'manifest')
    for rel,h in manifest.items():
        f=path/rel
        need(not f.is_symlink() and f.resolve().is_relative_to(path) and digest(f)==h,'staging_digest')
    return manifest
