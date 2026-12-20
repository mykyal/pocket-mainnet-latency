"""One independent probe per region and session."""
import os
from pathlib import Path
import resource
import sys
import time
sys.path.insert(0,str(Path(__file__).resolve().parent))
from protocol import (ROOT,STEP,NS,NAMES,CLIENT,need,save,hash_obj,request,grant,validate_job,
                      ready_ok,validated,safe_reply,status_ok,actual)
from probe import Wire,Clock,RegionalStatus,check_stage,check_pipe,read,write,references
from probe_runtime import ClientPool,pocket_status_reader,call_watchdog


def status(monitor,clock,session,first,job,check):
    end=min(clock.now()+16*NS,job['end_ns']-10*NS)
    while clock.now()<end:
        check()
        try:
            sample=monitor.current()
            status_ok(sample,session,clock.now(),first,job['end_ns'])
            return sample
        except ValueError as exc:
            if str(exc)=='session_cutoff' or monitor.permanent:
                return 'session_cutoff'
            if str(exc) not in ('status_unavailable','expired_or_stepped_status','status_age'):
                raise
            clock.wait(min(end,clock.now()+NS//4))
    return 'local_deadline' if clock.now()+10*NS>=job['end_ns'] else 'status_unavailable'


def measure(job,region,wire,pool,monitor,clock,check=check_pipe):
    d=validate_job(job,region)
    b=job['binding']
    session=b['session']
    app=job['meta']['app']
    digest=hash_obj(job)
    channels={}
    ready={}
    retired=dict(b['missing'])
    last={}
    second={}
    next_call=job['start_ns']
    high=session['session_start']
    try:
        for name in NAMES:
            if name in retired:
                continue
            check()
            target=b['targets'][name]
            try:
                with call_watchdog():
                    c=pool.open(name,target,session,app,b['block'],b['balance'])
                    r=c.receive(time.monotonic()+9)
                    ready_ok(r,target,session,app)
                channels[name]=c
                ready[name]=r
            except (ValueError,TimeoutError,OSError) as exc:
                if str(exc) in ('client_digest_changed','target_pin','session_shape','child_identity'):
                    raise
                retired[name]='startup_failed'
        wire.send(dict(kind='ready',job=digest,region=region,clients=ready,inactive=dict(retired)))
        for row in d['rows']:
            if row['region']!=region or row['window']!=job['window']:
                continue
            name,rid=row['supplier'],row['id']
            def gap(kind,why,dispatch=None):
                wire.send(dict(kind=kind,id=rid,reason=why,dispatch_ns=dispatch,observed_ns=clock.now()))
            check()
            if name in retired:
                gap('skip',retired[name])
                continue
            first=name not in last
            if row['phase']=='repeat' and name not in second:
                gap('skip','no_repeat_target')
                continue
            target=max(next_call,last.get(name,0)+4*STEP*NS)
            if target+10*NS>=job['end_ns']:
                gap('skip','local_deadline')
                retired[name]='retired'
                continue
            clock.wait(target)
            sample=status(monitor,clock,session,first,job,check)
            if isinstance(sample,str):
                gap('skip',sample)
                if sample!='status_unavailable' or row['phase'] in ('chain','block_before','known_before'):
                    retired[name]='retired'
                continue
            req=request(row,job['meta']['nonce'],b['block'])
            wire.send(dict(kind='ask',id=rid))
            with call_watchdog(10):
                answer=read()
            permit=grant(digest,row,job['end_ns'])
            need(answer==permit,'invalid_permit')
            sample=status(monitor,clock,session,first,job,check)
            if isinstance(sample,str):
                gap('unused',sample)
                if sample!='status_unavailable' or row['phase'] in ('chain','block_before','known_before'):
                    retired[name]='retired'
                continue
            if sample['height']<high:
                gap('unused','regressed_height')
                retired[name]='retired'
                continue
            high=sample['height']
            when=clock.now()
            wire.send(dict(kind='reserved',id=rid,permit=hash_obj(permit),when=when,status=sample,request=req))
            check()
            sent=clock.now()
            try:
                status_ok(sample,session,sent,first,job['end_ns'])
            except ValueError:
                gap('unused','lease_elapsed')
                retired[name]='retired'
                continue
            last[name]=sent
            next_call=sent+STEP*NS
            # This timestamp is for local delivery to Go. Waiting for the controller is outside the measurement.
            payload=dict(RPC=req,Fresh=False,Session=session['session_id'],SlotNS=sent,
                         CheckedNS=sample['checked_ns'],Height=sample['height'])
            c=channels[name]
            try:
                with call_watchdog():
                    raw,elapsed=c.exchange(payload)
                ended=clock.now()
                need(sent<=ended<=min(job['end_ns'],sent+10*NS),'outer_timeout')
            except (TimeoutError,ValueError,OSError) as exc:
                why=str(exc) if str(exc) in ('reply_timeout','outer_watchdog','closed_pipe','outer_timeout') else 'exchange_failed'
                gap('unknown',why,sent)
                retired[name]='retired'
                pool.close(c)
                continue
            try:
                result=validated(raw,elapsed,req,b['targets'][name],session,app,b['block'],'reuse')
                observed=actual(result,first)
                safe=safe_reply(raw)
            except (ValueError,KeyError,AttributeError,TypeError,OverflowError):
                gap('invalid','invalid_response',sent)
                retired[name]='retired'
                continue
            val=result['rpc_result']
            if row['phase']=='primary' and row['sample']==2:
                second[name]=val
            if ((row['phase'].startswith('known_') and val!=b['balance']) or
                (row['phase']=='repeat' and val!=second[name])):
                retired[name]='control_failed'
            wire.send(dict(kind='outcome',id=rid,dispatch_ns=sent,ended_ns=ended,
                           elapsed_ns=elapsed,reply=safe,actual=observed))
    finally:
        try:
            pool.close_all()
        finally:
            monitor.close()
    wire.send(dict(kind='report',exits=pool.exits))


def main():
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    mode,expected=sys.argv[1:]
    check_stage(ROOT,expected)
    if mode=='smoke':
        import subprocess
        proc=subprocess.run([str(ROOT/'client'),'call','--help'],stdin=subprocess.DEVNULL,capture_output=True,timeout=10)
        need(proc.returncode==0 and b'research-lines' in proc.stdout+proc.stderr,'missing_client_protocol')
        # Height is checked on the actual session before every dispatch.
        write(dict(ready=True,now=time.time_ns(),stage=expected,client=CLIENT))
        return
    need(mode=='execute','mode')
    frame=read()
    job,region,key=frame['job'],frame['region'],frame.pop('key')
    validate_job(job,region)
    m=job['meta']
    need(m['source']=='validated_measurements' and m['stage']==expected and
         job['start_ns']-NS<=time.time_ns()<job['end_ns'],'job_gate')
    folder=ROOT/('round-'+str(job['window']))
    folder.mkdir(mode=0o700)
    save(folder/'job.json',job)
    wire=Wire(folder/'journal.jsonl')
    try:
        pool=ClientPool(ROOT/'client',CLIENT,key,m['app'],folder/'clients')
        key=None
        monitor=RegionalStatus(job['binding']['session'],pocket_status_reader(region),region,job).start()
        measure(job,region,wire,pool,monitor,Clock())
        references(job,region,wire,Clock())
    except BaseException:
        try:
            wire.send(dict(kind='stop',reason='probe_stopped'))
        finally:
            raise
    finally:
        wire.log.close()


if __name__=='__main__':
    try:
        main()
    except BaseException:
        sys.exit(1)

