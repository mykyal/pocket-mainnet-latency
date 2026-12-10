"""Revalidate assignments and retained evidence before advancing an interrupted campaign."""
import datetime as dt
import json
import re
import time

import global_mainnet_controller as control
import global_mainnet_resilience as audit
import launch
import mainnet_worker as worker
import measurement_contract as mc
import pilot_bridge as bridge
from campaign_diagnostics import Fault, load, write_json

PLAN_SHA='__LOCAL_PLAN_SHA256__'


def qualification(q,plan):
    need=mc.need
    s=q['session'];t=q['targets'];b=mc.block_metadata(q['block']);v=q['known_balance']
    need(q['complete'] is True and q['budget']==len(q['cases'])==9 and q['preferred_age']==24,'Incomplete qualification')
    need([x['hostname'] for x in t]==plan['selected_domains'] and
         [x['url'] for x in t]==[x['url'] for x in plan['candidate_targets']],'Qualification target mismatch')
    need(re.fullmatch('[0-9a-f]{64}',s['session_id']) and s['session_end']-s['session_start']==19,'Qualification session')
    need(mc.QUANTITY.fullmatch(v) and int(v,16)>0,'Invalid qualified balance')
    when=dt.datetime.fromisoformat(q['cases'][3]['started_utc']).timestamp()
    need(23<=((when-int(b['timestamp'],16))/3600)<=25,'Qualified block age')
    for i,row in enumerate(q['cases']):
        target=t[i%3]; method='eth_getBalance' if i>=6 else 'eth_getBlockByNumber'
        params=['finalized',False] if i<3 else [b['number'],False] if i<6 else [launch.CONTROL,b['number']]
        need(row['request']==dict(jsonrpc='2.0',id=i+1,method=method,params=params)
             and row['accepted'] is True and row['status']=='accepted' and row['target']==target
             and row['exit_code']==0 and row['observed_attempts']==row['timing_markers']==1
             and 0<row['response_body_ns']<=row['attempt_ns']
             and row['operator']==target['operator'] and row['endpoint']==target['url']
             and row['session_id']==s['session_id'] and s['session_start']<=row['pre_call_height']<=s['session_end']-5,
             'Qualification evidence mismatch')
        if i<3:need(int(mc.block_metadata(row['rpc_result'])['number'],16)>=int(b['number'],16),'Unfinalized block')
        elif i<6:need(mc.block_metadata(row['rpc_result'])==b,'Block disagreement')
        else:need(row['rpc_result']==v,'Balance disagreement')
    return b,v,t


def verify_jobs(plan,jobs,snapshot,anchor,campaign,w,prior,used,previous_end,refs=None):
    b,balance,_=anchor
    candidate=control.choose_session(plan,snapshot,prior,used,previous_end)
    mc.need(candidate is not None,'Ineligible assigned session')
    first=jobs[0]
    mc.need(first['deadline']==first['start']+control.RPC_SECONDS+control.RTT_BUDGET,'Window duration')
    expected=bridge.jobs(plan,snapshot,b,balance,w,campaign,first['start'],first['deadline'],
                         previous=prior,previous_session=next(iter(used)) if w>1 else None)
    if refs is not None:
        for j in expected:j['reference_ips']=refs
    mc.need(jobs==expected,'Assigned jobs differ from qualified plan and snapshot')
    for job in jobs:worker.validate_job(job)
    return first['session'],first['targets']


def events(raw):
    lines=raw.splitlines(keepends=True)
    if lines and not lines[-1].endswith(b'\n'):lines.pop()
    return [json.loads(s) for s in lines]


def recover(out,plan,anchor,refs,campaign,deadline):
    prior=anchor[2];used=set();previous_end=0
    state=dict(collection_complete=False,schedule_complete=False,quality_passed=False,
               accepted_rpc=0,accepted_primary=0,accepted_rtt=0,analysis_eligible_primary=0,
               logical_reserved=9,windows=[],block=anchor[0])
    rpc=[];rtt=[];gap=False
    for w in range(1,7):
        file=out/f'window-{w}-jobs.json'
        snap=out/f'window-{w}-snapshot.json'
        if not file.exists():
            if snap.exists() or any(out.glob(f'*-{w}-dispatch.reserved')) or any(out.glob(f'*-{w}-*.jsonl')):
                raise Fault('recover','assignment_commit_incomplete')
            gap=True;continue
        if gap:raise Fault('recover','noncontiguous_assignments')
        jobs=load(file);session,prior=verify_jobs(plan,jobs,load(snap),anchor,campaign,w,prior,used,previous_end,refs)
        sid=session['session_id'];used.add(sid);previous_end=session['session_end']
        # Other SSH children might have survived their parent. Close the assigned interval before reading.
        delay=max(0,jobs[0]['deadline']+10-time.time())
        if time.monotonic()+delay>=deadline:raise Fault('recover','campaign_time_exhausted')
        if delay:time.sleep(delay)
        counts={}
        for mode,allrows in [('rpc',rpc),('rtt',rtt)]:
            batch=[]
            for j in jobs:
                log=out/f'{mode}-{w}-{j["region"]}.jsonl'
                if log.exists() and not (out/f'{mode}-{w}-dispatch.reserved').is_file():
                    raise Fault('recover','missing_dispatch_reservation')
                rows,_,_=audit.audit_stream(log.read_bytes() if log.exists() else b'',j,mode)
                batch.extend(rows)
            normalized=out/f'eligible-{mode}-{w}.json'
            if normalized.exists() and load(normalized)!=batch:
                raise Fault('recover','normalized_raw_disagreement')
            if not normalized.exists():write_json(normalized,batch)
            allrows.extend(batch);counts[mode]=sum(x['accepted'] for x in batch)
        state['windows'].append(dict(window=w,session_id=sid,session_start=session['session_start'],
                                     session_end=previous_end,targets=prior,start=jobs[0]['start'],
                                     deadline=jobs[0]['deadline'],status='audited_after_restart',
                                     rpc_accepted=counts['rpc'],rtt_accepted=counts['rtt']))
        state['logical_reserved']+=1488
    if not used:return None
    state.update(accepted_rpc=sum(x['accepted'] for x in rpc),accepted_primary=sum(x['accepted'] and x['phase']=='primary' for x in rpc),
                 accepted_rtt=sum(x['accepted'] for x in rtt),analysis_eligible_primary=sum(x['analysis_eligible'] for x in rpc))
    return state,rpc,rtt

