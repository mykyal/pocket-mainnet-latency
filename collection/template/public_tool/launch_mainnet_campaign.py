#!/usr/bin/env python3
"""Pocket MainNet research controller. The default action prepares a full run and asks for approval."""
import argparse
import datetime as dt
from decimal import Decimal
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import secrets
import shutil
import signal
import subprocess
import sys
import time
import warnings
import tempfile
import zipfile
import export_mainnet_observations

import campaign_evidence as evidence
import campaign_infrastructure as ci
from campaign_diagnostics import Fault, Journal, fault, load, write_json
import global_mainnet_controller as controller
import global_mainnet_infrastructure as spec
import global_mainnet_lifecycle as life
import global_mainnet_resilience as quality
import global_mainnet_transport as transport
import regional_transport as regional
import run_mainnet_global as runner

HERE=Path(__file__).resolve().parent
ROOT=HERE.parent
GLOBAL=ROOT/'mainnet/05_global_measurements'
PRIVATE=GLOBAL/'recovery_v2'
RESULTS=GLOBAL/'results'
PLAN=GLOBAL/'planning_v1/global_launch_plan.json'
TF=ROOT/'.tools/terraform'
CLIENT=ROOT/'.tools/pocket-ap-mainnet'
TF_SHA='1eaecd79a92a0114d70017b5d5e274c12e5b4561d971ff0b5e24073cddd287dc'
NAME=r'mainnet(?:global|check)-\d{8}-\d{6}-[0-9a-f]{6}'
CLOCK=time.CLOCK_BOOTTIME
CAP={'validation':Decimal('1.00'),'production':Decimal('11.00')}


def require(ok,op,code):
    if not ok:raise Fault(op,code)


def dependencies(*,live=False,cleanup=False,validation=False,plan_only=False):
    manifest=load(HERE/'campaign_release.json')
    cleanup_modules={'launch_mainnet_campaign.py','campaign_infrastructure.py','campaign_diagnostics.py','global_mainnet_infrastructure.py',
                     'global_mainnet_lifecycle.py','prepare_mainnet_global.py','run_mainnet_global.py'}
    for relative,expected in manifest['source_sha256'].items():
        if cleanup and Path(relative).name not in cleanup_modules:continue
        path=ROOT/relative
        require(path.is_file() and not path.is_symlink() and spec.digest(path)==expected,'dependency',relative)
    if not cleanup:require(spec.digest(PLAN)==evidence.PLAN_SHA,'dependency','frozen_plan_checksum')
    if live:
        binaries=[(TF,TF_SHA)]
        if not (cleanup or plan_only):
            binaries.append((CLIENT,runner.launch.CLIENT_SHA))
        for path,digest in binaries:
            require(path.is_file() and os.access(path,os.X_OK) and spec.digest(path)==digest,'dependency',path.name+'_missing_or_changed')
        names=['aws']
        if not cleanup:
            names.append('ssh-keygen')
            if not plan_only:
                names.extend(['ssh','ssh-keyscan','scp','curl','openssl'])
                if not validation:names.append('pocketd')
        for name in names:require(shutil.which(name),'dependency','missing_'+name)
        require(aws_v2(),'dependency','aws_cli_v2_required')
    return spec.digest(HERE/'campaign_release.json')


def aws_v2():
    if not shutil.which('aws'):return False
    try:
        proc=subprocess.run(['aws','--version'],env=runner.discover.public_env(),capture_output=True,text=True,timeout=8)
    except (OSError,subprocess.SubprocessError):return False
    return proc.returncode==0 and bool(re.search(r'\baws-cli/2\.',proc.stdout+proc.stderr))


def local_check():
    dependencies()
    plan=load(PLAN);controller.check_design(plan)
    rows=[]
    for item in ['aws','pocketd','ssh','scp','ssh-keygen','ssh-keyscan','openssl','curl']:
        rows.append((item,aws_v2() if item=='aws' else shutil.which(item) is not None))
    for path,h in ((TF,TF_SHA),(CLIENT,runner.launch.CLIENT_SHA)):
        rows.append((path.name,path.is_file() and os.access(path,os.X_OK) and spec.digest(path)==h))
    for name,ok in rows:print(f"{name:20s} {'verified' if ok else 'missing or different'}")
    print('Frozen plan, source manifest and scientific design verified.')
    return 0 if all(ok for _,ok in rows) else 2


