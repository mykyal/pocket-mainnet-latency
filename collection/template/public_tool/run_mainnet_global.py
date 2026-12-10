#!/usr/bin/env python3
"""Unified MainNet campaign runner: read-only check, explicitly approved run, emergency cleanup.
The rehearsal exercises orchestration with injected I/O; never launch from a rehearsal report alone.
"""
import argparse, contextlib, datetime as dt, fcntl, getpass, ipaddress, json, os, resource, signal, socket, struct, subprocess, sys, threading, time, urllib.request, warnings, zipfile, re
from pathlib import Path
import discover, launch, mainnet_worker as worker, run_mainnet_pilot as pilot
import global_mainnet_infrastructure as infra
import global_mainnet_execution_gate as gate
import global_mainnet_lifecycle as life
import global_mainnet_transport as transport
import global_mainnet_controller as controller
import prepare_mainnet_global as auth
import review_mainnet_global_cost as pricing

HERE=Path(__file__).resolve().parent
ROOT=HERE.parent
TF=ROOT/'.tools/terraform'
BIN=ROOT/'.tools/pocket-ap-mainnet'
need=infra.require
load=lambda p:json.loads(Path(p).read_text())
APPROVED_COST='0800d8c6d7a6b0139f6f9ab165323b4be42e72f04d1ac5585101516b34bde4ed'
APPROVED_CAMPAIGN='mainnetglobal-20261204-162006-75870c'
TRANSPORT_HASH='6aa318d5dea5663ca5b2686e37f3a5ddd3cb41439a2efc8928bd86816e397eac'
SCRIPT_NAMES=('run_mainnet_global.py','global_mainnet_execution_gate.py','global_mainnet_lifecycle.py','global_mainnet_transport.py','global_mainnet_controller.py','global_mainnet_infrastructure.py','prepare_mainnet_global.py','review_mainnet_global_cost.py','run_mainnet_pilot.py','mainnet_aws_lifecycle.py','discover.py','launch.py','measurement_contract.py','pilot_bridge.py','mainnet_worker.py','plan_mainnet_global.py','global_mainnet_resilience.py')

def utc():return dt.datetime.now(dt.timezone.utc).isoformat()

def persist(path,obj,exclusive=False):
    path=Path(path); tmp=path.with_suffix(path.suffix+'.tmp')
    if exclusive:need(not path.exists(),'Checkpoint already exists')
    with tmp.open('w') as f:
        json.dump(obj,f,indent=2,allow_nan=False);f.write('\n');f.flush();os.fsync(f.fileno())
    os.chmod(tmp,0o600);os.replace(tmp,path)
    fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)

@contextlib.contextmanager
def campaign_lock(path):
    with Path(path).open('a+') as f:
        try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise ValueError('Another campaign or cleanup is running') from None
        try:yield
        finally:fcntl.flock(f,fcntl.LOCK_UN)

class RenewableReads:
    """Cache only read credentials in memory; every refresh verifies exact account.
    Terraform mutations still use their own verified per-operation export.
    """
    def __init__(self,export=auth.credentials,run=subprocess.run,mono=time.monotonic,remaining=auth.remaining_seconds):
        self.export=export;self.run=run;self.mono=mono;self.remaining=remaining;self.lock=threading.Lock();self.env=None;self.expiry=None;self.refresh_at=0
    def snapshot(self):
        with self.lock:
            if self.env is None or self.mono()>=self.refresh_at or self.remaining(self.expiry)<180:
                if self.env is not None:self.env.clear();self.env=None
                e,expiry=self.export()
                if self.remaining(expiry)<180:e.clear();raise ValueError('Read credentials expire too soon')
                self.env=e;self.expiry=expiry;self.refresh_at=self.mono()+120
            return dict(self.env)
    def clear(self):
        with self.lock:
            if self.env is not None:self.env.clear();self.env=None
    def __call__(self,region,*args):
        need(region in infra.REGIONS and len(args)>=2 and args[0]=='ec2' and (args[1].startswith('describe-') or args[1]=='get-console-output'),'Only regional EC2 reads allowed')
        for attempt in range(2):
            e=self.snapshot()
            try:p=self.run(['aws',*args,'--region',region,'--output','json','--no-cli-pager','--cli-connect-timeout','5','--cli-read-timeout','20'],env=e,capture_output=True,text=True,timeout=60)
            finally:e.clear()
            if p.returncode==0:return json.loads(p.stdout)
            if attempt==0 and 'ExpiredToken' in p.stderr:self.clear();continue
            from campaign_diagnostics import process_failure
            raise process_failure(args[1],p.returncode,p.stderr)


