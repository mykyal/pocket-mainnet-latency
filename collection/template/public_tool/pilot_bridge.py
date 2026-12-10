"""Validate a launch plan and bind a specific window to fresh session data.
No AWS operations or relays. Used by the future launch controller.
"""
import argparse, copy, hashlib, json, math, re, time
from pathlib import Path
from collections import Counter
import launch
import measurement_contract as mc

def need(ok, msg):
    if not ok: raise ValueError(msg)

def audit(plan, snapshot):
    expected=launch.build_plan(snapshot,plan['service_id'],plan['selected_domains'],plan['seed'],regions=plan['regions'],source=plan['source'])
    expected['created_utc']=plan['created_utc']
    expected['budget']['aws_credit_baseline_usd']=plan['budget']['aws_credit_baseline_usd']
    need(expected==plan,'Plan differs from reproducible schedule or source inventory')
    return {'rpc':len(plan['request_schedule']), 'rtt':len(plan['rtt_schedule']), 'primary':sum(r['phase']=='primary' for r in plan['request_schedule']), 'max_k':plan['max_k']}

def jobs(plan, report, block, balance, window, campaign, start, deadline, previous=None, previous_session=None, preferred_age=24):
    """Caller must authenticate block/known balance by paid qualification, and use fresh discovery.
    This function only binds validated metadata; it does not establish chain truth.
    """
    need(plan['network']=='main' and plan['service_id']=='eth','Only Ethereum MainNet implemented')
    need(report['application_address']==plan['application_address'],'Wrong application')
    n=len(plan['regions']); windows=plan['windows']
    need((n,windows) in ((3,2),(31,6)), 'Unsupported campaign scale')
    need(type(window) is int and 1<=window<=windows and re.fullmatch(r'[a-zA-Z0-9-]{1,100}',campaign),'Invalid window/campaign')
    need((window==1 and previous_session is None) or (window>1 and previous_session is not None and previous is not None),'Missing previous assignment')
    if n==31: need(len(plan['selected_domains'])==3,'Global requires three targets')
    need(math.isfinite(start) and math.isfinite(deadline) and deadline>=start+plan['max_rpc_window_seconds'],'Invalid deadline')
    inv=next(i for i in report['inventories'] if i['service_id']=='eth')
    session={k:inv[k] for k in ('session_id','session_start','session_end')}
    need(re.fullmatch('[0-9a-f]{64}',session['session_id']) and session['session_id']!=previous_session,'Invalid or repeated session')
    need(session['session_end']-report['final_observed_height']>=17,'Insufficient blocks at window binding')
    # Keep original exact advertised URL even if operator changes. Prefer prior operator.
    prior={t['hostname']:t for t in (previous or plan['candidate_targets'])}
    targets=launch.eligible_targets(report,'eth',plan['selected_domains'],prior)
    b=mc.block_metadata(block)
    need(isinstance(balance,str) and mc.QUANTITY.fullmatch(balance) and int(balance,16)>0,'Known account must be nonzero')
    need(preferred_age in (24,48),'Unsupported block age')
    age=(start-int(b['timestamp'],16))/3600
    need(preferred_age-1<=age and (deadline-int(b['timestamp'],16))/3600<=preferred_age+7,'Block age outside qualified span plus one-hour tolerance')
    return [dict(schema_version=1,campaign=campaign,window=window,region=r,regions=plan['regions'],application=plan['application_address'],service='eth',client_sha256=plan['client_sha256'],targets=targets,session=session,block=b,known_account=plan['block_policy']['known_account'],known_balance=balance.lower(),start=start,deadline=deadline,preferred_age=preferred_age,rows=[x for x in plan['request_schedule'] if x['window']==window and x['region']==r],rtt_rows=[x for x in plan['rtt_schedule'] if x['window']==window and x['region']==r]) for r in plan['regions']]

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--plan',required=True); p.add_argument('--snapshot',required=True); a=p.parse_args()
    plan=json.loads(Path(a.plan).read_text()); snapshot=json.loads(Path(a.snapshot).read_text()); print(json.dumps(audit(plan,snapshot),indent=2)); print('PASS: exact schedule regeneration; no network calls')
if __name__=='__main__': main()
