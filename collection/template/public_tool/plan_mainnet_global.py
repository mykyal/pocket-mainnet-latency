#!/usr/bin/env python3
"""Build a global MainNet measurement design only. No network, relays, AWS or Terraform calls."""
import argparse, datetime as dt, hashlib, json, os, random, re, secrets, zipfile
from collections import Counter
from pathlib import Path
from launch import eligible_targets, need, CONTROL, BLOCK, CLIENT_SHA

def build_global_plan(report,service,hosts,seed,regions,source='completed-pilot-snapshot'):
    targets=eligible_targets(report,service,hosts)
    need(len(regions)==31 and len(set(regions))==31 and all(re.fullmatch(r'[a-z]{2}(?:-[a-z]+)+-[0-9]+',r) for r in regions),'Global requires 31 distinct AWS regions')
    need(re.fullmatch(r'[a-f0-9]{32}',seed),'Invalid schedule seed')
    addr_seen=set(); requests=[]; rtt=[]; rid=0
    def address(*parts):
        a='0x'+hashlib.sha256(('|'.join([seed,*map(str,parts)])).encode()).hexdigest()[:40]
        need(a not in addr_seen and a!=CONTROL,'Generated address collision'); addr_seen.add(a); return a
    for w in range(1,7):
        for ri,region in enumerate(regions):
            phases={}
            for host in hosts:
                warm=address(w,region,host,'warm')
                primary=[address(w,region,host,i) for i in range(1,9)]
                rows=[('chain',None,'eth_chainId',[]),('block_before',None,'eth_getBlockByNumber',[BLOCK,False]),('known_before',None,'eth_getBalance',[CONTROL,BLOCK]),('warmup',None,'eth_getBalance',[warm,BLOCK])]
                for i,a in enumerate(primary,1):
                    rows.append(('primary',i,'eth_getBalance',[a,BLOCK]))
                    if i in (2,6): rows.append(('repeat',i,'eth_getBalance',[a,BLOCK]))
                rows.extend([('known_after',None,'eth_getBalance',[CONTROL,BLOCK]),('block_after',None,'eth_getBlockByNumber',[BLOCK,False])])
                phases[host]=rows
            slot=0
            for step in range(16):
                offset=(ri+w-1+step)%len(hosts)
                for host in hosts[offset:]+hosts[:offset]:
                    phase,pair,method,params=phases[host][step]; rid+=1
                    requests.append({'window':w,'region':region,'hostname':host,'slot':slot,'offset_seconds':slot*12,'phase':phase,'pair':pair,'request_template':{'jsonrpc':'2.0','id':rid,'method':method,'params':params}}); slot+=1
            rng=random.Random(f'{seed}|rtt|{w}|{region}')
            for sample in range(1,11):
                order=list(regions); rng.shuffle(order)
                for dest in order: rtt.append({'window':w,'region':region,'destination':dest,'sample':sample})
    inv=next(x for x in report['inventories'] if x['service_id']==service)
    return {'schema_version':1,'mode':'planning-only','execution_ready':False,'source':source,'created_utc':dt.datetime.now(dt.timezone.utc).isoformat(),'network':'main','application_address':report['application_address'],'service_id':service,'adapter':'ethereum','client_sha256':CLIENT_SHA,'selected_domains':hosts,'candidate_targets':targets,'selection_session':{k:inv[k] for k in ('session_id','session_start','session_end','observed_height')},'regions':regions,'instances':2*len(regions),'max_k':3,'seed':seed,'windows':6,'require_distinct_sessions':True,'minimum_blocks_at_window_start':17,'minimum_blocks_before_each_call':5,'slot_seconds':12,'max_client_timeout_seconds':8,'max_process_timeout_seconds':10,'max_rpc_window_seconds':16*len(hosts)*12,'rtt_after_rpc':True,'block_policy':{'fixed_across_windows':True,'preferred_initial_age_hours':24,'fallback_initial_age_hours':48,'screen_span_hours':6,'require_finalized_and_hash_state_root_agreement':True,'block':None,'known_account':CONTROL},'budget':{'rpc_attempts':len(requests),'rtt_attempts':len(rtt),'primary_observations':sum(r['phase']=='primary' for r in requests),'nominal_rpc_cost_pokt':round(len(requests)*0.000290447576,12),'assumed_pokt_per_relay':0.000290447576,'rate_source':'previous eth qualification estimate; refresh before execution','aws_credit_baseline_usd':None,'qualification_relays_not_included':True},'request_schedule':requests,'rtt_schedule':rtt,'unresolved':['fresh historical block qualification and separate budget','fresh eligible session and pinned operator at each window','clock checks and deadline enforcement','infrastructure apply/cleanup integration','live worker validation']}