def verify_transport(path,gate_path,plan_path):
    r=load(path); need(infra.digest(path)==TRANSPORT_HASH,'Transport review differs from audited report')
    need(r['mode']=='offline-global-transport-rehearsal' and r['execution_ready'] is False and r['not_measurement_data'] is True and r['plan_sha256']==infra.digest(plan_path) and r['gate_sha256']==infra.digest(gate_path),'Transport source mismatch')
    need((r['authenticated_mock_hosts'],r['staged_mock_probes'],r['mock_status_samples'],r['real_local_subprocesses'],r['synthetic_rpc'],r['synthetic_rtt'])==(62,31,93,124,1488,9610) and len(set(r['negative_checks']))==20 and r['real_relays_sent']==r['aws_resources_created']==0,'Incomplete transport rehearsal')
    return r


def report_bundle(a,strict=True):
    need(infra.digest(a.cost)==APPROVED_COST,'Cost review differs from approved report; obtain renewed approval')
    b,pre,c=gate.reports(a.base,a.fresh,a.cost,a.plan,a.infra,a.controller,a.historical)
    need(b['campaign']==APPROVED_CAMPAIGN,'Campaign differs from approved campaign')
    r=load(a.gate); p=load(a.plan)
    need(r['mode']=='read-only-execution-gate' and r['campaign']==b['campaign'] and r['planning_budget_approved'] is True and r['deployment_approved'] is False and r['verified_saved_plans']==infra.REGIONS and r['logical_attempts']==8937 and r['approved_aws_usd']=='11.00' and r['approved_nominal_pokt']=='3.00','Execution gate mismatch')
    for path,k in ((a.base,'base_review_sha256'),(a.fresh,'fresh_preflight_sha256'),(a.cost,'cost_review_sha256'),(a.plan,'plan_sha256')):need(r[k]==infra.digest(path),'Execution gate source mismatch: '+k)
    verify_transport(a.transport,a.gate,a.plan)
    return validated_bundle(a,b,pre,c,p,strict=strict)

def validated_bundle(a,b,pre,c,p,strict=True):
    controller.check_design(p)
    need(p['client_sha256']==launch.CLIENT_SHA,'Unexpected client')
    work=a.base.resolve().parent/'infrastructure'/b['campaign']; m=load(work/'manifest.json')
    need(work.is_dir() and not work.is_symlink() and m['campaign']==b['campaign'] and m['account']==infra.ACCOUNT and m['project']==infra.PROJECT and m['regions']==infra.REGIONS and m['network']=='main' and m['expiry_minutes']==240 and m['phase']=='base-plan-only','Private campaign identity mismatch')
    for k in ('plan_sha256','infrastructure_review_sha256','controller_review_sha256','historical_preflight_sha256','fresh_preflight_sha256'):need(m[k]==b[k],'Private manifest source mismatch')
    need(infra.digest(work/'global_base_plan_review.json')==infra.digest(a.base) and load(work/'fresh_preflight.json')==load(a.fresh),'Private campaign reports changed')
    for region in infra.REGIONS:
        d=work/region;need(d.is_dir() and not d.is_symlink(),'Unsafe private region directory')
        need(all(not x.is_symlink() for x in (d/'main.tf.json',d/'terraform.tfstate',d/'reference.tf.json')),'Unsafe state/config symlink')
    if strict:
        age_check(b,c,load(a.fresh));need(BIN.is_file() and os.access(BIN,os.X_OK) and infra.digest(BIN)==launch.CLIENT_SHA,'Wrong guarded executable')
    return b,pre,c,p,work,m


