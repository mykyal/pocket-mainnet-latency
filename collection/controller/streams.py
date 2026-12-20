"""Independent ordered probe streams. A centrally issued ID is permanently consumed."""
import os
import select
import subprocess
import time
import concurrent.futures as cf
from collections import defaultdict
from protocol import (layout,grant,hash_obj,encode,decode,request,Log,save,digest,MAX_LINE,STEP,NS,
                      need,validate_job,NAMES,status_ok,ready_ok,actual)
import evidence as ev
import coordinator as co

LOCAL={'pipe_timeout','round_timeout','lost_stream','startup_failure','no_clean_exit','probe_stopped','inactivity'}
LEASE={'status_unavailable','local_deadline','session_cutoff'}
INTERRUPTED={'outer_watchdog','outer_timeout','closed_pipe','reply_timeout','exchange_failed'}
PREFLIGHT={'chain','block_before','known_before'}


class Trace:
    """Validate a stream in real time and from scratch from the archived journal."""
    def __init__(self,job,region):
        self.job,self.region=job,region
        self.token=hash_obj(job)
        self.b=job['binding']
        self.session=self.b['session']
        self.w=job['window']
        d=validate_job(job,region)
        self.rows=[r for r in d['rows'] if r['window']==self.w and r['region']==region]
        self.tcp=[r for r in d['rtt'] if r['window']==self.w and r['region']==region]
        self.phase='ready'
        self.results={}
        self.refs={}
        self.disabled={}
        self.issued=set()
        self.sent={}
        self.last=job['start_ns']
        self.last_height=self.session['session_start']
        self.exits={}
        self.ready=set()
        self.values=defaultdict(dict)
        self.tainted=set()
        self.terminal=None

    def row(self):
        return self.rows[len(self.results)]

    def permit(self):
        return grant(self.token,self.row(),self.job['end_ns'])

    def complete(self,state,reason,**details):
        row=self.row()
        rid=row['id']
        self.results[rid]=dict(row,state=state,reason=reason,**details)
        self.phase='report' if len(self.results)==len(self.rows) else 'ask'

    def receive(self,x):
        k=x['kind']
        phase=self.phase
        b=self.b
        need(self.terminal is None and phase!='done','after_terminal')
        if k=='stop':
            ev.same(x,dict(kind='stop',reason='probe_stopped'),'stop_code')
            self.terminal='probe_stopped'
            return
        if phase=='ready':
            need(k=='ready' and x['region']==self.region and x['job']==self.token,'start_identity')
            self.ready=set(x['clients'])
            self.disabled=dict(x['inactive'])
            need(self.ready|set(self.disabled)==set(NAMES) and not self.ready.intersection(self.disabled)
                 and self.ready<=set(b['targets']),'startup_set')
            for n in NAMES:
                if n in self.ready:
                    ready_ok(x['clients'][n],b['targets'][n],self.session,self.job['meta']['app'])
                else:
                    need(self.disabled[n]==b['missing'].get(n,'startup_failed'),'wrong_inactive')
            self.phase='ask'
            return
        if phase=='report':
            need(k=='report' and self.ready<=set(x['exits'])<=set(b['targets']) and
                 all(type(rc) is int for rc in x['exits'].values()),'child_report')
            self.exits=x['exits']
            self.phase='rtt'
            return
        if phase=='rtt':
            need(k=='rtt','tcp_order')
            r=self.tcp[len(self.refs)]
            a=x['record']
            ev.same({m:a[m] for m in r},r,'tcp_identity')
            t=a['tcp_ns']
            need(type(a['accepted']) is bool and type(a['started_ns']) is type(a['ended_ns']) is int
                 and self.last<=a['started_ns']<=a['ended_ns'],'tcp_time')
            if a['accepted']:
                need(type(t) is int and 0<t<=a['ended_ns']-a['started_ns']+NS//200 and
                     a['ended_ns']<=self.job['rtt_end_ns'] and 'failure_code' not in a,'tcp_duration')
            else:
                need(t is None and a.get('failure_code') in ('rtt_failed','rtt_deadline'),'tcp_failure')
            self.last=a['ended_ns']
            self.refs[r['id']]=dict(r,tcp_ns=t,accepted=a['accepted'],reason=a.get('failure_code'))
            self.phase='end' if len(self.refs)==len(self.tcp) else 'rtt'
            return
        if phase=='end':
            ev.same(x,dict(kind='done',job=self.token),'wrong_job_end')
            self.phase='done'
            return
        r=self.row()
        n,rid=r['supplier'],r['id']
        first=n not in self.sent
        need(type(x.get('id')) is int and x['id']==rid,'request_order')
        if k in ('skip','unused','unknown','invalid'):
            why=x['reason']
            at=x['observed_ns']
            sent=x['dispatch_ns']
            need(type(at) is int and at>=self.last-NS,'gap_time')
            if k=='skip':
                need(phase=='ask' and sent is None and (why==self.disabled[n] if n in self.disabled else
                     why in LEASE or (why=='no_repeat_target' and r['phase']=='repeat' and
                     ('primary',2) not in self.values[n])),'skip_reason')
                if n not in self.disabled and why in LEASE and (why!='status_unavailable' or r['phase'] in PREFLIGHT):
                    self.disabled[n]='retired'
            elif k=='unused':
                need(sent is None and ((phase=='reserved' and why in LEASE|{'regressed_height'}) or
                     (phase=='outcome' and why=='lease_elapsed')),'unused_reason')
                if why!='status_unavailable' or r['phase'] in PREFLIGHT:
                    self.disabled[n]='retired'
            else:
                need(phase=='outcome' and type(sent) is int and at>=sent and
                     (why in INTERRUPTED if k=='unknown' else why=='invalid_response'),'failure_reason')
                self.check_sent(sent)
                self.last=at
                self.disabled[n]='retired'
                if k=='invalid':
                    self.tainted.add(n)
            self.complete({'skip':'skipped','unused':'unused','unknown':'uncertain','invalid':'rejected'}[k],
                          why,dispatch_ns=sent)
            return
        need(k==phase and n not in self.disabled,'unexpected_or_retired')
        if k=='ask':
            ev.same(x,dict(kind='ask',id=rid),'ask')
            self.issued.add(rid)
            self.phase='reserved'
        elif k=='reserved':
            need(x['permit']==hash_obj(self.permit()) and x['when']>=self.last,'wrong_permit')
            ev.same(x['request'],request(r,self.job['meta']['nonce'],b['block']),'wrong_request')
            status_ok(x['status'],self.session,x['when'],first,self.job['end_ns'])
            need(x['status']['height']>=self.last_height,'regressed_lease')
            self.reservation=x
            self.last_height=x['status']['height']
            self.phase='outcome'
        else:
            need(k=='outcome','outcome_order')
            sent=x['dispatch_ns']
            self.check_sent(sent)
            end=x['ended_ns']
            need(type(end) is int and sent<=end<=min(sent+10*NS,self.job['end_ns']) and
                 end-sent+NS//200>=x['elapsed_ns'],'elapsed')
            v=ev.receipt(x,self.reservation['request'],b['targets'][n],self.session,
                         self.job['meta']['app'],b['block'],'reuse')
            mode=actual(v,first)
            need(x['actual']==mode,'transport_conflict')
            self.last=end
            val=v['rpc_result']
            self.values[n][r['phase'],r['sample']]=val
            if ((r['phase'].startswith('known_') and val!=b['balance']) or
                (r['phase']=='repeat' and val!=self.values[n].get(('primary',2)))):
                self.disabled[n]='control_failed'
                self.tainted.add(n)
            self.complete('reply',None,actual=mode,dispatch_ns=sent,ended_ns=end,
                **{k:v[k] for k in ('response_body_ns','acquired_ns','dns_starts','tls_handshakes',
                                      'first_byte_ns','wrote_ns','connections','writes','reused')})

    def check_sent(self,sent):
        n=self.row()['supplier']
        a=self.reservation
        status_ok(a['status'],self.session,sent,n not in self.sent,self.job['end_ns'])
        need(a['when']<=sent and sent>=self.sent.get(n,0)+STEP*4*NS and
             sent>=max(self.sent.values(),default=0)+STEP*NS,'rate_or_dispatch')
        self.sent[n]=sent

    def terminal_record(self,why):
        need((self.terminal==why if self.terminal else why in LOCAL-{'probe_stopped'} or
              why=='done' and self.phase=='done'),'stream_end')
        return dict(job=self.token,region=self.region,phase=self.phase,reason=why,
                    records=len(self.results),references=len(self.refs),reported_exits=len(self.exits))

    def reconcile(self,grants,why):
        records=[]
        refs=[]
        for i,row in enumerate(self.rows):
            n,rid=row['supplier'],row['id']
            g=grants.pop(('rpc',rid),None)
            x=self.results.get(rid)
            if g:
                need(rid in self.issued and g['identity']==hash_obj(grant(self.token,row,self.job['end_ns']))
                     and self.job['start_ns']<=g['reserved_ns']<self.job['end_ns'],'wrong_authority')
            if x:
                need((g is not None)==(x['state']!='skipped'),'missing_permit')
                if x.get('dispatch_ns') is not None:
                    need(g['reserved_ns']<=x['dispatch_ns']+NS,'grant_after_dispatch')
            else:
                if i==len(self.results) and self.phase=='outcome':
                    need(g,'reserved_without_grant')
                x=dict(row,state='uncertain' if g else 'skipped',reason=why)
            controls=self.values[n]
            before=all((phase,None) in controls for phase in PREFLIGHT)
            valid=before and n not in self.tainted
            complete=valid and all(k in controls for k in [('repeat',2),('block_after',None),('known_after',None)])
            primary=row['phase']=='primary'
            include=valid and primary and x.get('actual')=='warm'
            reason=x['reason']
            if x['state']=='reply':
                if not valid:
                    reason='control_conflict' if n in self.tainted else 'missing_prechecks'
                elif not primary:
                    reason='control'
                elif not include:
                    reason=x['actual']
            records.append(dict(x,reason=reason,controls_ok=valid,full_controls=complete,eligible=include))
        for row in self.tcp:
            refs.append(self.refs.get(row['id'],dict(row,accepted=False,tcp_ns=None,reason=why)))
        return records,refs


class LocalLoss(Exception):
    pass


def stream(proc,job,region,key,root,gate,virtual=False):
    t=Trace(job,region)
    path=root/f'{t.w}-{region}.jsonl'
    copy=Log(path)
    seq=0
    tip='0'*64
    buf=b''
    initial=time.time_ns()
    stamp=time.monotonic_ns()
    limit=stamp+(180*NS if virtual else job['rtt_end_ns']-initial+10*NS)
    last=stamp
    def send(frame):
        view=memoryview(encode(frame)+b'\n')
        end=time.monotonic()+12
        while view:
            need(not gate.stop.is_set(),'cancelled')
            if time.monotonic()>end:
                raise LocalLoss('pipe_timeout')
            if select.select([],[proc.stdin],[],.05)[1]:
                count=os.write(proc.stdin.fileno(),view)
                if not count:
                    raise LocalLoss('lost_stream')
                view=view[count:]
    try:
        if proc is None:
            raise LocalLoss('startup_failure')
        os.set_blocking(proc.stdin.fileno(),False)
        send(dict(job=job,region=region,key=key))
        key=None
        while t.phase!='done':
            need(not gate.stop.is_set(),'cancelled')
            if b'\n' not in buf and select.select([proc.stdout],[],[],.1)[0]:
                b=os.read(proc.stdout.fileno(),65536)
                if not b:
                    raise LocalLoss('lost_stream')
                buf+=b
                need(len(buf)<MAX_LINE+65536,'frame_limit')
            now=time.time_ns()
            mono=time.monotonic_ns()
            if mono>=limit:
                raise LocalLoss('round_timeout')
            if not virtual:
                need(abs(now-initial-(mono-stamp))<NS,'controller_clock_step')
                if mono-last>95*NS:
                    raise LocalLoss('inactivity')
            if b'\n' not in buf:
                continue
            last=mono
            line,buf=buf.split(b'\n',1)
            need(len(line)<MAX_LINE,'oversize')
            env=decode(line)
            x=env['event']
            seq+=1
            tip=hash_obj([tip,x])
            ev.same(env,dict(seq=seq,digest=tip,event=x),'journal_chain')
            copy.append(env)
            t.receive(x)
            if t.terminal:
                raise LocalLoss(t.terminal)
            k=x['kind']
            if k=='ask':
                permit=t.permit()
                at=job['start_ns'] if virtual else time.time_ns()
                if at+10*NS>=job['end_ns']:
                    raise LocalLoss('round_timeout')
                gate.reserve('rpc',x['id'],hash_obj(permit),at)
                send(permit)
            elif not virtual and k in ('outcome','unused','unknown','invalid','skip','rtt'):
                gate.progress(t.w,'TCP' if k=='rtt' else 'requests accounted',4805 if k=='rtt' else 1488)
        need(not buf,'tail_bytes')
        try:
            if proc.wait(timeout=8)!=0:
                raise LocalLoss('no_clean_exit')
        except subprocess.TimeoutExpired:
            raise LocalLoss('no_clean_exit') from None
        need(not proc.stdout.read(1),'extra_stream_data')
        why='done'
    except (BrokenPipeError,LocalLoss) as exc:
        why='lost_stream' if isinstance(exc,BrokenPipeError) else str(exc)
    finally:
        copy.close()
    end=dict(t.terminal_record(why),sha256=digest(path),count=seq,tip=tip)
    save(root/f'stream-{t.w}-{region}.json',end)
    if why!='done':
        print('Round',t.w,'|',region,why,'| saved prefix, continuing',flush=True)
    return end


def coordinate(work,job,probes,key,root,gate,*,factory=None,virtual=False):
    need((job['meta']['source']=='simulation')==virtual and
         (not virtual or (factory is not None and key is None)),'execution_identity')
    need(len(probes)==31 and {n['region'] for n in probes}==set(job['references']),'origin_count')
    def one(node):
        proc=None
        try:
            try:
                proc=(factory or co.remote_process)(work,node,job)
            except (OSError,subprocess.TimeoutExpired):
                proc=None
            return stream(proc,job,node['region'],key,root,gate,virtual)
        except BaseException:
            gate.abort()
            raise
        finally:
            if proc is not None:
                try:
                    proc.stdin.close()
                except BrokenPipeError:
                    pass
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=6)
                proc.stdout.close()
    pool=cf.ThreadPoolExecutor(max_workers=31)
    try:
        futures=[pool.submit(one,n) for n in probes]
        return [f.result() for f in cf.as_completed(futures)]
    except BaseException:
        gate.abort()
        raise
    finally:
        pool.shutdown(wait=True,cancel_futures=True)

