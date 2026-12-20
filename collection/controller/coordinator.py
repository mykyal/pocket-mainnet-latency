"""One-use attempt authority, fresh session selection and pinned probe streams."""
import concurrent.futures as cf
import os
from pathlib import Path
import select
import signal
import subprocess
import threading
import time

from protocol import (CLIENT,NAMES,NS,Log,layout,save,hash_obj,encode,decode,mc,ready_ok,
                      digest,need,discover,safe_reply,validated)
from probe_runtime import ClientPool,call_watchdog
from worker import Channel

class Authority:
    """Central reservation serialized before sending any slot grant. Never reopened."""
    def __init__(self,path,d):
        self.planned={('rpc',r['id']) for r in d['rows']}
        self.planned.update(('qualification',i+1) for i in range(d['budget']['qualification_allowance']))
        need(len(self.planned)==d['budget']['total_logical_relay_ceiling'],'ceiling')
        self.given=set()
        self.stop=threading.Event()
        self.lock=threading.RLock()
        self.counts={}
        self.count_lock=threading.Lock()
        self.log=Log(path)

    def reserve(self,group,rid,identity,when):
        key=(group,rid)
        with self.lock:
            need(not self.stop.is_set() and key in self.planned and key not in self.given,'grant_rejected')
            self.log.append(dict(group=group,id=rid,identity=identity,reserved_ns=when))
            self.given.add(key)
            need(not self.stop.is_set(),'stopped')

    def abort(self):
        self.stop.set()


    def progress(self,window,what,total):
        with self.count_lock:
            key=window,what
            count=self.counts.get(key,0)+1
            self.counts[key]=count
        stride=80 if what=='responses' else total
        if total>1000:
            stride=total//(8 if what=='responses' else 10)
        if count==total or count%stride==0:
            print('WINDOW',window,'|',count,'of',total,what,'recorded | verification pending',flush=True)

class StatusProblem(ValueError):
    """Only fixed local strings and optional numeric metadata can leave the validator."""
    def __init__(self,code,age=None):
        super().__init__(code)
        self.code=code
        self.age=age


def status_payload(body):
    """Same chain, freshness and timestamp rules as the pinned probe. Reject ambiguous input."""
    import mainnet_worker as worker
    try:
        value=decode(body)
    except (ValueError,TypeError,RecursionError):
        raise StatusProblem('status_invalid_json') from None
    try:
        result=value['result']
        network=result['node_info']['network']
        info=result['sync_info']
        syncing=info['catching_up']
        height=info['latest_block_height']
        stamp=info['latest_block_time']
    except (KeyError,TypeError):
        raise StatusProblem('status_missing_fields') from None
    if network!='pocket':
        raise StatusProblem('status_wrong_network')
    if syncing is not False:
        raise StatusProblem('status_syncing' if syncing is True else 'status_sync_flag_invalid')
    if type(height) is str and height.isascii() and height.isdigit() and len(height)<=20:
        height=int(height)
    if type(height) is not int or not 0<height<2**64:
        raise StatusProblem('status_invalid_height')
    try:
        timestamp=worker.parse_chain_timestamp(stamp)
    except (ValueError,OverflowError,OSError):
        raise StatusProblem('status_invalid_timestamp') from None
    age=time.time()-timestamp
    if age < -5:
        raise StatusProblem('status_future_block',age)
    if age > 180:
        raise StatusProblem('status_stale_block',age)
    return dict(height=height,chain_age_s=age)


def public_sample(timeout):
    """One public GET. Keep the fixed target, transport allowlist and clocks of the original."""
    import mainnet_worker as worker
    target='https://sauron-rpc.infra.pocket.network/status'
    need(discover.RPC==target,'status_target_changed')
    try:
        p=subprocess.run(['curl','-q','-fsS','--max-time',f'{timeout:.3f}','--max-filesize','1048576',
                          '--write-out','\n%{http_code}',target],stdin=subprocess.DEVNULL,
                         capture_output=True,timeout=timeout+worker.STATUS_PROCESS_MARGIN,env=discover.public_env())
    except subprocess.TimeoutExpired:
        raise worker.ChainTransportError('process_timeout',True) from None
    except (OSError,subprocess.SubprocessError):
        raise worker.ChainTransportError('process_failure',False) from None
    body,sep,suffix=p.stdout.rpartition(b'\n')
    http=int(suffix) if sep and len(suffix)==3 and suffix.isdigit() else 0
    if p.returncode:
        if p.returncode==22 and http in worker.TRANSIENT_HTTP_CODES:
            raise worker.ChainTransportError('http_'+str(http),True)
        if p.returncode in worker.TRANSIENT_CURL_CODES:
            raise worker.ChainTransportError('curl_'+str(p.returncode),True)
        raise worker.ChainTransportError('nonretryable_transport',False)
    if not 200<=http<300:
        raise worker.ChainTransportError('invalid_http_response',False)
    if len(body)>1048576:
        raise StatusProblem('status_oversized')
    return status_payload(body)