def age_check(b,c,fresh,now=None):
    now=now or dt.datetime.now(dt.timezone.utc)
    ages=[(now-dt.datetime.fromisoformat(s)).total_seconds() for s in (b['created_at_utc'],c['quoted_at_utc'],fresh['timestamp_utc'])]
    need(all(0<=age<=7200 for age in ages),'Reports older than two hours; regenerate plans and obtain renewed cost approval')
    return ages


def read_rate():
    # Retry only read-only transport failures. Invalid schemas or over-budget rates fail closed.
    for attempt in range(2):
        try:
            s=discover.query(['pocketd','query','service','show-service','eth','--network=main','--output','json'])['service']
            p=discover.query(['pocketd','query','shared','params','--network=main','--output','json'])['params']
            break
        except (ValueError,subprocess.SubprocessError,OSError) as e:
            if attempt or (isinstance(e,ValueError) and not str(e).startswith('Read-only network query failed:')):raise
            time.sleep(1)
    return controller.price(s,p,3_000_000)


def approved_rate(c):return {**c['relay_estimate'],'nominal_ceiling_upokt':3_000_000}


def clock_preflight():
    # Two independent responding NTP hosts, at least one bounded sample per host.
    result=[];epoch=2208988800
    for host in ('time.cloudflare.com','time.google.com','time.windows.com'):
        for _ in range(2):
            try:
                with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as s:
                    s.settimeout(3);s.connect((host,123));packet=bytearray(48);packet[0]=0x23
                    t1=time.time();v=t1+epoch;struct.pack_into('!II',packet,40,int(v),int((v%1)*2**32));s.send(packet);data=s.recv(512);t4=time.time()
                need(len(data)>=48 and data[0]>>6!=3 and data[0]&7==4 and 1<=data[1]<=15 and data[24:32]==packet[40:48],'Invalid NTP reply')
                def decode(x):a,b=struct.unpack('!II',x);return a-epoch+b/2**32
                t2=decode(data[32:40]);t3=decode(data[40:48]);delay=(t4-t1)-(t3-t2);off=((t2-t1)+(t3-t4))/2
                if 0<=delay and abs(off)+delay/2<=.05:result.append({'host':host,'offset_s':off,'delay_s':delay});break
            except (OSError,ValueError,struct.error):pass
    need(len({x['host'] for x in result})>=2,'Local clock not verified within 50ms diagnostic bound')
    return result


def verify_prices(c):
    def one(r):return {'region':r,'compute':pricing.quote(r,'compute'),'storage':pricing.quote(r,'storage')}
    values,errors=life.parallel(one,infra.REGIONS,6);need(not errors and set(values)==set(infra.REGIONS),'Fresh AWS price check failed')
    rows=[values[r] for r in infra.REGIONS];old={r['region']:r for r in c['regions']}
    for x in rows:
        for k in ('compute','storage'):need(gate.D(x[k]['usd'])<=gate.D(old[x['region']][k]['usd']),'AWS unit price increased; review before execution')
    result=pricing.calculate(rows);need(gate.D(result['planning_envelope_usd'])<=gate.D(11),'AWS nominal planning budget exceeded');return result


def project_inventory(region,read):
    # Check all campaigns under this exact project tag before any apply.
    f=['--filters','Name=tag:Project,Values='+infra.PROJECT]
    a=read(region,'ec2','describe-instances',*f)
    counts={'instances':sum(i['State']['Name']!='terminated' for r in a['Reservations'] for i in r['Instances'])}
    for op,k,_ in life.OPS:counts[k]=len(read(region,'ec2',op,*f)[k])
    need(set(counts)==set(infra.INVENTORY_KEYS),'Incomplete preflight inventory')
    need(not any(counts.values()),'Existing global project resources; resolve before deploying')
    return counts