def select_work(name,approved_only=False):
    if name=='latest':
        dirs=[p for p in PRIVATE.iterdir() if p.is_dir() and re.fullmatch(NAME,p.name)]
        if approved_only:dirs=[p for p in dirs if (p/'approval.json').is_file()]
        require(bool(dirs),'recovery','no_matching_campaign')
        active=[p for p in dirs if (p/'approval.json').exists() and not (p/'closed.json').exists()]
        if len(active)>1:raise Fault('recovery','multiple_active_campaigns_supply_exact_id')
        return active[0] if active else max(dirs,key=lambda x:x.stat().st_mtime_ns)
    require(bool(re.fullmatch(NAME,name)),'recovery','invalid_campaign_id')
    p=PRIVATE/name
    require(p.is_dir() and not p.is_symlink(),'recovery','campaign_not_found')
    return p


def account():
    env,_=runner.auth.credentials()
    env.clear()


def current_rate():
    return runner.read_rate()


def plan_only(name):
    require(name != 'latest', 'planning', 'exact_campaign_id_required')
    work = select_work(name)
    out = RESULTS / work.name
    markers = (work / 'approval.json', out / 'approval.json', work / 'closed.json',
               work / 'cleanup-started.json')
    if any(marker.exists() for marker in markers) or any(work.glob('*/*-apply-intent.json')):
        raise Fault('planning', 'campaign_already_approved_or_applied')
    mode = load(work / 'preparation.json')['mode']
    expected = 'validation' if work.name.startswith('mainnetcheck-') else 'production'
    require(mode == expected, 'planning', 'campaign_mode_mismatch')
    regions = ci.SCOPES[mode]
    dependencies(live=True, plan_only=True)
    account()
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    print(f'Campaign: {work.name}', flush=True)
    print(f'Checking AWS planning inputs for {len(regions)} region(s).', flush=True)
    _, plans = ci.new_plans(work, regions, TF, ci.public_cidr(), Journal(out / 'region-events.jsonl'))
    require(set(plans) == set(regions), 'planning', 'incomplete_region_set')
    print(f'Planning OK: {len(plans)}/{len(regions)} regions. No deployment started.', flush=True)
    return 0


def viable_session(plan,deadline):
    while time.monotonic()<deadline:
        try:
            snap=runner.discover.discover(plan['application_address'])
            runner.launch.eligible_targets(snap,'eth',plan['selected_domains'],{t['hostname']:t for t in plan['candidate_targets']})
            return
        except ValueError as e:
            if not any(str(e).startswith(t) for t in ('Read-only network query failed','No compatible HTTPS','Selected hostname not eligible','Previously pinned endpoint unavailable','Session changed','Session rolled over')):raise
        time.sleep(min(8,max(0,deadline-time.monotonic())))
    raise Fault('discovery','no_compatible_session_within_preparation_bound')


def get_key(plan):
    require(sys.stdin.isatty(),'local_key','interactive_hidden_terminal_required')
    value=getpass.getpass('Disposable application private key (local hidden input): ')
    require(runner.discover.address_from_key(value)==plan['application_address'],'local_key','wrong_application')
    return value


def prepare(work,out,mode,plan,read,journal,release):
    regions=ci.SCOPES[mode]
    cidr=ci.public_cidr()
    pre,plans=ci.new_plans(work,regions,TF,cidr,journal)
    # The mutable observations are refreshed next to the approval, independently of plan preparation time.
    _,errors=ci.group(regions,lambda r:runner.project_inventory(r,read),journal,'pre_create_inventory')
    require(not errors,'inventory','see_region_events')
    if mode=='production':viable_session(plan,time.monotonic()+1200)
    key=get_key(plan) if mode=='production' else None
    prices=ci.quote(regions,journal)
    require(Decimal(prices['total'])<=CAP[mode],'pricing','aws_planning_allowance_exceeded')
    rate=current_rate() if mode=='production' else None
    clocks=runner.clock_preflight()
    require(ci.public_cidr()==cidr,'preparation','controller_ip_changed')
    inputs=dict(mode=mode,campaign=work.name,cidr=cidr,pre=pre,plans=plans,release_sha256=release)
    write_json(work/'inputs.json',inputs)
    print(f"{work.name} | {len(regions)} region(s), {2*len(regions)} instances | gross AWS planning estimate USD {prices['total']} | allowance USD {CAP[mode]}",flush=True)
    print('Regional retries use the same instances. Extra instances allowed: 0.')
    print('Maximum 8,937 logical paid calls; nominal %.9f POKT; allowance 3 POKT.' % rate['nominal_total_pokt']
          if rate else 'Paid calls: 0. No application key needed.',flush=True)
    require(sys.stdin.isatty(),'approval','interactive_terminal_required')
    text='APPROVE '+work.name
    t=time.monotonic()
    require(input('Type '+text+' to start: ')==text,'approval','declined')
    require(time.monotonic()-t<180,'approval','prompt_expired')
    require(dependencies(live=True,validation=mode=='validation')==release,'approval','release_changed')
    account()
    if rate:controller.same_or_lower_rate(current_rate(),rate)
    approval=dict(mode=mode,campaign=work.name,account=spec.ACCOUNT,approved_utc=runner.utc(),
                  boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),boot_time=time.clock_gettime(CLOCK),
                  epoch=time.time(),clock_samples=clocks,inputs_sha256=spec.digest(work/'inputs.json'),
                  release_sha256=release,rate=rate,aws=prices,aws_allowance=str(CAP[mode]),pokt_allowance='3' if rate else '0')
    write_json(work/'approval.json',approval,exclusive=True)
    return key


