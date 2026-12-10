#!/usr/bin/env python3
"""Pocket site inference launch entry point, v1: read-only planning (no relay or AWS execution)."""
import argparse
import datetime as dt
import getpass
import hashlib
import json
import os
import random
import re
import resource
import secrets
import sys
import warnings
from pathlib import Path
from urllib.parse import urlsplit
import discover

PILOT_REGIONS = ['eu-west-2', 'us-east-1', 'ap-south-1']
CONTROL = '0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2' # Ethereum MainNet WETH
BLOCK = '$FIXED_BLOCK'
CLIENT_SHA = 'ad8e37adab636ccd41c205b3b236dc47b87f4cfcb444b4f2e8a6e696d9e2a3e5'

def need(ok, message):
    if not ok: raise ValueError(message)

def load(path):
    return json.loads(Path(path).read_text())

def eligible_targets(report, service, hosts, previous=None):
    need(report['network']=='main' and report['schema_version']==1, 'Unsupported discovery schema/network')
    need(service=='eth', 'Service discovered, but no validated measurement adapter is implemented for it yet')
    need(report['delegated_gateway_count']==0, 'Delegated applications not supported by this pilot')
    need(report['stake']['denom']=='upokt' and int(report['stake']['amount'])>1000000000, 'Application stake too low for pilot reserve')
    need(1<=len(hosts)<=3 and len(set(hosts))==len(hosts), 'Select one to three distinct pilot domains')
    inv=next(x for x in report['inventories'] if x['service_id']==service)
    domains={d['hostname']:d for d in inv['domains']}
    need(len(domains)==len(inv['domains']), 'Duplicate hostnames in inventory')
    need(inv['session_start']<=inv['observed_height']<=inv['session_end'] and inv['session_start']<=report['final_observed_height']<=inv['session_end'], 'Stale or inconsistent snapshot')
    result=[]
    for host in hosts:
        need(host in domains, 'Selected hostname not eligible in this snapshot: '+host)
        d=domains[host]; ops=set(d['eligible_eth_operators']); candidates=set()
        for e in d['endpoints']:
            u=discover.endpoint(e['url'])
            if (u is not None and u.hostname==host and u.scheme=='https' and u.port in (None,443) and u.path in ('','/') and e['rpc_type']=='JSON_RPC'):
                candidates.update((op,e['url']) for op in e['operators'] if op in ops and discover.ADDRESS_RE.fullmatch(op))
        need(candidates, 'No compatible HTTPS JSON-RPC operator for '+host)
        # Preserve the exact previously selected endpoint, not merely hostname, when repinning.
        old=(previous or {}).get(host)
        if old:
            candidates={c for c in candidates if c[1]==old['url']}
            need(candidates, 'Previously pinned endpoint unavailable: '+host)
        op,url=sorted(candidates,key=lambda c:(not(old and c[0]==old['operator']),c[0],c[1]))[0]
        result.append({'hostname':host,'url':url,'operator':op,'eligible_operator_count':len({c[0] for c in candidates})})
    return result

def menu(report, service, hosts):
    if service is None:
        print('Discovered services: '+', '.join(report['services']))
        service=report['services'][0] if len(report['services'])==1 else input('Select service ID: ').strip()
    need(service in report['services'],'Unknown service')
    inv=next(x for x in report['inventories'] if x['service_id']==service)
    if hosts is None:
        print('Supplier hostnames (number; compatible Ethereum operators):')
        for i,d in enumerate(inv['domains'],1): print(f" {i:2d}. {d['hostname']} ({len(d['eligible_eth_operators'])})")
        raw=input('Select one to three domain numbers, comma-separated: ').split(',')
        nums=[int(v.strip()) for v in raw]
        need(all(1<=n<=len(inv['domains']) for n in nums),'Invalid domain number')
        hosts=[inv['domains'][n-1]['hostname'] for n in nums]
    return service,hosts

def build_plan(report,service,hosts,seed,regions=PILOT_REGIONS,source='snapshot'):
    targets=eligible_targets(report,service,hosts)
    need(len(regions)==3 and len(set(regions))==3 and all(re.fullmatch(r'[a-z]{2}(?:-[a-z]+)+-[0-9]+',r) for r in regions),'Pilot requires three distinct AWS regions')
    need(re.fullmatch(r'[a-f0-9]{32}',seed),'Invalid schedule seed')
    addr_seen=set(); requests=[]; rtt=[]; rid=0
    def address(*parts):
        a='0x'+hashlib.sha256(('|'.join([seed,*map(str,parts)])).encode()).hexdigest()[:40]
        need(a not in addr_seen and a!=CONTROL,'Generated address collision'); addr_seen.add(a); return a
    for w in (1,2):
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
    return {'schema_version':1,'mode':'planning-only','execution_ready':False,'source':source,'created_utc':dt.datetime.now(dt.timezone.utc).isoformat(),'network':'main','application_address':report['application_address'],'service_id':service,'adapter':'ethereum','client_sha256':CLIENT_SHA,'selected_domains':hosts,'candidate_targets':targets,'selection_session':{k:inv[k] for k in ('session_id','session_start','session_end','observed_height')},'regions':regions,'instances':2*len(regions),'max_k':3,'seed':seed,'windows':2,'require_distinct_sessions':True,'minimum_blocks_at_window_start':17,'minimum_blocks_before_each_call':5,'slot_seconds':12,'max_client_timeout_seconds':8,'max_process_timeout_seconds':10,'max_rpc_window_seconds':16*len(hosts)*12,'rtt_after_rpc':True,'block_policy':{'fixed_across_windows':True,'preferred_initial_age_hours':24,'fallback_initial_age_hours':48,'screen_span_hours':6,'require_finalized_and_hash_state_root_agreement':True,'block':None,'known_account':CONTROL},'budget':{'rpc_attempts':len(requests),'rtt_attempts':len(rtt),'primary_observations':sum(r['phase']=='primary' for r in requests),'nominal_rpc_cost_pokt':round(len(requests)*0.000290447576,12),'assumed_pokt_per_relay':0.000290447576,'rate_source':'previous eth qualification estimate; refresh before execution','aws_credit_baseline_usd':None,'qualification_relays_not_included':True},'request_schedule':requests,'rtt_schedule':rtt,'unresolved':['fresh historical block qualification and separate budget','fresh eligible session and pinned operator at each window','clock checks and deadline enforcement','infrastructure apply/cleanup integration','live worker validation']}

