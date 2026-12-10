"""Pure audit of incomplete global worker streams. No live execution or network I/O.
Accepted means protocol/timing-valid; analysis_eligible means controls permit use.
Missing or failed rows are represented separately, never imputed or silently retried.
"""
import math, json
from collections import Counter,defaultdict
import measurement_contract as mc
from pilot_bridge import need
from mainnet_worker import MAX_LATE, MAX_CLOCK_ERROR

REQUIRED_CONTROLS={'chain','block_before','known_before','known_after','block_after'}
SYSTEMIC_FATAL={'paid_integrity','application_key_mismatch','client_checksum','wrong_chain_or_syncing','invalid_chain_status_schema','invalid_chain_timestamp','unspecified'}

def identity(row,mode):
    return row['request_template']['id'] if mode=='rpc' else (row['destination'],row['sample'])

def audit_partial(events,j,mode,*,legacy=False):
    """Audit complete JSON events (truncated tail handled by transport). Fail closed
    on contradictory identity, duplicated reservation, or invalid accepted evidence.
    Historical legacy streams may lack explicit skips/end after an abort.
    """
    expected=j['rows'] if mode=='rpc' else j['rtt_rows']; index={identity(r,mode):r for r in expected}
    got={}; skips={}; reserved=set(); end=False; fatal=None; target={t['hostname']:t for t in j['targets']}
    for x in events:
        kind=x['kind']; need(not end and fatal is None,'Events after terminal record')
        if kind=='end':
            need(x=={'kind':'end','mode':mode,'count':len(expected),'complete':True,'window':j['window'],'region':j['region']},'Invalid completion record')
            end=True; continue
        if kind=='fatal':
            fatal=x['failure_code']; need(legacy or fatal not in SYSTEMIC_FATAL,'Unsafe worker failure'); continue
        if kind=='reserved':
            k=x['request_id']; need(mode=='rpc' and k in index and k not in reserved and k not in got and k not in skips and x['window']==j['window'] and x['region']==j['region'],'Invalid reservation'); reserved.add(k);continue
        need(kind in (mode,'skipped'),'Unknown worker event'); k=identity(x,mode)
        need(k in index and k not in got and k not in skips,'Unexpected or duplicate observation'); e=index[k]
        need(all(x.get(a)==v for a,v in e.items()),'Observation schedule mismatch')
        if kind=='skipped':
            need(k not in reserved and (mode!='rpc' or x['request_id']==k),'Skipped reserved observation'); skips[k]=x['failure_code']; continue
        need(type(x['accepted']) is bool,'Invalid acceptance flag')
        if mode=='rpc':
            need(k in reserved and x['request']==mc.bind_request(e['request_template'],j['block']),'RPC reservation/request mismatch')
            need(x.get('observed_attempts',0)<=1,'Multiple observed paid attempts')
            need(x.get('failure_reason')!='application_or_service','Application/service attribution failure')
            if x['accepted']:
                t=target[e['hostname']]; slot=j['start']+e['offset_seconds']; h=x['pre_call_height']; b=x['clock_bound_s']; actual=x['launch_epoch']
                need(x['session_id']==x['expected_session']==j['session']['session_id'] and x['operator']==t['operator'] and x['endpoint']==t['url'] and x['observed_attempts']==x['timing_markers']==1 and x['exit_code']==0,'RPC attribution mismatch')
                need(x['scheduled_epoch']==slot and math.isfinite(b) and 0<=b<=MAX_CLOCK_ERROR and 0<=actual-slot<=MAX_LATE and actual+10<=j['deadline'] and j['session']['session_start']<=h<=j['session']['session_end']-5,'RPC timing/session mismatch')
                need(all(type(x[a]) is int for a in ('response_body_ns','attempt_ns','program_ns')) and 0<x['response_body_ns']<=x['attempt_ns']<=x['program_ns'],'RPC timing evidence invalid')
                v=x['rpc_result']; phase=e['phase']
                if phase=='chain': need(v=='0x1','Wrong Ethereum chain')
                elif phase in ('block_before','block_after'):need(mc.block_metadata(v)==mc.block_metadata(j['block']),'Wrong historical block')
                else:
                    need(isinstance(v,str) and mc.QUANTITY.fullmatch(v),'Invalid balance result')
                    if phase in ('known_before','known_after'):need(v==j['known_balance'],'Wrong known balance')
        elif x['accepted']:
            need(type(x['rtt_ms']) in (int,float) and math.isfinite(x['rtt_ms']) and x['rtt_ms']>0,'Invalid RTT value')
            if 'reference_ips' in j:
                need(x.get('destination_ip')==j['reference_ips'][e['destination']] and j['start']+576<=x['started_epoch']<=x['ended_epoch']<=j['deadline'],'RTT identity/timing mismatch')
        got[k]=x
    if end:need(set(got)|set(skips)==set(index) and (mode!='rpc' or reserved==set(got)),'Incomplete completed worker stream')
    observations=[]; by_host=defaultdict(list)
    for k,e in index.items():
        if k in got:
            r=dict(got[k]); r['observation_status']='valid' if r['accepted'] else 'rejected'
        else:
            r={**e,'kind':mode,'accepted':False,'observation_status':'skipped' if k in skips else 'missing','failure_reason':skips.get(k,'reserved_without_result' if k in reserved else 'no_record')}
            if mode=='rpc':r['request']=mc.bind_request(e['request_template'],j['block'])
            else:r['rtt_ms']=None
        r['analysis_eligible']=r['accepted'] if mode=='rtt' else False
        observations.append(r)
        if mode=='rpc':by_host[e['hostname']].append(r)
    if mode=='rpc':
        for host,rows in by_host.items():
            phases={r['phase'] for r in rows if r['accepted'] and r['phase'] in REQUIRED_CONTROLS}
            invalid_identity=any(r.get('failure_reason') in ('operator_or_endpoint','session','application_or_service','chain_id','fixed_block_mismatch','known_balance_mismatch') for r in rows)
            eligible=phases==REQUIRED_CONTROLS and not invalid_identity
            prim={r['pair']:r for r in rows if r['phase']=='primary' and r['accepted']}
            bad_pairs={r['pair'] for r in rows if r['phase']=='repeat' and (r.get('failure_reason')=='repeat_balance_mismatch' or (r['accepted'] and (r['pair'] not in prim or r['rpc_result']!=prim[r['pair']]['rpc_result'])))}
            for r in rows:
                r['analysis_eligible']=bool(eligible and r['accepted'] and r['phase']=='primary' and r['pair'] not in bad_pairs)
                if r['phase']=='primary' and r['accepted'] and not r['analysis_eligible']:r['analysis_exclusion']='supplier_controls' if not eligible else 'repeat_disagreement'
    return observations,{'region':j['region'],'window':j['window'],'mode':mode,'end_record':end,'fatal_code':fatal,'reserved':len(reserved),'status_counts':dict(Counter(r['observation_status'] for r in observations)),'eligible':sum(r['analysis_eligible'] for r in observations)}