def check_identity(work,approval,inputs):
    mode=approval['mode']
    require(mode in ci.SCOPES and approval['campaign']==inputs['campaign']==work.name and
            mode==inputs['mode'] and approval['account']==spec.ACCOUNT and
            spec.digest(work/'inputs.json')==approval['inputs_sha256'] and
            sorted(inputs['pre'])==sorted(inputs['plans'])==ci.SCOPES[mode],
            'recovery','campaign_identity')
    require(approval['release_sha256']==spec.digest(HERE/'campaign_release.json'),'recovery','release_changed')


def remaining_time(approval):
    require(approval['boot']==Path('/proc/sys/kernel/random/boot_id').read_text().strip(),'resume','controller_rebooted')
    elapsed=time.clock_gettime(CLOCK)-approval['boot_time']
    require(elapsed>=0 and abs(time.time()-approval['epoch']-elapsed)<=1,'resume','controller_clock_step')
    return (210 if approval['mode']=='production' else 35)*60-elapsed


def engineering_probe(hosts,nodes):
    probe=next(n for n in nodes if n['role']=='probe')
    ref=next(n for n in nodes if n['role']=='reference')
    ip=str(__import__('ipaddress').IPv4Address(ref['public_ip']))
    cmd="python3 -c \"import socket; s=socket.create_connection(('"+ip+"',443),3); s.close(); print('connected')\""
    require(hosts.ssh(probe,cmd,10).strip()=='connected','engineering_probe','reference_unreachable')
    require(hosts.withheld,'engineering_probe','synthetic_deferral_not_exercised')
    return dict(completed=True,region=ci.JAKARTA,probe_to_reference_tcp=True,verified_hosts=2,
                deliberate_deferral_recovered=True,paid_relays=0,replacement_instances=0)


