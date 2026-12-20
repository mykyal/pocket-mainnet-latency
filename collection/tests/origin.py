"""Synthetic child processes. This file cannot run a paid job."""
import os
import sys
from pathlib import Path
import subprocess
sys.path.insert(0,str(Path(__file__).resolve().parent))
import helpers as sim
from protocol import NS,need,validate_job
from probe import Wire,read,references
import agent

def start(root,node,job,fault):
    place=root/f"host-{job['window']}-{node['region']}"
    place.mkdir()
    if fault=='startup':
        raise OSError('fake ssh')
    return subprocess.Popen([sys.executable,'-IB',__file__,fault],cwd=place,stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,stderr=None,start_new_session=True,bufsize=0)


def simulate(fault):
    f=read()
    j,r=f['job'],f['region']
    need(j['meta']['source']=='simulation' and f['key'] is None,'simulation_only')
    s=j['binding']['session']
    rows={x['id']:x for x in validate_job(j,r)['rows'] if x['window']==j['window'] and x['region']==r}
    seq=list(rows)
    class Clock(sim.Virtual):
        counter=0
        permanent=False
        stall=0
        def current(self):
            if self.now()<self.stall:
                raise ValueError('status_unavailable')
            return dict(session_id=s['session_id'],height=s['session_start']+min(5,(self.t-j['start_ns'])//(60*NS)),
                        checked_ns=self.now()-NS//4,clock_error_ns=500)
    clock=Clock(j['start_ns']+NS,s)
    class Pool(sim.FixturePool):
        def open(self,name,*args):
            if fault=='start_client' and name=='Kalorius':
                raise TimeoutError()
            c=super().open(name,*args)
            c.proc=c.channel.proc
            exchange=c.exchange
            def call(payload):
                i=seq.index(payload['RPC']['id'])
                if i==17:
                    if fault=='timeout': raise TimeoutError('outer_watchdog')
                    if fault=='pipe': raise ValueError('closed_pipe')
                    if fault=='crash': os._exit(22)
                data,elapsed=exchange(payload)
                if i==17:
                    if fault=='reconnect': data.update(reused=False,tls_handshakes=1)
                    if fault=='ambiguous': data.update(tls_handshakes=1)
                    if fault=='mismatch': data.update(diagnostics='wrong')
                    if fault=='slow':
                        clock.t+=8*NS
                        elapsed+=8*NS
                if i==25 and fault=='repeat':
                    data['response']['result']='0x3'
                if i==41 and fault=='positive':
                    data['response']['result']='0x1'
                return data,elapsed
            c.exchange=call
            return c
    class Output(Wire):
        def send(self,x):
            if x['kind']=='reserved' and fault=='forged':x['permit']='f'*64
            if x['kind']=='reserved' and fault=='wrong_session':x['status']['session_id']='a'*64
            super().send(x)
            if x['kind']=='ask' and x['id']==seq[17]:
                if fault=='stale':clock.stall=clock.now()+17*NS
                if fault=='delay':clock.t+=3*NS
                if fault=='crash_ask':os._exit(3)
            if x['kind']=='reserved' and x['id']==seq[17] and fault=='disk':
                clock.t+=14*NS
    out=Output(Path('journal.jsonl'))
    def tcp(ip):
        clock.counter+=1
        clock.t+=120000
        if fault=='tcp' and clock.counter==7:raise OSError('synthetic TCP loss')
        return 100000
    try:
        agent.measure(j,r,out,Pool(clock),clock,clock)
        references(j,r,out,clock,connector=tcp)
    finally:
        out.log.close()

if __name__=='__main__':
    simulate(sys.argv[1])