def live_check(a,b,pre,c,p,work,m,read,*,fresh_quote=False):
    gate.check_saved(work,b,pre,a.base,a.fresh,lambda d:gate.local_plan_show(TF,d))
    sample=worker.read_chain_sample()
    with urllib.request.urlopen('https://checkip.amazonaws.com',timeout=15) as f:ip=str(ipaddress.IPv4Address(f.read(100).decode().strip()))
    need(ip+'/32'==m['controller_cidr'],'Controller IP changed; regenerate infrastructure plans')
    e,expiry=auth.credentials();e.clear()
    counts,errors=life.parallel(lambda r:project_inventory(r,read),infra.REGIONS,8)
    need(not errors and len(counts)==31,'Global project inventory unavailable or nonempty')
    prices=c['aws_estimate'] if fresh_quote else verify_prices(c);rate=read_rate();controller.same_or_lower_rate(rate,approved_rate(c))
    snap=discover.discover(p['application_address']);targets=None
    try:targets=launch.eligible_targets(snap,'eth',p['selected_domains'],{x['hostname']:x for x in p['candidate_targets']})
    except (ValueError,KeyError,StopIteration):pass # availability may rotate; wait safely before any relay
    clock=clock_preflight();ages=age_check(b,c,load(a.fresh))
    return {'mode':'read-only-global-runner-check','campaign':b['campaign'],'execution_ready':False,'deployment_approved':False,'verified_plans':31,'empty_project_inventories':31,'clock_samples':clock,'chain_status':sample,'current_price_estimate':prices,'rate':rate,'current_session_targets_available':targets is not None,'report_ages_seconds':ages,'temporary_credential_seconds_at_check':auth.remaining_seconds(expiry),'plan_sha256':infra.digest(a.plan),'cost_sha256':infra.digest(a.cost),'base_sha256':infra.digest(a.base),'fresh_sha256':infra.digest(a.fresh),'scripts':{s:infra.digest(HERE/s) for s in SCRIPT_NAMES},'aws_resources_created':0,'real_relays_sent':0}


def bounded_phase(label,fn,deadline,checkpoint,mono=time.monotonic):
    # Complete only the current wave after a regional failure. Never reapply.
    vals={}
    for i in range(0,31,8):
        need(mono()+120<deadline,'Insufficient setup time')
        regions=infra.REGIONS[i:i+8];v,e=life.parallel(fn,regions,8);vals.update(v)
        checkpoint(label,{'completed_regions':sorted(vals),'errors':e})
        need(not e and set(v)==set(regions),label+' failed; no retries')
    return vals


