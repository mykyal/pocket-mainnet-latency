"""Six-window collection orchestration core. No standalone live/deployment entry point.
The future lifecycle adapter must supply authenticated nodes, qualified block, live
rate/discovery, audited RPC/RTT batches, a monotonic deadline and cleanup in finally.
"""
import math, re, time, subprocess
from collections import Counter
from global_mainnet_resilience import quality_report, possible_coverage
import launch, pilot_bridge as bridge, mainnet_worker as worker
import plan_mainnet_global as planner
from pilot_bridge import need
from run_mainnet_pilot import audit_batch

RPC_LEAD=60
RPC_SECONDS=576
RTT_BUDGET=300
RTT_LEAD=45
WINDOW_SECONDS=RPC_LEAD+RPC_SECONDS+RTT_BUDGET
TOTAL_ATTEMPTS=8937
QUALIFICATION=9
WINDOW_ATTEMPTS=1488

def price(service, params, ceiling_upokt):
    need(type(ceiling_upokt) is int and ceiling_upokt>0,'Explicit nominal price ceiling required')
    need(service['id']=='eth' and int(params['num_blocks_per_session'])==20,'Unexpected service or session length')
    cu=int(service['compute_units_per_relay']); m=int(params['compute_units_to_tokens_multiplier']); g=int(params['compute_unit_cost_granularity'])
    need(min(cu,m,g)>0,'Invalid pricing')
    need(cu*m*TOTAL_ATTEMPTS<=ceiling_upokt*g,'Nominal global estimate exceeds approved ceiling')
    return {'compute_units':cu,'multiplier':m,'granularity':g,'total_logical_attempts':TOTAL_ATTEMPTS,'nominal_total_pokt':cu*m*TOTAL_ATTEMPTS/g/1e6,'nominal_ceiling_upokt':ceiling_upokt}

def same_or_lower_rate(current, approved):
    for r in (current,approved):
        need(all(type(r[k]) is int and r[k]>0 for k in ('compute_units','multiplier','granularity','nominal_ceiling_upokt')),'Invalid rate record')
        need(r['compute_units']*r['multiplier']*TOTAL_ATTEMPTS<=r['nominal_ceiling_upokt']*r['granularity'],'Nominal global estimate exceeds approved ceiling')
    need(current['nominal_ceiling_upokt']==approved['nominal_ceiling_upokt'] and current['total_logical_attempts']==approved['total_logical_attempts']==TOTAL_ATTEMPTS,'Price approval mismatch')
    need(current['compute_units']*current['multiplier']*approved['granularity']<=approved['compute_units']*approved['multiplier']*current['granularity'],'Relay price increased since approval')

def check_design(plan):
    need(plan['execution_ready'] is False and planner.audit(plan)=={'rpc_attempts':8928,'primary_observations':4464,'repeat_controls':1116,'rtt_attempts':57660,'directed_paths':961,'windows':6,'regions':31,'instances':62},'Wrong global design')
    need(plan['proposed_lifecycle']=={'deployment_count':1,'instance_expiry_minutes':240,'collection_deadline_minutes':210,'rpc_lead_seconds':60,'rtt_lead_seconds':45,'rtt_budget_after_rpc_seconds':300,'max_age_span_hours':6,'execution_unvalidated':True},'Wrong global lifecycle')
    need(plan['max_rpc_window_seconds']==RPC_SECONDS and plan['slot_seconds']==12 and plan['require_distinct_sessions'] is True and plan['block_policy']['fixed_across_windows'] is True,'Wrong scheduling policy')
    need(plan['budget']['total_logical_attempts']==TOTAL_ATTEMPTS and plan['budget']['qualification_attempts']==QUALIFICATION,'Wrong global relay budget')

def choose_session(plan,snap,prior,used,previous_end):
    need(snap['application_address']==plan['application_address'],'Wrong application snapshot')
    inv=next(i for i in snap['inventories'] if i['service_id']=='eth')
    start,end=inv['session_start'],inv['session_end']; height=snap['final_observed_height']; sid=inv['session_id']
    need(type(start) is int and type(end) is int and type(height) is int and end-start==19 and start<=height<=end,'Invalid session geometry')
    need(re.fullmatch('[0-9a-f]{64}',sid),'Invalid session identifier')
    if sid in used or start<=previous_end or end-height<18:return None
    targets=launch.eligible_targets(snap,'eth',plan['selected_domains'],{t['hostname']:t for t in prior})
    return inv,targets