def audit(plan):
    regions=plan['regions']; hosts=plan['selected_domains']; rows=plan['request_schedule']; rtt=plan['rtt_schedule']
    need(len(rows)==8928 and len(rtt)==57660 and len(hosts)==3,'Unexpected global budget')
    need(len({r['request_template']['id'] for r in rows})==len(rows),'Duplicate request IDs')
    prim={(r['window'],r['region'],r['hostname'],r['pair']):r for r in rows if r['phase']=='primary'}
    need(len(prim)==4464 and len({r['request_template']['params'][0] for r in prim.values()})==4464,'Primary collision')
    warm=[r['request_template']['params'][0] for r in rows if r['phase']=='warmup']
    need(len(set(warm+[r['request_template']['params'][0] for r in prim.values()]))==5022,'Warm-up collision')
    repeat=[r for r in rows if r['phase']=='repeat']
    need(len(repeat)==1116,'Repeat budget')
    for r in repeat:
        p=prim[(r['window'],r['region'],r['hostname'],r['pair'])]
        need(p['request_template']['params']==r['request_template']['params'] and p['slot']<r['slot'],'Wrong repeat pairing')
    counts=Counter((r['window'],r['region'],r['hostname'],r['phase']) for r in rows)
    expected={'chain':1,'block_before':1,'known_before':1,'warmup':1,'primary':8,'repeat':2,'known_after':1,'block_after':1}
    need(counts==Counter({(w,g,h,p):n for w in range(1,7) for g in regions for h in hosts for p,n in expected.items()}),'Unbalanced RPC schedule')
    slots=Counter((r['window'],r['region'],r['slot']) for r in rows)
    need(slots==Counter({(w,g,i):1 for w in range(1,7) for g in regions for i in range(48)}) and all(r['offset_seconds']==r['slot']*12 for r in rows),'Invalid slots')
    need(Counter((r['window'],r['region'],r['destination'],r['sample']) for r in rtt)==Counter({(w,g,d,i):1 for w in range(1,7) for g in regions for d in regions for i in range(1,11)}),'Invalid RTT schedule')
    return {'rpc_attempts':len(rows),'primary_observations':len(prim),'repeat_controls':len(repeat),'rtt_attempts':len(rtt),'directed_paths':len(regions)**2,'windows':6,'regions':31,'instances':62}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--pilot',required=True,type=Path)
    p.add_argument('--preflight',required=True,type=Path)
    p.add_argument('--output',required=True,type=Path)
    a=p.parse_args()
    pre=json.loads(a.preflight.read_text())
    need(pre['mode']=='read-only' and pre['all_regions_ready'] is True and pre['ready_regions']==31 and pre['planned_instance_count']==62,'Invalid global preflight')
    regions=pre['planned_regions']
    need(len(set(regions))==31 and len(pre['regions'])==31 and {r['region'] for r in pre['regions']}==set(regions) and all(r['ready'] and not r['errors'] and not r['existing_instances'] for r in pre['regions']),'Preflight region mismatch')
    with zipfile.ZipFile(a.pilot) as z:
        get=lambda n:json.loads(z.read(n))
        life=get('lifecycle.json'); clean=get('cleanup.json'); m=get('measurement_summary.json'); old=get('plan.json'); snap=get('window-2-snapshot.json')
    need(life['collection_complete'] is True and life['cleanup_verified'] is True and clean['verified'] is True and not clean['remaining_state_addresses'],'Pilot not complete/clean')
    need(m['accepted_rpc']==288 and m['accepted_primary']==144 and m['accepted_rtt']==180,'Incomplete pilot')
    need(old['application_address']==snap['application_address'] and old['service_id']=='eth' and old['client_sha256']==CLIENT_SHA,'Pilot identity mismatch')
    plan=build_global_plan(snap,'eth',old['selected_domains'],secrets.token_hex(16),regions)
    previous={t['hostname']:t for t in m['windows'][-1]['targets']}
    plan['candidate_targets']=eligible_targets(snap,'eth',old['selected_domains'],previous)
    plan['budget']['aws_credit_baseline_usd']=old['budget']['aws_credit_baseline_usd']
    # Historical rate only, for planning. Never authorises actual expenditure.
    rate=life['rate_after_qualification']['nominal_pokt_per_relay']
    plan['budget'].update(assumed_pokt_per_relay=rate,nominal_rpc_cost_pokt=rate*8928,rate_source='successful pilot historical rate; refresh before execution',qualification_attempts=9,total_logical_attempts=8937,nominal_total_pokt=rate*8937)
    plan['proposed_lifecycle']={'deployment_count':1,'instance_expiry_minutes':240,'collection_deadline_minutes':210,'rpc_lead_seconds':60,'rtt_lead_seconds':45,'rtt_budget_after_rpc_seconds':300,'max_age_span_hours':6,'execution_unvalidated':True}
    plan['unresolved']=['fresh read-only AWS preflight and live price approval','global Terraform plan and regional resource inventory','global worker/controller integration with 31-region scale','session duration and RTT deadline checks','fresh fixed block qualification; no reuse of pilot block','live operator eligibility','cost estimate and explicit deployment approval']
    summary={'mode':'planning-only','execution_ready':False,'pilot_campaign':life['campaign'],'audit':audit(plan),'budget':plan['budget'],'proposed_lifecycle':plan['proposed_lifecycle'],'selected_domains':plan['selected_domains'],'preflight_sha256':hashlib.sha256(a.preflight.read_bytes()).hexdigest(),'pilot_sha256':hashlib.sha256(a.pilot.read_bytes()).hexdigest(),'unresolved':plan['unresolved']}
    a.output.mkdir(parents=True,exist_ok=False)
    for name,obj in [('global_launch_plan.json',plan),('global_launch_review.json',summary)]:
        with (a.output/name).open('x') as f:json.dump(obj,f,indent=2,allow_nan=False);f.write('\\n'.replace('\\n','\n'))
    print(json.dumps(summary,indent=2))
    print('PASS: global planning only; no AWS resources or relays created')

if __name__=='__main__':
    os.umask(0o077)
    main()