def orchestrate(plan,campaign,approved,key,out,lc,transport_factory,qualify,rate,discovery,*,age=24,mono=time.monotonic,now=time.time,sleep=time.sleep,cleanup_sleep=time.sleep,resilient=False):
    """Single-use orchestration. Caller owns exclusive lock + durable execution marker.
    Actual lifecycle/transport/controller are wired below; injected only in offline tests.
    """
    out=Path(out); deadline=mono()+210*60; setup_deadline=deadline-6*controller.WINDOW_SECONDS-60
    record={'campaign':campaign,'collection_complete':False,'cleanup_verified':False,'phase':'starting','started_utc':utc(),'qualification_reserved':0}
    if resilient:record.update(schedule_complete=False,quality_passed=False)
    def cp(name,value):persist(out/(name+'.json'),value,exclusive=name.startswith('window-'))
    def mark(phase):record['phase']=phase;cp('lifecycle',record);print('PHASE:',phase,flush=True)
    try:
        mark('base');nodes_by=bounded_phase('base-progress',lambda r:lc.base(r,setup_deadline),setup_deadline,cp,mono)
        nodes=[n for r in infra.REGIONS for n in nodes_by[r]];transport.node_inventory(nodes);ips=lc.prepare_ips(nodes);groups={n['region']:n['security_group_id'] for n in nodes if n['role']=='reference'}
        mark('reference');rules=bounded_phase('reference-progress',lambda r:lc.reference(r,ips,groups[r],setup_deadline),setup_deadline,cp,mono);need(sum(rules.values())==961,'Incomplete reference rules')
        mark('transport');tr=transport_factory(nodes,setup_deadline);prepared=tr.prepare();need(prepared=={'authenticated':62,'ready':62,'staged':31,'read_only_smoke_samples':93},'Incomplete transport preparation');cp('transport-prepared',prepared)
        # Give dispatch the full collection deadline only after setup succeeds.
        tr.deadline=deadline
        mark('qualification');controller.same_or_lower_rate(rate(),approved);record['qualification_reserved']=9;cp('lifecycle',record)
        block,balance,targets=qualify(plan,key,out,setup_deadline,age)
        controller.same_or_lower_rate(rate(),approved)
        mark('collection');result=controller.collect(plan,block,balance,targets,campaign,approved,rate,discovery,lambda mode,jobs:tr.dispatch(mode,jobs,key if mode=='rpc' else None),cp,deadline,preferred_age=age,now=now,mono=mono,sleep=sleep,resilient=resilient)
        need(result['collection_complete'] is True,'Collection incomplete');record['collection_complete']=True;cp('measurement_summary',result)
        if resilient:record.update(schedule_complete=result['schedule_complete'],quality_passed=result['quality_passed'])
    except BaseException as exc:
        record['failure_type']=type(exc).__name__;record['failure_code']=str(exc) if type(exc) is ValueError and str(exc) in ('Insufficient campaign time','Controller wall clock moved during collection','Controller wall clock moved during transport','Campaign deadline exceeded','Unsafe worker failure','RPC attribution mismatch','RPC timing/session mismatch','Nominal global estimate exceeds approved ceiling','Relay price increased since approval','Qualification session cutoff') else 'see_phase_evidence';record['failed_phase']=record['phase'];print('STOP:',record['failed_phase'],record['failure_type'],'; cleanup required',flush=True)
    finally:
        # Never allow a checkpoint-write failure to suppress cleanup.
        try:mark('cleanup')
        except Exception:pass
        try:
            cleanup=lc.cleanup(out/'cleanup.json',sleep=cleanup_sleep);record['cleanup_verified']=cleanup['verified'] is True
        except BaseException as exc:record['cleanup_error_type']=type(exc).__name__
        record['phase']='finished';record['ended_utc']=utc();cp('lifecycle',record)
    return record


def execute_campaign(a,b,pre,c,p,work,m,read,checked,key,*,age=24,resilient=False):
    """Real adapter wiring, held behind the next explicit deployment gate.
    Caller must hold campaign_lock and have repeated all live checks. Not a CLI action.
    """
    need(checked['mode']=='read-only-global-runner-check' and checked['campaign']==b['campaign'] and checked['cost_sha256']==(infra.digest(a.cost) if resilient else APPROVED_COST) and checked['plan_sha256']==infra.digest(a.plan),'Missing pre-execution verification')
    if resilient:
        need(checked.get('explicit_deployment_confirmation') is True and checked.get('approved_aws_usd')=='11.00' and checked.get('approved_nominal_pokt')=='3.00' and checked.get('base_sha256')==infra.digest(a.base) and checked.get('fresh_sha256')==infra.digest(a.fresh),'Missing campaign-specific budget approval')
    need(checked['scripts']=={s:infra.digest(HERE/s) for s in SCRIPT_NAMES},'Code changed after pre-execution verification')
    age_check(b,c,load(a.fresh));need(discover.address_from_key(key)==p['application_address'],'Wrong application key')
    need(not (work/'execution-started.json').exists(),'Campaign already attempted')
    out=ROOT/'mainnet/05_global_measurements/results'/b['campaign'];out.mkdir(parents=True,exist_ok=False)
    persist(out/'plan.json',p,exclusive=True);persist(out/'pre-execution-check.json',checked,exclusive=True)
    if resilient:persist(out/'approved-cost.json',c,exclusive=True)
    persist(work/'execution-started.json',{'campaign':b['campaign'],'base_review_sha256':infra.digest(a.base),'started_utc':utc(),'max_logical_attempts':8937},exclusive=True)
    lc=life.Lifecycle(work,b,pre,m,life.TerraformIO(TF),read)
    return orchestrate(p,b['campaign'],approved_rate(c),key,out,lc,lambda nodes,deadline:transport.Transport(work,out,nodes,p,deadline,read=read,resilient=resilient),pilot.qualify_live,read_rate,lambda:discover.discover(p['application_address']),age=age,resilient=resilient)


