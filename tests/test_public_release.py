#!/usr/bin/env python3
"""Offline public release smoke/negative tests; no AWS or paid calls."""
import hashlib,json,os,subprocess,sys,tempfile
from pathlib import Path
from zipfile import ZipFile
R=Path(__file__).resolve().parents[1]
PYTHON=sys.executable
ENV=dict(os.environ,PYTHONDONTWRITEBYTECODE='1');ENV.pop('PYTHONOPTIMIZE',None)
for k in list(ENV):
    if k.startswith(('AWS_','POCKET_')):ENV.pop(k)

def run(args,ok=True):
    result=subprocess.run([PYTHON,'-B',*map(str,args)],capture_output=True,text=True,env=ENV)
    if (result.returncode==0)!=ok:raise AssertionError(result.stdout+result.stderr)
    return result

def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
with tempfile.TemporaryDirectory() as t:
    tmp=Path(t); ds=R/'data/mainnet_public_v1.zip'; builder=R/'analysis/methods/prepare_public_inputs.py'
    run([builder,'--dataset',ds,'--output',tmp/'inputs'])
    assert sha(tmp/'inputs/model_inputs.npz')=='e54d15008092c41a26d50044ea0cfc1ac83e845f679fc75678630efa2ecc972a'
    damaged=tmp/'damaged.zip';damaged.write_bytes(ds.read_bytes()+b'changed')
    assert 'checksum mismatch' in run([builder,'--dataset',damaged,'--output',tmp/'invalid'],False).stderr
    assert not (tmp/'invalid').exists()
    run([builder,'--dataset',ds,'--output',tmp/'inputs'],False)
    # No approved or live account involved. Synthetic addresses satisfy the existing syntax checks.
    design=json.loads((R/'collection/design.json').read_text());hosts=design['selected_domains'];addr='pokt1'+'q'*38;op='pokt1'+'p'*38
    discovery={'schema_version':1,'network':'main','application_address':addr,'stake':{'denom':'upokt','amount':'1000000001'},'delegated_gateway_count':0,'services':['eth'],'final_observed_height':1,'inventories':[{'service_id':'eth','session_id':'1'*64,'session_start':1,'session_end':20,'observed_height':1,'domains':[{'hostname':h,'eligible_eth_operators':[op],'endpoints':[{'url':'https://'+h,'rpc_type':'JSON_RPC','operators':[op]}]} for h in hosts]}]}
    snap=tmp/'discovery.json';snap.write_text(json.dumps(discovery));config=R/'collection/configure_collection.py';project=tmp/'generated'
    args=[config,'--root',project,'--account-id','123456789012','--discovery',snap]
    run(args);plan=project/'mainnet/05_global_measurements/planning_v1/global_launch_plan.json';p=json.loads(plan.read_text());assert len(p['request_schedule'])==8928 and len(p['rtt_schedule'])==57660 and p['application_address']==addr
    assert p['budget']['total_logical_attempts']==8937
    for n in ('public_tool/global_mainnet_infrastructure.py','public_tool/review_mainnet_global_cost.py','public_tool/refresh_mainnet_global_preflight.py','mainnet/04_aws_pilot/prepare_mainnet_pilot.py'):
        assert "'123456789012'" in (project/n).read_text()
    man=json.loads((project/'public_tool/campaign_release.json').read_text());assert len(man['source_sha256'])==25 and all(sha(project/n)==h for n,h in man['source_sha256'].items())
    assert sha(plan) in (project/'public_tool/campaign_evidence.py').read_text()
    run(args,False) # refuse overwrite
    bad=tmp/'bad';run([config,'--root',bad,'--account-id','invalid','--discovery',snap],False);assert not bad.exists()
    bad2=tmp/'bad2';run([config,'--root',bad2,'--account-id','123456789012','--discovery',snap,'--domain',hosts[0],'--domain',hosts[0],'--domain',hosts[1]],False);assert not bad2.exists()
    assert not (R/'collection/template/public_tool/campaign_release.json').exists()
    run([R/'collection/template/public_tool/launch_mainnet_campaign.py','--check'],False)
print('PASS: exact public inputs, changed ZIP rejection, output overwrite rejection, generated source/plan contract, account binding, existing project refusal, invalid account and domain refusal, bare template refusal; no AWS or paid calls')