def run(work,out,plan,read,journal,key,resume):
    approval=load(work/'approval.json');inputs=load(work/'inputs.json')
    check_identity(work,approval,inputs)
    lc=ci.RegionalLifecycle(work,inputs,life.TerraformIO(TF),read,journal)
    mode=approval['mode'];record={'campaign':work.name,'mode':mode,'schedule_complete':False,
                                  'quality_passed':False,'scientific_validity':'unassessed','cleanup_verified':False}
    def mark(name):
        record['phase']=name;write_json(out/'lifecycle.json',record);print(name,flush=True)
    def cp(name,value):write_json(out/(name+'.json'),value,exclusive=name.startswith('window-'))
    try:
        write_json(out/'approval.json',approval)
        if not (out/'plan.json').exists():shutil.copyfile(PLAN,out/'plan.json')
        require(spec.digest(out/'plan.json')==evidence.PLAN_SHA,'plan','result_plan_checksum')
        require(not (work/'cleanup-started.json').exists(),'resume','cleanup_already_started')
        mark('infrastructure')
        budget=remaining_time(approval)
        deadline=time.monotonic()+budget
        assigned=len(list(out.glob('window-*-jobs.json')))
        setup=deadline-(6-assigned)*controller.WINDOW_SECONDS-60 if mode=='production' else deadline
        require(time.monotonic()+120<setup,'setup','insufficient_remaining_time')
        if resume:
            account();runner.clock_preflight()
            require(ci.public_cidr()==inputs['cidr'],'resume','controller_ip_changed')
            if any(not (work/r/'base-apply-intent.json').exists() for r in lc.regions):
                fresh=ci.quote(lc.regions,journal)
                old={r['region']:r for r in approval['aws']['by_region']}
                require(Decimal(fresh['total'])<=Decimal(approval['aws']['total']) and
                        all(Decimal(row[k]['usd'])<=Decimal(old[row['region']][k]['usd'])
                            for row in fresh['by_region'] for k in ('compute','storage','ipv4')),
                        'resume','aws_price_above_approval')
            if mode=='production':controller.same_or_lower_rate(current_rate(),approval['rate'])
        nodes,errors=lc.provision(setup)
        write_json(out/'infrastructure-summary.json',dict(regions=lc.regions,failures=errors))
        if errors:
            write_json(out/'coverage-feasibility.json',dict(possible=False,conditional_on_persistent_regional_loss=True,unreconciled_regions=sorted(errors)))
            raise Fault('infrastructure','unreconciled_regions')
        write_json(out/'verified-nodes.json',nodes)
        mark('host_preparation')
        hosts=regional.HostPreparation(work,nodes,setup,read,journal,CLIENT,challenge=mode=='validation')
        ready,failures=hosts.prepare();write_json(out/'readiness.json',dict(ready=ready,failures=failures))
        if failures:
            write_json(out/'coverage-feasibility.json',dict(possible=False,conditional_on_persistent_role_loss=True,
                       reason='every probe and every reference required for all directed paths',roles=failures))
            raise Fault('host_preparation','required_roles_unavailable')
        if mode=='validation':
            mark('engineering_validation')
            checked=engineering_probe(hosts,nodes)
            receipts={p:spec.digest(p) for p in work.glob('*/*-apply-intent.json')}
            again,errors=lc.provision(setup)
            require(not errors and again==nodes and len(receipts)==2 and
                    receipts=={p:spec.digest(p) for p in work.glob('*/*-apply-intent.json')},
                    'engineering_validation','resource_reconciliation_failed')
            checked['same_ids_after_reconciliation']=True
            write_json(out/'engineering-validation.json',checked)
            record['validation_complete']=True
        else:
            tr=transport.Transport(work,out,nodes,plan,deadline,read=read,resilient=True)
            tr.prepared=True
            mark('qualification')
            if key is None:key=get_key(plan)
            controller.same_or_lower_rate(current_rate(),approval['rate'])
            intent=work/'qualification-intent.json'
            if intent.exists():
                require((out/'qualification.json').is_file() and load(out/'qualification.json').get('complete') is True,
                        'qualification','previous_paid_outcome_uncertain')
            else:
                require(not (out/'qualification.json').exists(),'qualification','conflicting_qualification_evidence')
                write_json(intent,{'reserved':9,'campaign':work.name},exclusive=True)
                runner.pilot.qualify_live(plan,key,out,setup,24)
            anchor=evidence.qualification(load(out/'qualification.json'),plan)
            mark('collection')
            recovered=evidence.recover(out,plan,anchor,tr.refs,work.name,deadline) if resume else None
            if recovered:
                for i in range(1,len(recovered[0]['windows'])+1):
                    tr.rpc_complete.add(i);tr.rtt_complete.add(i);tr.dispatched.update({(i,'rpc'),(i,'rtt')})
            result=controller.collect(plan,*anchor,work.name,approval['rate'],current_rate,
                lambda:runner.discover.discover(plan['application_address']),
                lambda m,j:tr.dispatch(m,j,key if m=='rpc' else None),cp,deadline,
                resilient=True,recovered=recovered,reference_ips=tr.refs)
            write_json(out/'measurement_summary.json',result)
            record.update(schedule_complete=result['schedule_complete'],quality_passed=result['quality_passed'],
                          early_stop=result.get('early_stop'))
    except BaseException as exc:
        e=fault(record.get('phase','startup'),exc)
        record['failure']={'operation':e.operation,'code':e.code,'exit_status':e.status}
        print('Stopped:',e.operation,e.code,flush=True)
    finally:
        key=None
        try:
            write_json(work/'cleanup-started.json',{'campaign':work.name})
            mark('cleanup')
        finally:
            cleanup=lc.teardown(out)
            record['cleanup_verified']=cleanup['verified']
            record['phase']='finished'
            write_json(out/'lifecycle.json',record)
            if cleanup['verified']:write_json(work/'closed.json',{'campaign':work.name})
    archive,exported=archive_results(out);print('Results:',archive)
    return 0 if exported and record['cleanup_verified'] and (record.get('validation_complete') or
                record['schedule_complete'] and record['quality_passed']) else 1


def archive_results(out):
    """Keep the original evidence ZIP even if independent analysis export rejects the evidence."""
    path=runner.archive(out)
    if not (out/'approval.json').exists() or load(out/'approval.json').get('mode')!='production':
        return path,True
    try:
        with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
            tmp=Path(tmp);csvdir=tmp/'analysis'
            export_mainnet_observations.export(path,csvdir)
            combined=tmp/'combined.zip';shutil.copyfile(path,combined)
            with zipfile.ZipFile(combined,'a',zipfile.ZIP_DEFLATED) as z:
                for name in ('rpc.csv','rtt.csv','quality.json'):z.write(csvdir/name,'analysis/'+name)
            with zipfile.ZipFile(combined) as z:
                require(z.testzip() is None,'export','archive_crc')
            os.replace(combined,path)
        return path,True
    except Exception as exc:
        e=fault('independent_export',exc);print('Raw evidence retained. Analysis export failed:',e.operation,e.code,flush=True)
        return path,False