def archive(out):
    # Explicit allowlist; no infrastructure, environment, private keys or raw Terraform logs.
    names={'lifecycle.json','plan.json','pre-execution-check.json','cleanup.json','measurement_summary.json','qualification.json','base-progress.json','reference-progress.json','host-authentication.json','readiness.json','staging.json','status-load-test.json','transport-prepared.json','collection-progress.json','data-quality.json','approved-cost.json','release-evidence.json','region-events.jsonl','engineering-validation.json','infrastructure-summary.json','coverage-feasibility.json','verified-nodes.json','approval.json'}
    dest=out.parent/(out.name+'-'+dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S%f')+'.zip')
    with zipfile.ZipFile(dest,'x',zipfile.ZIP_DEFLATED) as z:
        for p in sorted(out.iterdir()):
            if p.is_file() and not p.is_symlink() and (p.name in names or re.fullmatch(r'(rpc|rtt)-[1-6]-dispatch\.reserved',p.name) or re.fullmatch(r'window-[1-6]-(snapshot|jobs|quality)\.json',p.name) or re.fullmatch(r'(audit|eligible)-(rpc|rtt)-[1-6]\.json',p.name) or re.fullmatch(r'(rpc|rtt)-[1-6]-[a-z0-9-]+\.jsonl',p.name)):z.write(p,p.name)
    return dest


def main():
    os.umask(0o077);resource.setrlimit(resource.RLIMIT_CORE,(0,0));warnings.simplefilter('error',getpass.GetPassWarning);need(not sys.flags.optimize,'Do not use Python -O')
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('action',choices=['check','cleanup']) # Live entrypoint deliberately not exposed until integration review.
    for k in ('base','fresh','cost','plan','infra','controller','historical','gate','transport'):ap.add_argument('--'+k,type=Path,required=True)
    ap.add_argument('--output',type=Path);a=ap.parse_args();need(not any(os.environ.get(k) for k in ('POCKET_APP_PRIVATE_KEY','POCKET_APP_PRIVATE_KEYS')),'Unset private-key environment variables')
    b,pre,c,p,work,m=report_bundle(a,strict=a.action=='check');read=RenewableReads();lock=ROOT/'mainnet/05_global_measurements/.global-run.lock'
    try:
        with campaign_lock(lock):
            if a.action=='check':
                need(a.output is not None and not a.output.exists(),'Choose a new check report path');result=live_check(a,b,pre,c,p,work,m,read);persist(a.output,result,exclusive=True);print('PASS: live read-only pre-execution check; no AWS resources or relays')
            else:
                marker=load(work/'execution-started.json');need(marker['campaign']==b['campaign'] and marker['base_review_sha256']==infra.digest(a.base),'Missing or mismatched execution marker')
                need(input('Type CLEANUP '+b['campaign']+': ')=='CLEANUP '+b['campaign'],'Cleanup not approved')
                out=ROOT/'mainnet/05_global_measurements/results'/b['campaign'];out.mkdir(parents=True,exist_ok=True)
                result=life.Lifecycle(work,b,pre,m,life.TerraformIO(TF),read).cleanup(out/'cleanup.json');print('Cleanup verified:',result['verified'],'Archive:',archive(out));return 0 if result['verified'] else 1
    finally:read.clear()
    return 0
if __name__=='__main__':
    try:sys.exit(main())
    except (ValueError,RuntimeError,KeyError,OSError,subprocess.SubprocessError) as e:print('STOP:',type(e).__name__,str(e) if type(e) in (ValueError,RuntimeError) else 'See local files; no secret diagnostics',file=sys.stderr);sys.exit(1)