def audit_stream(raw,job,mode,*,legacy=False):
    """A damaged JSON line quarantines this stream. Explicit safety evidence still propagates."""
    events=[]; damaged=False; tail=False
    for line in raw.splitlines(keepends=True):
        if not line.endswith(b'\n'):
            tail=True;break
        try:event=json.loads(line)
        except (UnicodeError,json.JSONDecodeError):
            damaged=True;continue
        if not isinstance(event,dict):
            damaged=True;continue
        if not legacy:
            need(not (event.get('kind')=='fatal' and event.get('failure_code') in SYSTEMIC_FATAL),'Unsafe worker failure')
            need(not (event.get('kind')=='rpc' and (event.get('observed_attempts',0)>1 or event.get('failure_reason')=='application_or_service')),'Unsafe worker failure')
        events.append(event)
    rows,report=audit_partial([] if damaged else events,job,mode,legacy=legacy)
    if damaged:
        for row in rows:row['failure_reason']='corrupt_worker_stream'
    return rows,report,('corrupt_worker_stream' if damaged else 'truncated_tail' if tail else None)


def quality_report(plan,rpc,rtt):
    """Proposed conservative coverage screen, not a proof of model identifiability.
    Compare to planned denominators, including windows never dispatched.
    """
    primary=Counter((r['hostname'],r['region'],r['window']) for r in rpc if r['phase']=='primary' and r['analysis_eligible'])
    paths=Counter((r['region'],r['destination'],r['window']) for r in rtt if r['analysis_eligible'])
    cells=[{'hostname':h,'region':r,'windows_with_6_of_8':sum(primary[h,r,w]>=6 for w in range(1,7)),'eligible_primary':sum(primary[h,r,w] for w in range(1,7))} for h in plan['selected_domains'] for r in plan['regions']]
    routes=[{'origin':a,'destination':b,'windows_with_8_of_10':sum(paths[a,b,w]>=8 for w in range(1,7)),'valid_samples':sum(paths[a,b,w] for w in range(1,7))} for a in plan['regions'] for b in plan['regions']]
    n=sum(primary.values()); m=sum(paths.values()); n_total=plan['budget']['primary_observations'] if 'primary_observations' in plan['budget'] else sum(r['phase']=='primary' for r in plan['request_schedule']);m_total=len(plan['rtt_schedule'])
    checks={'primary_90_percent':10*n>=9*n_total,'rtt_90_percent':10*m>=9*m_total,'every_supplier_region_4_windows':all(c['windows_with_6_of_8']>=4 for c in cells),'every_path_4_windows':all(c['windows_with_8_of_10']>=4 for c in routes)}
    return {'eligible_primary':n,'planned_primary':n_total,'valid_rtt':m,'planned_rtt':m_total,'checks':checks,'passes_coverage_screen':all(checks.values()),'supplier_region_cells':cells,'directed_paths':routes,'note':'Proposed coverage screen only; missingness, cache effects and model identifiability require separate analysis.'}

def possible_coverage(quality, completed):
    remaining=6-completed
    cells=[(r['hostname'],r['region']) for r in quality['supplier_region_cells'] if r['windows_with_6_of_8']+remaining<4]
    paths=[(p['origin'],p['destination']) for p in quality['directed_paths'] if p['windows_with_8_of_10']+remaining<4]
    upper_primary=quality['eligible_primary']+remaining*744
    upper_rtt=quality['valid_rtt']+remaining*9610
    return dict(completed_windows=completed,upper_primary=upper_primary,upper_rtt=upper_rtt,
                impossible_cells=cells,impossible_paths=paths,
                possible=upper_primary>=4018 and upper_rtt>=51894 and not cells and not paths)