def collect(plan,block,balance,qualified_targets,campaign,approved,read_rate,discover_snapshot,dispatch,checkpoint,deadline,*,preferred_age=24,now=time.time,mono=time.monotonic,sleep=time.sleep,resilient=False,recovered=None,reference_ips=None):
    """Run collection after qualification (exactly 9 reserved calls). Callback contract:
    read_rate() returns freshly validated price; discover_snapshot() returns a live
    consistent discovery; dispatch(mode,jobs) returns already audited observations
    (using pilot audit_batch); checkpoint(name,obj) persists atomically, no overwrite
    of assignments. Caller owns all lifecycle cleanup, including exceptions.
    No retry after dispatch; reservations persist before handing work to transport.
    """
    check_design(plan)
    need(preferred_age in (24,48) and math.isfinite(deadline) and 0<deadline-mono()<=210*60,'Invalid campaign deadline')
    need(approved['total_logical_attempts']==TOTAL_ATTEMPTS,'Wrong approved relay budget')
    b=worker.mc.block_metadata(block); stamp=int(b['timestamp'],16)
    if not recovered:need(preferred_age-1<=(now()-stamp)/3600<=preferred_age+1,'Qualified block age at collection entry outside tolerance')
    need([t['hostname'] for t in qualified_targets]==plan['selected_domains'],'Qualification target mismatch')
    wall0=now(); mono0=mono(); used=set(); prev_end=0; prior=qualified_targets; sid=None; first_start=None
    state={'collection_complete':False,'logical_reserved':QUALIFICATION,'accepted_rpc':0,'accepted_primary':0,'accepted_rtt':0,'windows':[],'block':b}
    def guard(seconds=0):
        need(abs((now()-wall0)-(mono()-mono0))<=1,'Controller wall clock moved during collection')
        need(mono()+max(0,seconds)+10<=deadline,'Insufficient campaign time')
    evidence_rpc=[]; evidence_rtt=[]
    if resilient:state.update(analysis_eligible_primary=0,schedule_complete=False,quality_passed=False)
    completed=0
    if recovered:
        state,evidence_rpc,evidence_rtt=recovered
        completed=len(state['windows'])
        need(state['block']==b and state['logical_reserved']==9+completed*1488,'Recovered reservation mismatch')
        used={v['session_id'] for v in state['windows']}
        need(len(used)==completed,'Repeated recovered session')
        if completed:
            entry=state['windows'][-1]
            sid,prev_end,prior=entry['session_id'],entry['session_end'],entry['targets']
            first_start=state['windows'][0]['start']
            bounds=possible_coverage(quality_report(plan,evidence_rpc,evidence_rtt),completed)
            if completed<6 and not bounds['possible']:
                state['early_stop']='coverage_unattainable'
                checkpoint('coverage-feasibility',bounds)
                checkpoint('collection-progress',state)
                return state
    checkpoint('collection-progress',state)
    for w in range(completed+1,7):
        remaining=(7-w)*WINDOW_SECONDS
        guard(remaining)
        # Read-only polling may retry. No paid work until a fresh session is selected.
        current=None; last_rate_check=None
        while True:
            guard(remaining)
            if last_rate_check is None or mono()-last_rate_check>=30:
                current=read_rate(); same_or_lower_rate(current,approved); last_rate_check=mono(); guard(remaining)
            try:
                snap=discover_snapshot(); candidate=choose_session(plan,snap,prior,used,prev_end)
            except ValueError as exc:
                if any(str(exc).startswith(s) for s in ('Read-only network query failed','Selected hostname not eligible','No compatible HTTPS JSON-RPC operator','Previously pinned endpoint unavailable','Session rolled over','Session changed during discovery')):
                    candidate=None
                else:raise
            except (OSError,subprocess.SubprocessError):candidate=None
            guard(remaining)
            if candidate is not None and mono()-last_rate_check<=30:break
            sleep(8)
        inv,targets=candidate; start=now()+RPC_LEAD; end=start+RPC_SECONDS+RTT_BUDGET
        if first_start is None:first_start=start
        need(end-first_start<=6*3600,'Historical block screening span exceeded')
        guard(end-now())
        jobs=bridge.jobs(plan,snap,b,balance,w,campaign,start,end,previous=prior,previous_session=sid,preferred_age=preferred_age)
        if reference_ips is not None:
            for j in jobs:j['reference_ips']=reference_ips
        need(len(jobs)==31 and [j['region'] for j in jobs]==plan['regions'],'Wrong job inventory')
        need(all(j['targets']==targets and j['block']==b for j in jobs),'Assignment target or block changed')
        for j in jobs:worker.validate_job(j)
        sid=inv['session_id']; used.add(sid); prev_end=inv['session_end']; prior=targets
        checkpoint(f'window-{w}-snapshot',snap); checkpoint(f'window-{w}-jobs',jobs)
        state['logical_reserved']+=WINDOW_ATTEMPTS
        need(state['logical_reserved']<=TOTAL_ATTEMPTS,'Global reservation cap')
        entry={'window':w,'session_id':sid,'session_start':inv['session_start'],'session_end':prev_end,'targets':targets,'start':start,'deadline':end,'rate':current,'status':'rpc_reserved'}
        state['windows'].append(entry); checkpoint('collection-progress',state)
        guard(end-now()); need(resilient or now()<=start-6,'Insufficient RPC dispatch lead')
        rpc=dispatch('rpc',jobs)
        need(len(rpc)==WINDOW_ATTEMPTS and all((resilient and r['accepted'] is False) or (r['accepted'] is True and r['session_id']==sid) for r in rpc),'RPC batch incomplete')
        expected={r['request_template']['id'] for j in jobs for r in j['rows']}
        need({r['request']['id'] for r in rpc}==expected,'RPC batch identity mismatch')
        state['accepted_rpc']+=sum(r['accepted'] for r in rpc); state['accepted_primary']+=sum(r['phase']=='primary' and r['accepted'] for r in rpc)
        if resilient:
            evidence_rpc.extend(rpc);entry['rpc_accepted']=sum(r['accepted'] for r in rpc);entry['primary_eligible']=sum(r['analysis_eligible'] for r in rpc);state['analysis_eligible_primary']+=entry['primary_eligible']
        entry['status']='rpc_complete'; checkpoint('collection-progress',state)
        if resilient:checkpoint('data-quality',quality_report(plan,evidence_rpc,evidence_rtt))
        guard(max(0,end-now())); need(resilient or now()<=start+RPC_SECONDS+5,'RPC batch exceeded its window')
        sleep(max(0,start+RPC_SECONDS-now())); guard(max(0,end-now()))
        need(resilient or now()+RTT_LEAD+4<=end,'Insufficient RTT preparation margin')
        rtt=dispatch('rtt',jobs)
        expected_rtt=Counter((r['region'],r['destination'],r['sample']) for j in jobs for r in j['rtt_rows'])
        need(len(rtt)==9610 and all((resilient or r['accepted'] is True) and r['window']==w for r in rtt) and Counter((r['region'],r['destination'],r['sample']) for r in rtt)==expected_rtt,'RTT batch incomplete')
        guard(); need(resilient or now()<=end+5,'RTT batch exceeded its deadline')
        state['accepted_rtt']+=sum(r['accepted'] for r in rtt)
        if resilient:
            evidence_rtt.extend(rtt);entry['rtt_accepted']=sum(r['accepted'] for r in rtt)
            checkpoint(f'window-{w}-quality',quality_report(plan,evidence_rpc,evidence_rtt));checkpoint('data-quality',quality_report(plan,evidence_rpc,evidence_rtt))
        entry['status']='complete'; checkpoint('collection-progress',state)
        if resilient and w<6:
            bounds=possible_coverage(quality_report(plan,evidence_rpc,evidence_rtt), w)
            checkpoint('coverage-feasibility',bounds)
            if not bounds['possible']:
                state.update(early_stop='coverage_unattainable')
                checkpoint('collection-progress',state)
                return state
    need(len(used)==6 and state['logical_reserved']==TOTAL_ATTEMPTS,'Incomplete schedule')
    if resilient:
        q=quality_report(plan,evidence_rpc,evidence_rtt);checkpoint('data-quality',q)
        state.update(schedule_complete=True,quality_passed=q['passes_coverage_screen'],collection_complete=True)
    else:
        need((state['accepted_rpc'],state['accepted_primary'],state['accepted_rtt'])==(8928,4464,57660),'Incomplete campaign')
        state['collection_complete']=True
    checkpoint('collection-progress',state); return state
