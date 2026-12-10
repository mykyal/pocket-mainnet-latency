#!/usr/bin/env python3
"""Materialise a new local collection project from the public template. No cloud or paid calls.
Never write into the public repository or an existing collection project.
"""
import argparse, hashlib, json, os, re, secrets, shutil, subprocess, sys, tempfile
from pathlib import Path
HERE=Path(__file__).resolve().parent

def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def need(ok,msg):
    if not ok:raise ValueError(msg)
def write(p,obj):
    p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(obj,indent=2,allow_nan=False)+'\n')

def configure(root,account,discovery,hosts=None):
    os.umask(0o077)
    root=root.expanduser().resolve();repo=HERE.parent
    need(not root.exists() and not root.is_relative_to(repo),'Use a new, nonexistent local project directory outside this repository')
    need(re.fullmatch(r'[0-9]{12}',account) is not None and account!='000000000000','Expected your AWS account ID, 12 digits')
    manifest=json.loads((HERE/'template_manifest.json').read_text());template=HERE/'template'
    need(set(manifest)=={str(x.relative_to(template)) for x in template.rglob('*.py')} and all(sha(template/n)==h for n,h in manifest.items()),'Template source checksum mismatch')
    design=json.loads((HERE/'design.json').read_text());report=json.loads(discovery.read_text());hosts=hosts or design['selected_domains']
    need(len(hosts)==3 and len(set(hosts))==3,'Select exactly three distinct eligible Ethereum domains')
    # Import only existing local planner functions. Discovery snapshot supplied by operator; no live query.
    sys.path.insert(0,str(template/'public_tool'))
    import discover,plan_mainnet_global as planner
    need(discover.ADDRESS_RE.fullmatch(report['application_address']) is not None,'Invalid application address')
    plan=planner.build_global_plan(report,'eth',hosts,secrets.token_hex(16),design['regions'],source='local-read-only-discovery')
    plan['budget'].update(qualification_attempts=9,total_logical_attempts=8937,nominal_total_pokt=8937*plan['budget']['assumed_pokt_per_relay'])
    plan['proposed_lifecycle']=design['proposed_lifecycle'];planner.audit(plan)
    root.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.mainnet-config-',dir=root.parent) as t:
        stage=Path(t)/'project';shutil.copytree(template,stage,ignore=shutil.ignore_patterns('__pycache__'))
        count=0
        for path in stage.rglob('*.py'):
            s=path.read_text();count+=s.count('__AWS_ACCOUNT_ID__');path.write_text(s.replace('__AWS_ACCOUNT_ID__',account))
        need(count==4,'Unexpected account template count')
        pp=stage/'mainnet/05_global_measurements/planning_v1/global_launch_plan.json';write(pp,plan)
        ep=stage/'public_tool/campaign_evidence.py';s=ep.read_text();need(s.count('__LOCAL_PLAN_SHA256__')==1,'Plan hash marker missing');ep.write_text(s.replace('__LOCAL_PLAN_SHA256__',sha(pp)))
        write(stage/'public_tool/campaign_release.json',{'version':'mainnet-recovery-2.0.1-public-configured-v1','source_sha256':{str(p.relative_to(stage)):sha(p) for p in sorted(stage.rglob('*.py'))}})
        # Actual production imports and design contract, not mocks. No external processes or cloud operations.
        cmd=[sys.executable,'-B','-c','import json; import launch_mainnet_campaign as l; l.dependencies(); l.controller.check_design(json.loads(l.PLAN.read_text())); print("PASS: local generated source and design contract")']
        subprocess.run(cmd,cwd=stage/'public_tool',check=True,env={k:v for k,v in os.environ.items() if k not in ('PYTHONOPTIMIZE','PYTHONPATH')})
        (stage/'.tools').mkdir();(stage/'.gitignore').write_text('*\n')
        need(not root.exists(),'Destination appeared during configuration');stage.rename(root)
    print('Configured private project:',root,'\nNo AWS calls, resources or paid relays. Pinned binaries still required; new account requires separate live validation.')

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',type=Path,required=True);p.add_argument('--account-id',required=True);p.add_argument('--discovery',type=Path,required=True);p.add_argument('--domain',action='append');a=p.parse_args();configure(a.root,a.account_id,a.discovery,a.domain)