def self_test():
    app=discover.address_from_key('0'*63+'1'); op=discover.address_from_key('0'*63+'2'); op2=discover.address_from_key('0'*63+'3')
    hosts=['a.example','b.example','c.example']; domains=[{'hostname':h,'eligible_eth_operators':[op,op2],'endpoints':[{'url':'https://'+h,'rpc_type':'JSON_RPC','operators':[op,op2]}]} for h in hosts]
    report={'network':'main','schema_version':1,'delegated_gateway_count':0,'stake':{'denom':'upokt','amount':'1490000000'},'application_address':app,'services':['eth'],'final_observed_height':2,'inventories':[{'service_id':'eth','session_id':'test','session_start':1,'session_end':20,'observed_height':2,'domains':domains}]}
    plan=build_plan(report,'eth',hosts,'a'*32)
    assert plan['budget']['rpc_attempts']==288 and plan['budget']['rtt_attempts']==180 and plan['budget']['primary_observations']==144
    rows=plan['request_schedule']; assert len({r['request_template']['id'] for r in rows})==288
    prim=[r['request_template']['params'][0] for r in rows if r['phase']=='primary']; assert len(set(prim))==144
    for w in (1,2):
        for r in PILOT_REGIONS:
            rr=[x for x in rows if x['window']==w and x['region']==r]; assert [x['slot'] for x in rr]==list(range(48))
            for h in hosts:
                hr=[x for x in rr if x['hostname']==h]; assert len(hr)==16
                for rep in [x for x in hr if x['phase']=='repeat']:
                    first=next(x for x in hr if x['phase']=='primary' and x['pair']==rep['pair']); assert first['request_template']['params']==rep['request_template']['params'] and first['slot']<rep['slot']
    assert not plan['execution_ready'] and plan['block_policy']['block'] is None
    assert build_plan(report,'eth',hosts[:1],'a'*32)['budget']['rpc_attempts']==96
    pinned=eligible_targets(report,'eth',hosts,{hosts[0]:{'url':'https://'+hosts[0],'operator':op2}}); assert pinned[0]['operator']==op2
    for fn in (lambda:eligible_targets(report,'eth',['missing']),lambda:eligible_targets(report,'other',hosts),lambda:eligible_targets(report,'eth',[hosts[0]]*2),lambda:eligible_targets(report,'eth',hosts,{hosts[0]:{'url':'https://different.example','operator':op2}}),lambda:eligible_targets({**report,'final_observed_height':21},'eth',hosts),lambda:eligible_targets({**report,'delegated_gateway_count':1},'eth',hosts)):
        try: fn()
        except ValueError: pass
        else: raise AssertionError('Expected rejection')
    print('PASS: domain pinning, 288-call pilot, 180 RTT controls, unique IDs/addresses, repeat pairing, single-domain plan and rejection checks')

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--self-test',action='store_true'); p.add_argument('--address'); p.add_argument('--snapshot',help='Offline discovery JSON, planning only'); p.add_argument('--service'); p.add_argument('--domain',action='append'); p.add_argument('--output',default='pilot_launch_plan.json'); p.add_argument('--credit-baseline-usd',type=float); args=p.parse_args()
    if args.self_test: self_test(); return
    need(not(args.address and args.snapshot),'Use either --address or --snapshot')
    need(not Path(args.output).exists(),'Output exists; select a new filename')
    need(not os.environ.pop('POCKET_APP_PRIVATE_KEYS',None),'Multiple keys unsupported')
    secret=os.environ.pop('POCKET_APP_PRIVATE_KEY',None)
    if args.snapshot: report=load(args.snapshot); source='offline-snapshot'
    else:
        if args.address: address=args.address
        else:
            if secret is None:
                warnings.simplefilter('error',getpass.GetPassWarning); secret=getpass.getpass('Application private key (hidden, address derivation only): ')
            address=discover.address_from_key(secret)
        del secret; secret=None
        report=discover.discover(address); source='live-read-only-discovery'
    del secret
    service,hosts=menu(report,args.service,args.domain)
    plan=build_plan(report,service,hosts,secrets.token_hex(16),source=source)
    if args.credit_baseline_usd is not None:
        need(0<=args.credit_baseline_usd<1e9,'Invalid credit baseline'); plan['budget']['aws_credit_baseline_usd']=args.credit_baseline_usd
    with Path(args.output).open('x') as f: json.dump(plan,f,indent=2); f.write('\n')
    print(json.dumps({k:plan[k] for k in ('mode','execution_ready','application_address','service_id','candidate_targets','regions','instances','max_k','budget','max_rpc_window_seconds','unresolved')},indent=2))
    print('Saved:',args.output,'\nPLAN ONLY: no AWS resources created; no paid relays sent.')

if __name__=='__main__':
    os.umask(0o077); resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    try: main()
    except (ValueError,KeyError,TypeError,StopIteration,OSError,EOFError,KeyboardInterrupt) as e:
        print('STOP: '+(str(e) if type(e) is ValueError else type(e).__name__),file=sys.stderr); sys.exit(1)