def reason_for(exc):
    import mainnet_worker as worker
    if isinstance(exc,(StatusProblem,worker.ChainTransportError)):
        return exc.code
    if type(exc) is ValueError and str(exc) in ('stopped','controller_status_expired',
                                               'controller_status_deadline','status_target_changed'):
        return str(exc)
    return 'status_unclassified'



class ChainChecks:
    """One retry boundary. Its only input from the network is the public status GET."""
    def __init__(self,root,gate,hard_ns):
        self.log=Log(root/'controller-status.jsonl') if root is not None else None
        self.gate=gate
        self.hard_ns=hard_ns
        self.last=None

    def height(self,window,phase):
        import mainnet_worker as worker
        need(not self.gate.stop.is_set(),'stopped')
        # Keep the original three-second first read. A retry can only spend
        # time left on the same lease, never start a new one.
        lease=phase=='pre_reservation'
        start=time.time_ns()
        cutoff=min(start+(3800_000_000 if lease else 10*NS),self.hard_ns-(10*NS if lease else 0))
        mono=time.monotonic_ns()+(cutoff-start)
        def left():
            return min(cutoff-time.time_ns(),mono-time.monotonic_ns())/NS
        sample=None
        def record(ok,exc=None):
            age=sample['chain_age_s'] if sample else getattr(exc,'age',None)
            self.last=dict(kind='controller_status',window=window,phase=phase,
                           started_ns=start,finished_ns=time.time_ns(),ok=ok,attempts=attempts,
                           failures=failures,reason='ok' if ok else reason_for(exc),
                           height=sample['height'] if sample else None,
                           block_age_ms=None if age is None else round(age*1000))
            if self.log is not None:
                self.log.append(self.last)
        failures=[]
        attempts=0
        try:
            for i in range(worker.STATUS_MAX_ATTEMPTS):
                need(not self.gate.stop.is_set(),'stopped')
                budget=min(3.0,left()-worker.STATUS_PROCESS_MARGIN)
                need(budget>=worker.STATUS_MIN_REQUEST,'controller_status_deadline')
                attempts+=1
                try:
                    sample=public_sample(timeout=budget)
                except worker.ChainTransportError as exc:
                    # Codes are literals or numeric curl/HTTP codes generated by
                    # public_sample. Never record subprocess output or arguments.
                    failures.append(exc.code)
                    pause=.1*(i+1)
                    if (not exc.retryable or attempts==worker.STATUS_MAX_ATTEMPTS or
                            left()<pause+worker.STATUS_MIN_REQUEST+worker.STATUS_PROCESS_MARGIN):
                        raise
                    need(not self.gate.stop.wait(pause),'stopped')
                else:
                    break
            need(left()>0 and not self.gate.stop.is_set(),'controller_status_expired')
        except Exception as exc:
            record(False,exc)
            label='before deployment' if phase=='prelaunch' else ('qualification' if window==0 else 'window '+str(window))
            if phase!='observe':
                print('Public status unavailable |',label,'|',phase,'| reads',attempts,
                      '| reason',self.last['reason'],'| block age ms',self.last['block_age_ms'],flush=True)
            raise
        record(True)
        need(left()>0 and not self.gate.stop.is_set(),'controller_status_expired')
        return sample['height']

    def close(self):
        if self.log is not None:
            self.log.close()


class QualificationPool(ClientPool):
    """Same protocol and process ownership as the probe. No pre-existing anchor."""
    def connect(self,name,t,s):
        need(digest(self.binary)==CLIENT and name not in self.launched,'qualification_client')
        self.launched.add(name)
        cfg={'network':'main','app':{'private_key_hex':'','service_id':'eth',
             'suppliers':{'allow':[t['operator']],'allow_hosts':[t['hostname']]}},
             'listeners':[{'addr':'127.0.0.1:8545','service_id':'eth','rpc_type':'json_rpc'}]}
        path=self.directory/(name+'.yaml')
        save(path,cfg)
        env=discover.public_env()
        env.update(POCKET_APP_PRIVATE_KEY=self.key,POCKET_AP_RESEARCH_TIMING='2')
        try:
            p=subprocess.Popen([str(self.binary),'call','--config',str(path),'--network','main',
                             '--service','eth','--rpc-type','json_rpc','--timeout','8s','--research-lines'],
                             stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                             cwd=self.directory,start_new_session=True,bufsize=0,env=env)
            self.children[name]=p
        finally:
            env.clear()
        ch=Channel(p)
        ready=ch.receive(time.monotonic()+10)
        ready_ok(ready,t,s,self.app)
        return ch,ready


