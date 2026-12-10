#!/usr/bin/env python3
"""Approved-cost and saved-plan gate. Read-only: only Terraform show, no AWS calls or apply."""
import argparse, datetime as dt, json, os, re, subprocess
from decimal import Decimal as D
from pathlib import Path
import global_mainnet_infrastructure as infra
import review_mainnet_global_cost as pricing
import prepare_mainnet_global as planning
from plan_mainnet_global import audit

APPROVAL='APPROVE $11 AWS AND 3 POKT'
EXPECTED={'rpc_attempts':8928,'primary_observations':4464,'repeat_controls':1116,'rtt_attempts':57660,'directed_paths':961,'windows':6,'regions':31,'instances':62}
need=infra.require
load=lambda p:json.loads(p.read_text())

def reports(base,fresh,cost,plan=None,infra_review=None,controller=None,historical=None):
    b,regions=pricing.validate(base,fresh); f=load(fresh); c=load(cost)
    need(regions==infra.REGIONS and b['network']=='main' and b['provider_version']==infra.PROVIDER,'Unexpected deployment geometry')
    need(re.fullmatch(r'mainnetglobal-\d{8}-\d{6}-[0-9a-f]{6}',b['campaign']) is not None,'Invalid campaign')
    pre=infra.validate_report(f)
    need(c['mode']=='read-only-cost-review' and c['complete'] is True and c['execution_ready'] is False and c['approval_granted'] is False and c['errors']==[],'Incomplete cost review')
    need(c['campaign']==b['campaign'] and c['base_review_sha256']==infra.digest(base) and c['fresh_preflight_sha256']==infra.digest(fresh) and c['plan_sha256']==b['plan_sha256'],'Cost source mismatch')
    need(c['pricing_matcher']=='v2-regional-standard-usage' and c['assumed_hours_per_instance_and_volume']=='5' and D(c['ipv4_usd_per_hour'])==D('.005'),'Unexpected price assumptions')
    need(c['aws_resources_created']==c['real_relays_sent']==0,'Cost review not read-only')
    need(sorted(x['region'] for x in c['regions'])==regions,'Incomplete quotation set')
    for row in c['regions']:
        for k,unit,family,suffix in [('compute','Hrs','Compute Instance','BoxUsage:t3.micro'),('storage','GB-Mo','Storage','EBS:VolumeUsage.gp3')]:
            q=row[k]; v=D(q['usd'])
            need(v.is_finite() and v>0 and q['unit']==unit and q['product_family']==family and q['location_type']=='AWS Region' and (q['usage_type']==suffix or q['usage_type'].endswith('-'+suffix)) and bool(q['sku']),'Invalid price quotation')
            if k=='compute': need(q['operation']=='RunInstances','Invalid compute operation')
    calc=pricing.calculate(c['regions']); need(calc==c['aws_estimate'],'AWS arithmetic mismatch')
    need(D(calc['planning_envelope_usd'])<=D(11),'AWS budget exceeded')
    r=c['relay_estimate']; cu,m,g=(r[k] for k in ('compute_units','multiplier','granularity'))
    need(all(type(v) is int and v>0 for v in (cu,m,g)) and r['total_logical_attempts']==8937,'Invalid relay rate')
    unit=D(cu)*m/g/1000000
    need(unit==D(r['nominal_pokt_per_relay']) and unit*8937==D(r['nominal_total_pokt']) and cu*m*8937<=3000000*g,'Relay arithmetic or budget mismatch')
    for path,key in [(plan,'plan_sha256'),(infra_review,'infrastructure_review_sha256'),(controller,'controller_review_sha256'),(historical,'historical_preflight_sha256')]:
        if path is not None: need(infra.digest(path)==b[key],'Checkpoint hash mismatch: '+key)
    if plan is not None:
        p=load(plan); need(audit(p)==EXPECTED and p['execution_ready'] is False and p['budget']['total_logical_attempts']==8937,'Invalid measurement design')
    return b,pre,c

def local_plan_show(tf,d):
    e=planning.clean_env(); e.update(TF_IN_AUTOMATION='1',AWS_EC2_METADATA_DISABLED='true',AWS_PAGER='')
    return json.loads(planning.tf_call(tf,d,e,'show','-json','base.tfplan',timeout=90))

