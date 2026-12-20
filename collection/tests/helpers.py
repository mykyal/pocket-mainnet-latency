import os, time, subprocess, sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent.parent/'collection/controller'))
from protocol import NS,NAMES,HOSTS,encode,decode,need
from worker import Channel
from probe import read
from probe_runtime import ClientPool
APP='pokt1'+'x'*38
BASE=1800000000*NS
PRICE='fixture_only'
BALANCE='0x234'
BLOCK=dict(number=hex(10000000-7200),hash='0x'+'1'*64,stateRoot='0x'+'2'*64,
           timestamp=hex(int(BASE/NS)-86400),miner='0x'+'4'*40)


def snapshot(w):
    h=100+20*w
    domains=[]
    for host,letter in zip(HOSTS,'qpzr'):
        op='pokt1'+letter*38
        domains.append(dict(hostname=host,eligible_eth_operators=[op],
                      endpoints=[dict(url='https://'+host,rpc_type='JSON_RPC',operators=[op])]))
    return dict(network='main',schema_version=1,mode='read-only-discovery',application_address=APP,
                services=['eth'],final_observed_height=h,stake=dict(denom='upokt',amount='9999999999'),
                delegated_gateway_count=0,inventories=[dict(service_id='eth',session_id=f'{w+1:064x}',
                         session_start=h,session_end=h+19,observed_height=h,domains=domains)])


class Virtual:
    def __init__(self,start,session,fault=''):
        self.t=start
        self.session=session
        self.fault=fault

    def wait(self,t):
        self.t=max(t,self.t)

    def now(self):
        return self.t

    def at_slot(self,t,r):
        self.wait(t)
        if self.fault=='late':
            self.t+=101000000
        return dict(session_id='f'*64 if self.fault=='session' else self.session['session_id'],
                    height=self.session['session_start'],clock_error_ns=1000,
                    checked_ns=t-(13 if self.fault=='stale' else 1)*NS)

    def close(self):
        pass


class Timed:
    def __init__(self,ch,clock,fault):
        self.channel=ch
        self.clock=clock
        self.fault=fault

    def receive(self,deadline):
        record=self.channel.receive(deadline)
        if self.fault=='supplier':
            record['operator']='pokt1'+'t'*38
        return record

    def exchange(self,payload):
        if self.fault=='crash':
            os._exit(77)
        if self.fault=='hang':
            # Child is deliberately stopped after the reservation.
            self.channel.proc.send_signal(19)
            try:
                return self.channel.exchange(payload,timeout=.2)
            finally:
                self.channel.proc.send_signal(18)
        reply,elapsed=self.channel.exchange(payload)
        self.clock.t+=elapsed+10000
        return reply,elapsed


class FixturePool:
    close=ClientPool.close
    close_all=ClientPool.close_all

    def __init__(self,clock,fault=''):
        self.clock,self.fault=clock,fault
        self.children={}
        self.exits={}

    def open(self,name,t,s,app,block,balance):
        p=subprocess.Popen([sys.executable,'-IB',__file__,'child'],stdin=subprocess.PIPE,
                           stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,bufsize=0,start_new_session=True)
        self.children[name]=p
        p.stdin.write(encode(dict(target=t,session=s,app=app,block=block,balance=balance,fault=self.fault))+b'\n')
        return Timed(Channel(p),self.clock,self.fault)

    def connect(self,n,t,s):
        c=self.open(n,t,s,APP,BLOCK,BALANCE)
        return c,c.receive(time.monotonic()+6)


def child():
    from launch import CONTROL
    spec=read()
    t,s=spec['target'],spec['session']
    def emit(x):
        sys.stdout.buffer.write(encode(x)+b'\n')
        sys.stdout.buffer.flush()
    emit(dict(kind='ready',application=APP,session=s['session_id'],end=s['session_end'],
              operator=t['operator'],url=t['url']))
    index=0
    for line in sys.stdin.buffer:
        index+=1
        x=decode(line)
        req=x['RPC']
        if req['method']=='eth_getBlockByNumber':
            value=dict(BLOCK,number=hex(10000000),timestamp=hex(BASE//NS)) if req['params'][0]=='finalized' else dict(BLOCK,number=req['params'][0])
        elif req['method']=='eth_chainId':
            value='0x1'
        else:
            value=BALANCE if req['params'][0]==CONTROL else '0x0'
        if spec['fault']=='balance' and value==BALANCE:
            value='0xf'
        need(x['Fresh'] is False,'deliberate_fresh')
        reused=index>1
        body=1000 if reused else 3000
        log=(f"app: {APP}\nservice: eth (json_rpc)\nsession: {s['session_id']} (ends at block {s['session_end']})\n"
             f"attempt 1: {t['operator']} in 1ms via {t['url']} -> ok\n"
             f"research_timing_v1 supplier={t['operator']} response_body_ns={body} attempt_ns=4000\n")
        emit(dict(kind='reply',id=req['id'],diagnostics=log,response=dict(jsonrpc='2.0',id=req['id'],result=value),
                  reused=reused,connections=1,writes=1,acquired_ns=100,wrote_ns=200,first_byte_ns=500,
                  dns_starts=int(not reused),tls_handshakes=int(not reused)))



if __name__=="__main__": child()