def qualify(work,meta,b,pool,authority,clock,read_height):
    """Exactly three signed persistent calls per supplier using the pinned line client."""
    from anchor import qualify as select_anchor
    targets=b['targets']
    session=b['session']
    ledger=Log(work/'qualification.jsonl')
    channels={}
    index=0
    sent={}
    last_height=session['session_start']
    try:
        for n in NAMES:
            with call_watchdog():
                channels[n],ready=pool.connect(n,targets[n],session)
            ledger.append(dict(kind='ready',supplier=n,ready=ready))
        start=clock.now()+NS
        def send(t,method,params,block):
            nonlocal index,last_height
            index+=1
            n=NAMES[(index-1)%4]
            need(t==targets[n] and index<=12,'qualification_order')
            # Only local qualification is compressed. Enforce actual per-supplier
            # dispatch separation independently below. Never catch up the probes.
            slot=start+(index-1)*4*NS
            clock.wait(max(slot,sent.get(n,0)+12*NS))
            checked=clock.now()
            h,checked=read_height()
            need(h>=last_height,'qualification_regression')
            last_height=h
            need(session['session_start']<=h<=session['session_end']-(17 if index<=4 else 5)
                 and 0<=clock.now()-checked<=4*NS and clock.now()+10*NS<meta['hard_ns'],'qualification_lease')
            req=dict(jsonrpc='2.0',id=1000000+index,method=method,params=params)
            identity=hash_obj([meta,b,n,req])
            authority.reserve('qualification',index,identity,clock.now())
            ledger.append(dict(kind='reserved',id=index,request=req,checked_ns=checked,height=h,identity=identity))
            with call_watchdog():
                dispatch=clock.now()
                need(not authority.stop.is_set() and dispatch-checked<=5*NS,'qualification_stop')
                sent[n]=dispatch
                raw,elapsed=channels[n].exchange(dict(RPC=req,Fresh=False,Session=session['session_id'],
                                                      SlotNS=dispatch,CheckedNS=checked,Height=h))
                end=clock.now()
                normalized=req
                if method=='eth_getBlockByNumber':
                    block=mc.block_metadata(raw['response']['result'])
                    need(params[0] in ('finalized',block['number']),'qualification_height')
                    normalized=dict(req,params=[block['number'],False])
                out=validated(raw,elapsed,normalized,t,session,meta['app'],block,'reuse')
                ledger.append(dict(kind='outcome',id=index,reply=safe_reply(raw),record=out,
                                   elapsed_ns=elapsed,dispatch_ns=dispatch,end_ns=end))
                return out['rpc_result']
        decision=[]
        def mark():
            when=clock.now()
            decision.append(when)
            return when/NS
        block,balance=select_anchor(None,b['snapshot'],[targets[n] for n in NAMES],24,send,now=mark)
        need(index==12,'qualification_count')
    finally:
        try:
            pool.close_all()
        finally:
            ledger.close()
    need(pool.exits==dict.fromkeys(NAMES,0),'qualification_child_exit')
    save(work/'anchor.json',dict(block=block,balance=balance,exits=pool.exits,decision_ns=decision[0]))
    return block,balance


class LocalTime:
    now=staticmethod(time.time_ns)

    def wait(self,until):
        if until>self.now():
            time.sleep(max(0,(until-self.now())/NS))


def remote_process(work,node,job):
    from global_mainnet_transport import ssh_options
    ttl=max(1,int((job['rtt_end_ns']-time.time_ns())/NS)+15)
    need(ttl<1200,'host_runtime_bound')
    # systemd kills the entire cgroup even if SSH disappears or a child hangs.
    entry='agent.py'
    command=('sudo -n systemd-run --quiet --wait --pipe --collect --uid=ec2-user '
             '--working-directory=/home/ec2-user/pv2 --property=KillMode=control-group '
             '--property=LimitCORE=0 --property=TimeoutStopSec=5s --property=RuntimeMaxSec='+str(ttl)+'s '
             '/usr/bin/python3 -IB collection/controller/'+entry+' execute '+job['meta']['stage'])
    return subprocess.Popen(['ssh','-T','-o','IdentityAgent=none',*ssh_options(work),'ec2-user@'+node['public_ip'],command],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            start_new_session=True,bufsize=0,env=discover.public_env())