def main(argv=None):
    os.umask(0o077);resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    warnings.simplefilter('error',getpass.GetPassWarning)
    ap=argparse.ArgumentParser(description=__doc__)
    actions=ap.add_mutually_exclusive_group()
    actions.add_argument('--check',action='store_true',help='inspect local installation without network access')
    actions.add_argument('--validate',action='store_true',help='one Jakarta probe/reference pair, zero paid relays')
    actions.add_argument('--plan-only',metavar='CAMPAIGN_ID',
                         help='review regional Terraform plans for an existing unapproved campaign and stop')
    for name in ('resume','cleanup','export'):
        actions.add_argument('--'+name,nargs='?',const='latest',metavar='ID')
    args=ap.parse_args(argv)
    require(not sys.flags.optimize,'environment','disable_python_optimization')
    require(not any(os.getenv(k) for k in ('POCKET_APP_PRIVATE_KEY','POCKET_APP_PRIVATE_KEYS')),'environment','unset_key_environment')
    if args.check:return local_check()
    PRIVATE.mkdir(parents=True,exist_ok=True);RESULTS.mkdir(parents=True,exist_ok=True)
    with runner.campaign_lock(GLOBAL/'.global-run.lock'):
        if args.plan_only is not None:
            return plan_only(args.plan_only)
        if args.export:
            work=select_work(args.export,approved_only=True);path,ok=archive_results(RESULTS/work.name);print('Results:',path);return 0 if ok else 1
        validation=args.validate or (bool(args.resume) and load(select_work(args.resume)/'preparation.json')['mode']=='validation')
        release=dependencies(live=True,cleanup=bool(args.cleanup),validation=validation)
        read=runner.RenewableReads()
        def interrupt(*_):raise KeyboardInterrupt
        signal.signal(signal.SIGTERM,interrupt)
        try:
            if args.resume or args.cleanup:
                work=select_work(args.resume or args.cleanup,approved_only=bool(args.cleanup));out=RESULTS/work.name
                journal=Journal(out/'region-events.jsonl')
                if args.cleanup:
                    a=load(work/'approval.json');v=load(work/'inputs.json');check_identity(work,a,v);account()
                    write_json(work/'cleanup-started.json',{'campaign':work.name})
                    lc=ci.RegionalLifecycle(work,v,life.TerraformIO(TF),read,journal)
                    result=lc.teardown(out);state=load(out/'lifecycle.json') if (out/'lifecycle.json').exists() else {}
                    state.update(campaign=work.name,phase='finished',cleanup_verified=result['verified'])
                    write_json(out/'lifecycle.json',state)
                    if result['verified']:write_json(work/'closed.json',{'campaign':work.name})
                    path,exported=archive_results(out);print('Cleanup verified:',result['verified'],'Results:',path)
                    return 0 if result['verified'] else 1
                require(not (work/'closed.json').exists(),'resume','campaign_closed')
                mode=load(work/'preparation.json')['mode']
            else:
                active=[p for p in PRIVATE.iterdir() if (p/'approval.json').exists() and not (p/'closed.json').exists()]
                require(not active,'launch','existing_campaign_use_resume_or_cleanup')
                mode='validation' if args.validate else 'production'
                name=('mainnetcheck' if args.validate else 'mainnetglobal')+dt.datetime.now(dt.timezone.utc).strftime('-%Y%m%d-%H%M%S-')+secrets.token_hex(3)
                work=PRIVATE/name;work.mkdir();out=RESULTS/name;out.mkdir()
                write_json(work/'preparation.json',{'mode':mode})
                journal=Journal(out/'region-events.jsonl')
            print('Campaign:',work.name,flush=True)
            account()
            plan=load(PLAN);controller.check_design(plan);key=None
            if not (work/'approval.json').exists():
                key=prepare(work,out,mode,plan,read,journal,release)
            return run(work,out,plan,read,journal,key,bool(args.resume))
        finally:read.clear()


if __name__=='__main__':
    try:sys.exit(main())
    except (OSError,ValueError,RuntimeError,KeyError,subprocess.SubprocessError,KeyboardInterrupt) as exc:
        e=fault('controller',exc);print('Stopped:',e.operation,e.code,file=sys.stderr);sys.exit(1)