def check_saved(work,b,pre,base,fresh,show):
    need(work.is_dir() and not work.is_symlink() and work.name==b['campaign'],'Wrong private campaign directory')
    manifest=load(work/'manifest.json')
    need(manifest['campaign']==b['campaign'] and manifest['account']==infra.ACCOUNT and manifest['project']==infra.PROJECT and manifest['network']=='main' and manifest['regions']==infra.REGIONS and manifest['expiry_minutes']==240 and manifest['phase']=='base-plan-only','Campaign manifest mismatch')
    for key in ('plan_sha256','infrastructure_review_sha256','controller_review_sha256','historical_preflight_sha256','fresh_preflight_sha256'):
        need(manifest[key]==b[key],'Manifest source hash mismatch')
    need(load(work/'fresh_preflight.json')==load(fresh) and infra.digest(work/'global_base_plan_review.json')==infra.digest(base),'Private review mismatch')
    need(not any((work/n).exists() for n in ('probe_ips.json','known_hosts','execution-started.json')),'Campaign has execution artifacts')
    public=(work/'controller_ssh.pub').read_text().strip()
    need(public.startswith('ssh-ed25519 ') and (work/'controller_ssh').is_file(),'Missing controller key pair')
    planrows={x['region']:x for x in b['region_plans']}; verified=[]
    for region in infra.REGIONS:
        d=work/region; row=planrows[region]
        need(d.is_dir() and not d.is_symlink(),'Missing regional directory')
        need({p.name for p in d.iterdir() if p.name.endswith(('.tf','.tf.json'))}=={'main.tf.json'},'Unexpected Terraform configuration')
        need(not any((d/n).exists() for n in ('terraform.tfstate','terraform.tfstate.backup','terraform.tfstate.d','.terraform.tfstate.lock.info','reference.tfplan','cleanup.tfplan')),'Existing state or execution plan')
        for n,h in [('main.tf.json','config_sha256'),('base.tfplan','plan_sha256')]:
            need(not (d/n).is_symlink() and infra.digest(d/n)==row[h],'Saved plan or config hash mismatch: '+region)
        cfg=infra.make_config(pre[region],b['campaign'],public,manifest['controller_cidr'])
        need(load(d/'main.tf.json')==cfg,'Configuration differs from generator: '+region)
        actual=infra.review_base(show(d),pre[region],cfg)
        need(actual=={k:v for k,v in row.items() if k not in ('config_sha256','plan_sha256','credential_plan_attempts')},'Saved plan review mismatch: '+region)
        verified.append(region)
        print(region,'PASS saved base plan',flush=True)
    return verified

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    for key in ('base','fresh','cost','plan','infra','controller','historical','output'):ap.add_argument('--'+key,type=Path,required=True)
    ap.add_argument('--approved-cost-sha256',required=True)
    a=ap.parse_args();os.umask(0o077)
    need(a.approved_cost_sha256==infra.digest(a.cost),'Approved cost report hash mismatch')
    b,pre,c=reports(a.base,a.fresh,a.cost,a.plan,a.infra,a.controller,a.historical)
    work=a.base.resolve().parent/'infrastructure'/b['campaign'];tf=Path(__file__).resolve().parent.parent/'.tools/terraform'
    need(tf.is_file() and os.access(tf,os.X_OK),'Missing project Terraform executable')
    verified=check_saved(work,b,pre,a.base,a.fresh,lambda d:local_plan_show(tf,d))
    ages=[(dt.datetime.now(dt.timezone.utc)-dt.datetime.fromisoformat(x)).total_seconds() for x in (b['created_at_utc'],c['quoted_at_utc'],load(a.fresh)['timestamp_utc'])]
    report={'mode':'read-only-execution-gate','execution_ready':False,'deployment_approved':False,'planning_budget_approved':True,'campaign':b['campaign'],'base_review_sha256':infra.digest(a.base),'fresh_preflight_sha256':infra.digest(a.fresh),'cost_review_sha256':infra.digest(a.cost),'plan_sha256':infra.digest(a.plan),'approved_aws_usd':'11.00','approved_nominal_pokt':'3.00','logical_attempts':8937,'verified_saved_plans':verified,'planned_base_creates':527,'planned_instances':62,'aws_estimate':c['aws_estimate'],'relay_estimate':c['relay_estimate'],'within_two_hour_report_freshness':all(0<=v<=7200 for v in ages),'aws_resources_created':0,'real_relays_sent':0,'limitations':['Read-only Terraform show; not deployment or current AWS inventory validation.','Plan/report age, current controller IP, live prices, credentials and campaign inventory must be checked again at execution.','Integrated live apply, authenticated SSH, phase B, cleanup and public status load test not yet validated.']}
    a.output.parent.mkdir(parents=True,exist_ok=True)
    with a.output.open('x') as f:json.dump(report,f,indent=2);f.write('\n')
    print('PASS: 31 saved plans and approved budget; no AWS calls, apply or relays')
if __name__=='__main__':main()
