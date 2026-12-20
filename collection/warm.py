#!/usr/bin/env python3
"""Private warm campaign. No implicit deployment, relay, retry or resume."""
import argparse
from contextlib import contextmanager
import datetime as dt
from decimal import Decimal
import fcntl
import getpass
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
import tempfile
import time
import warnings
import zipfile

sys.dont_write_bytecode=True
sys.path.insert(0,str(Path(__file__).resolve().parent/'controller'))
from protocol import (BUILD,ROOT,NS,REGIONS,CLIENT,TERRAFORM,POLICY,LIMITS,layout_hash,CAMPAIGN,layout,save,digest,
                      hash_obj,encode,decode,need,discover,sync)
import infrastructure as infra
import coordinator
import campaign
import evidence
from evidence import load

HOME=ROOT.parent/'private-v2'
VERSION='warm-1.1-local'
manifest=ROOT/'SHA256SUMS'
STAMP=HOME/'verified-warm-local.json'
def source():
    files={}
    for line in manifest.read_text().splitlines():
        h,rel=line.split('  ',1)
        f=ROOT/rel
        need(f.resolve()==f and f.is_file() and rel not in files and digest(f)==h,'release_manifest_mismatch')
        files[rel]=h
    needed={str(f.relative_to(ROOT)) for f in ROOT.rglob('*.py') if '.venv' not in f.parts}
    need(needed<=set(files) and set(infra.REMOTE)<=set(files),'unknown_collection_source')
    return digest(manifest)


def private_home():
    need(not HOME.is_symlink() and HOME.resolve()==HOME and not HOME.is_relative_to(ROOT),'private_root')
    HOME.mkdir(mode=0o700,exist_ok=True)
    need(HOME.stat().st_uid==os.getuid() and not HOME.stat().st_mode&0o077,'private_directory_permissions')


def workdir(name):
    need(bool(re.fullmatch(CAMPAIGN,name)),'invalid_campaign_id')
    base=HOME/name
    need(not base.is_symlink() and base.resolve()==base,'unsafe_work_path')
    return base


def approved(review):
    return dict(campaign=review['campaign'],scope=review.get('purpose',review['mode']),review=hash_obj(review),
                account=review['account'],cost=review['quote']['planning_usd'],
                nominal_pokt=review['quote']['nominal_pokt'],limit=review['budget']['total_logical_relay_ceiling'])


def account_and_tools(ci,tf,paid=False):
    for name in ['aws','ssh','scp','ssh-keygen','ssh-keyscan']+(['curl','pocketd'] if paid else []):
        need(shutil.which(name),'missing_'+name)
    aws=subprocess.run(['aws','--version'],capture_output=True,timeout=12)
    need(aws.returncode==0 and b'aws-cli/2.' in aws.stdout+aws.stderr,'aws_cli_v2_required')
    need(digest(tf)==TERRAFORM,'terraform_pin')
    env,_=ci.planning.credentials()
    env.clear()


def cleanup_proof(base,review):
    report=load(base/'cleanup.json')
    regions=set(review['regions'])
    keys=set('instances Volumes Vpcs Subnets SecurityGroups InternetGateways RouteTables KeyPairs NetworkInterfaces SecurityGroupRules'.split())
    need(regions==set(REGIONS[review['mode']]) and report['verified'] is True
         and report['campaign']==base.name and report['states']=={r:[] for r in regions}
         and report['destroy_errors']=={} and len(report['inventories'])==2,'unverified_cleanup')
    empty={r:{k:[] for k in keys} for r in regions}
    need(all(x==dict(regions=empty,errors={}) for x in report['inventories']),'inventory_receipt')
    return report


def pending():
    names=[]
    for p in HOME.glob('pv2-*'):
        if not (p/'approval.json').exists():
            continue
        try:
            cleanup_proof(p,load(p/'review.json'))
        except Exception:
            names.append(p.name)
    return names


def short_token(r):
    return 'APPROVE '+r['purpose']+' '+hash_obj(r)[:12]


def agree(r,answer):
    # This challenge is interactive confirmation, not a signature. The receipt and
    # every subsequent check bind the full review hash, account and reviewed costs.
    need(secrets.compare_digest(short_token(r),answer),'approval_mismatch')
    return approved(r)


@contextmanager
def protected():
    old={sig:signal.signal(sig,signal.SIG_IGN) for sig in (signal.SIGINT,signal.SIGTERM,signal.SIGHUP)}
    try:
        yield
    finally:
        for sig,prev in old.items():
            signal.signal(sig,prev)


def archive(base):
    """Allowlist only evidence and receipts. Never copy keys, Terraform state or process environments."""
    dest=base/('private-evidence-'+secrets.token_hex(4)+'.zip')
    files=[p for p in (base/'evidence').glob('*') if p.suffix in ('.json','.jsonl')]
    files += [base/n for n in ('review.json','approval.json','review-digest.json','hosts.json','nodes.json','known_hosts',
                            'cleanup.json','closed.json','partial.json','private-ledger.json','diagnostics.jsonl','eligibility.json')]
    for r in REGIONS[load(base/'review.json')['mode']]:
        files.extend(base/r/n for n in ('review.json','base-apply-intent.json','reference-apply-intent.json',
              'phase-b-review.json','observed-ids.json','destroy-reviewed.json','reference-pin.json','probe-pin.json'))
    hashes={}
    with zipfile.ZipFile(dest,'x',compression=zipfile.ZIP_DEFLATED) as z:
        for f in files:
            if f.is_file() and not f.is_symlink() and f.resolve().is_relative_to(base):
                rel=str(f.relative_to(base))
                hashes[rel]=digest(f)
                z.write(f,rel)
        z.writestr('manifest.json',encode(hashes))
    with zipfile.ZipFile(dest) as z:
        need(z.testzip() is None,'archive_corruption')
    print('Private evidence',dest)


def certify_context(base,r):
    root=base/'evidence'
    meta=load(root/'meta.json')
    nodes=load(base/'nodes.json')
    origins={(v['region'],v['role']) for v in nodes}
    need(len(nodes)==r['budget']['hosts'] and origins=={(x,k) for x in r['regions'] for k in ('probe','reference')},
         'nodes')
    infra.verify_pins(base,nodes)
    hosts=load(base/'hosts.json')
    need(not hosts['failures'] and len(hosts['records'])==len(nodes) and
         {x['node'] for x in hosts['records']}=={x['instance_id'] for x in nodes},'host_receipts')
    for k in ('client','nonce','stage','layout','app','slot','prior','campaign'):
        need(meta[k]==r[k],'review_binding')
    need(meta['review']==hash_obj(r) and meta['scope']==r['mode'] and meta['source']=='validated_measurements'
         and meta['rate']==r['quote']['rate'] and
         meta['references']=={n['region']:n['public_ip'] for n in nodes if n['role']=='reference'},
         'evidence_identity')
    need(meta['purpose']==r['purpose']=='warm' and meta['policy']==r['policy']==POLICY,'wrong_study')
    return meta


def recover(base):
    r,d,ci,diag=open_review(base,True)
    need(load(base/'approval.json')==approved(r),'no_approved_intent')
    if base.name not in pending():
        print('Cleanup already verified. No action required.')
        return
    tf,_=infra.tools(cleanup=True)
    env,_=ci.planning.credentials()
    env.clear()
    life=infra.lifecycle(ci,base,r,tf,diag.Journal(base/'diagnostics.jsonl'),infra.read_adapter(ci))
    with protected():
        result=life.teardown(base)
        if not (base/'closed.json').exists() and not (base/'partial.json').exists():
            diag.write_json(base/'partial.json',evidence.reconcile(base/'evidence',d))
        archive(base)
    need(result['verified'],'cleanup_not_verified')
    print('Two complete empty inventories confirmed.')



def stamp_matches(info):
    return (info.get('release')==VERSION and info.get('build')==BUILD and info.get('manifest')==source()
            and info.get('controller')=='passed' and info.get('offline_only') is True)


def ready():
    binary=ROOT.parent/'pocket-ap'
    need(BUILD['kind']=='local' and binary.resolve()==binary and binary.is_file() and digest(binary)==CLIENT,'local_binary_changed')
    need(STAMP.is_file() and not STAMP.is_symlink(),'verification_required')
    check=load(STAMP)
    need(stamp_matches(check) and check.get('signed_process')=='passed','verification_required')


def verify():
    import signed_check
    need(BUILD['kind']=='local','simulation_cannot_qualify')
    report=load(STAMP) if STAMP.is_file() and not STAMP.is_symlink() else {}
    if not stamp_matches(report):
        print('OFFLINE | six accelerated sessions, fault injection and export checks | local fixtures only',flush=True)
        with tempfile.TemporaryDirectory(dir=HOME) as place:
            result=Path(place)/'record.json'
            env=discover.public_env()
            env.update(TMPDIR=place,OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1')
            test=subprocess.run([sys.executable,'-IB',str(ROOT/'tests/offline.py'),str(result)],
                                env=env,cwd=ROOT,timeout=1800)
            need(test.returncode==0,'offline_tests_failed')
            record=load(result)
            need(record['scope']=='warm' and record['source']=='simulation' and record['rounds']==6
                 and record['verified'] is True and record['issued']<=8940,'test_record')
        report=dict(manifest=source(),release=VERSION,controller='passed',simulation=record,build=BUILD,
                    offline_only=True,signed_process='pending')
    if report['signed_process']=='passed':
        ready()
        print('Already verified locally | same release | no approval carried over.')
        return
    with tempfile.TemporaryDirectory(dir=HOME) as place:
        try:
            report['signed_process']=signed_check.signed_loopback(Path(place))
        except Exception as exc:
            reason=str(exc) if type(exc) is ValueError and re.fullmatch('[a-z_]+',str(exc)) else type(exc).__name__
            report['signed_process']='failed_'+reason
    temp=HOME/('warm-stamp-'+secrets.token_hex(5))
    save(temp,report)
    os.replace(temp,STAMP)
    sync(HOME)
    print('OFFLINE | controller passed | signed client',report['signed_process'],'| no campaign started',flush=True)
    ready()


def settings():
    """Restore public settings only. The new study works without a pilot."""
    for path in sorted(HOME.glob('pv2-*/approval.json'),reverse=True):
        base=workdir(path.parent.name)
        r=load(base/'review.json')
        if (r.get('version'),r.get('purpose')) not in (
             ('2.1.0-rc9','fixed-pilot'),('2.1.0-survey1','survey'),(VERSION,'warm')):
            continue
        need(r['campaign']==base.name and r['source']=='aws_review' and r['client']==CLIENT
             and r['tf']==TERRAFORM and r['approved'] is False and
             load(base/'review-digest.json')==dict(sha256=hash_obj(r)) and load(path)==approved(r)
             and re.fullmatch('[0-9]{12}',r['account']) and discover.ADDRESS_RE.fullmatch(r['app']),
             'invalid_saved_settings')
        cleanup_proof(base,r)
        print('Restored account and public app from local receipts.')
        return r['account'],r['app']
    account=input('Expected AWS account for default profile > ').strip()
    app=input('Public Pocket application address > ').strip()
    need(re.fullmatch('[0-9]{12}',account) and discover.ADDRESS_RE.fullmatch(app),'public_settings')
    return account,app


def show(r):
    q=r['quote']
    d=r['budget']
    print('REVIEW | warm only |',r['campaign'],'| valid through',
          dt.datetime.fromtimestamp(r['expires'],dt.timezone.utc).strftime('%Y-%m-%d %H:%M UTC'))
    print('Default AWS ending',r['account'][-4:],'| public app ending',r['app'][-6:])
    print('31 probes + 31 references | 6 sessions | 4 suppliers | no replacement traffic')
    print(', '.join(r['regions']))
    print('Maximum',d['total_logical_relay_ceiling'],'logical relays including qualification |',
          d['primary'],'primary opportunities |',d['reference_connects'],'TCP checks')
    print('AWS estimate USD',q['planning_usd'],'including USD',q['extra_usd'],
          'allowance | estimated POKT',q['nominal_pokt'],'| no billing cap')
    print('Controller limit 210 min including setup | independent host expiry 240 min | cleanup on exit')
    print('Private review',workdir(r['campaign'])/'review.json',flush=True)


def review(allowance):
    ready()
    need(not pending(),'cleanup_required')
    need(allowance.is_finite() and 0<allowance<100000,'allowance')
    tf,binary=infra.tools()
    account,app=settings()
    name=time.strftime('pv2-%Y%m%d-%H%M%S',time.gmtime())+'-'+secrets.token_hex(6)
    base=workdir(name)
    base.mkdir(mode=0o700)
    print('Read-only preparation',name,flush=True)
    ci,diag,engine=infra.materialize(base,account,True)
    account_and_tools(ci,tf,True)
    d=layout()
    print('Checking public eligibility before infrastructure planning. No resources or relays.',flush=True)
    b=campaign.preparation(app)
    save(base/'eligibility.json',b['snapshot'])
    cidr=ci.public_cidr()
    regions=sorted(d['regions'])
    start=int(time.time())
    journal=diag.Journal(base/'diagnostics.jsonl')
    pre,plans=ci.new_plans(base,regions,tf,cidr,journal)
    print('Regional plans prepared | reading current AWS and Pocket rates',flush=True)
    q=infra.price(ci,d,allowance)
    files=infra.snapshot(base,regions)
    files['eligibility.json']=digest(base/'eligibility.json')
    need(ci.public_cidr()==cidr,'controller_address_changed')
    now=int(time.time())
    expires=min(now+1800,start+7200)
    need(expires>now+120,'plan_too_old')
    data=dict(version=VERSION,campaign=name,source='aws_review',account=account,mode='global',
              purpose='warm',regions=regions,pre=pre,plans=plans,files=files,engine=engine,cidr=cidr,
              client=CLIENT,tf=TERRAFORM,source_digest=source(),app=app,prior=b['targets'],
              nonce=secrets.token_hex(32),stage=hash_obj(infra.stage_manifest()),layout=layout_hash(),
              slot=None,budget=d['budget'],quote=q,created=now,expires=expires,policy=POLICY,
              approved=False,base_creates=17*len(regions),reference_ingress=len(regions)**2,
              time_limits=LIMITS,qualification='four suppliers, three checks each',
              limitations=['No paid retry','Actual invoices can differ','Logical attempts are not a billing cap'])
    save(base/'review.json',data)
    save(base/'review-digest.json',dict(sha256=hash_obj(data)))
    show(data)
    return base


def identity(r,base):
    need(load(base/'review-digest.json')=={'sha256':hash_obj(r)} and r['campaign']==base.name and
         r['version']==VERSION and r['source']=='aws_review' and r['approved'] is False and
         r['mode']=='global' and r['purpose']=='warm' and r['slot'] is None and r['policy']==POLICY and
         r['regions']==sorted(layout()['regions']) and r['layout']==layout_hash() and
         r['budget']==layout()['budget'] and r['tf']==TERRAFORM and r['client']==CLIENT and
         r['time_limits']==LIMITS,'review_contract')


def open_review(base,cleanup=False):
    from protocol import identify
    r=load(base/'review.json')
    identity(r,base)
    ci,diag,h=infra.materialize(base,r['account'],False)
    need(h==r['engine'],'engine_digest')
    for rel,sha in r['files'].items():
        if cleanup and (rel.endswith('base.tfplan') or rel=='eligibility.json'):
            continue
        need(digest(base/rel)==sha,'review_artifact_changed')
    if not cleanup:
        s,t,missing=identify(load(base/'eligibility.json'),r['app'])
        need(not missing and t==r['prior'],'review_supplier_binding')
        need(infra.snapshot(base,r['regions'])=={k:v for k,v in r['files'].items() if k!='eligibility.json'},
             'deployment_snapshot')
        need(r['source_digest']==source() and r['stage']==hash_obj(infra.stage_manifest())
             and r['created']-5<=time.time()<r['expires'],'expired_or_changed_review')
        need(ci.g.validate_report(load(base/'preflight.json'),r['regions'])==r['pre'],'preflight_mismatch')
        need(set(r['plans'])==set(r['regions']),'regional_plans')
    return r,layout(),ci,diag


def approve(base,r,ci):
    show(r)
    print('Approve this one campaign and cleanup. Press Enter to leave without spending.')
    print(short_token(r))
    answer=input('Approval > ').strip()
    if not answer:
        print('No approval. To use the review before it expires run')
        print('python -IB collection/warm.py run',base.name)
        return None,None
    auth=agree(r,answer)
    with warnings.catch_warnings():
        warnings.simplefilter('error',getpass.GetPassWarning)
        key=getpass.getpass('Disposable Pocket application key, hidden > ').strip()
    need(discover.address_from_key(key)==r['app'],'wrong_signing_identity')
    need(time.time()<r['expires'],'expired_review')
    need(infra.price(ci,layout(),Decimal(r['quote']['extra_usd']))==r['quote'],'new_quote_required')
    need(ci.public_cidr()==r['cidr'] and load(base/'review.json')==r and time.time()<r['expires'],
         'review_drift')
    for rel,sha in r['files'].items():
        need(digest(base/rel)==sha,'approval_artifact_changed')
    # Public snapshots from planning have no authority. The full binding is refreshed after staging.
    need(infra.pocket_rate()==r['quote']['rate'],'rate_changed')
    need(time.time()<r['expires'] and source()==r['source_digest'],'review_expired_or_changed')
    return auth,key


def run(base):
    need(sys.stdin.isatty() and sys.stdout.isatty(),'terminal_required')
    ready()
    need(not pending() and not (base/'approval.json').exists(),'existing_or_outstanding_intent')
    r,d,ci,diag=open_review(base)
    tf,binary=infra.tools()
    account_and_tools(ci,tf,True)
    pub=subprocess.run(['ssh-keygen','-y','-f',str(base/'controller_ssh')],stdin=subprocess.DEVNULL,
                       capture_output=True,text=True,timeout=10,check=True).stdout
    need(pub.split()[:2]==(base/'controller_ssh.pub').read_text().split()[:2],'ssh_pair_mismatch')
    auth,key=approve(base,r,ci)
    if auth is None:
        return
    read=infra.read_adapter(ci)
    log=diag.Journal(base/'diagnostics.jsonl')
    life=infra.lifecycle(ci,base,r,tf,log,read)
    root=base/'evidence'
    root.mkdir(mode=0o700)
    start=time.time_ns()
    limit=time.monotonic()+r['time_limits']['setup_s']
    gate=None
    ledger=None
    print('Emergency recovery after exit | python -IB collection/warm.py cleanup',base.name,flush=True)
    save(base/'approval.json',auth)
    try:
        print('Deploying reviewed infrastructure across 31 regions',flush=True)
        nodes,errors=life.provision(limit)
        need(not errors and nodes,'deployment_failed')
        save(base/'nodes.json',nodes)
        def check():
            infra.check_nodes(ci,nodes,r,read)
            infra.verify_pins(base,nodes)
        infra.check_nodes(ci,nodes,r,read)
        print('Authenticating 62 hosts and staging 31 probes',flush=True)
        infra.prepare_hosts(base,nodes,limit,read,log,binary,r['stage'])
        refs={n['region']:n['public_ip'] for n in nodes if n['role']=='reference'}
        m={k:r[k] for k in ('client','nonce','stage','layout','app','slot','prior','campaign','purpose','policy')}
        m.update(source='validated_measurements',scope='global',review=hash_obj(r),rate=r['quote']['rate'],
                 hard_ns=start+r['time_limits']['total_s']*NS,references=refs)
        save(root/'meta.json',m)
        gate=coordinator.Authority(root/'global.jsonl',d)
        candidate,summary=campaign.execute(base,root,m,nodes,binary,key,gate,check)
        certify_context(base,r)
        ledger=candidate
    finally:
        key=None
        with protected():
            if gate:
                gate.abort()
            try:
                print('Cleaning up all reviewed regions',flush=True)
                cleanup=life.teardown(base)
                print('Cleanup verified',cleanup['verified'],flush=True)
                if gate:
                    gate.log.close()
                if ledger is not None and cleanup['verified']:
                    cleanup_proof(base,r)
                    save(base/'private-ledger.json',ledger)
                    save(base/'closed.json',dict(review=hash_obj(r),cleanup=hash_obj(cleanup),ledger=hash_obj(ledger),
                                                time=int(time.time()),result=summary))
                if ledger is None or not cleanup['verified'] or not summary['complete_schedule']:
                    partial=evidence.reconcile(root,d)
                    save(base/'partial.json',partial)
                    print('Partial accounting |',partial['totals'],'| no automatic retry',flush=True)
            finally:
                archive(base)
            if ledger is None and cleanup['verified'] and (root/'round-1.json').is_file():
                try:
                    print('Checking saved rounds after the interruption.',flush=True)
                    analyse(base)
                except Exception:
                    print('Check saved rounds with python -IB collection/warm.py audit',base.name)
    need(cleanup['verified'],'cleanup_not_verified')
    analyse(base)


def analyse(base,export=True):
    r=load(base/'review.json')
    identity(r,base)
    need(load(base/'approval.json')==approved(r) and r['source_digest']==source(),'wrong_release_or_intent')
    cleanup=cleanup_proof(base,r)
    root=base/'evidence'
    count=0
    while (root/f'round-{count+1}.json').exists():
        count+=1
    if not count:
        print('No replayed round |',evidence.reconcile(root,layout())['totals'])
        return
    certify_context(base,r)
    ledger,summary=campaign.audit(root,count,count<6)
    if (base/'closed.json').exists():
        closed=load(base/'closed.json')
        need(closed['review']==hash_obj(r) and closed['cleanup']==hash_obj(cleanup)
             and closed['ledger']==hash_obj(ledger)==digest_ledger(base) and closed['result']==summary,
             'closed_evidence_changed')
    print('REPLAY |',count,'of 6 rounds |',summary['warm'],'valid warm |',summary['reconnects'],
          'reconnections |',summary['tcp'],'valid TCP |',summary['attempts'],flush=True)
    if export:
        print('Preparing measured coverage and filtered tables locally',flush=True)
        import results
        results.export(base,ledger,summary)


def digest_ledger(base):
    return hash_obj(load(base/'private-ledger.json'))


def main():
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    need(not sys.flags.optimize and sys.flags.isolated and sys.version_info>=(3,11),'use_python_IB')
    parser=argparse.ArgumentParser(description=__doc__)
    cmds=parser.add_subparsers(dest='command',required=True)
    cmds.add_parser('verify')
    line=cmds.add_parser('review')
    line.add_argument('--allowance-usd',type=Decimal,default=Decimal('1'))
    for name in ('run','cleanup','audit','analyse'):
        cmds.add_parser(name).add_argument('campaign')
    args=parser.parse_args()
    private_home()
    def stop(*_):
        raise KeyboardInterrupt
    for sig in (signal.SIGTERM,signal.SIGHUP):
        signal.signal(sig,stop)
    path=HOME/'operator.lock'
    need(path.resolve()==path,'unsafe_lock')
    with path.open('a') as fp:
        fcntl.flock(fp,fcntl.LOCK_EX|fcntl.LOCK_NB)
        source()
        if args.command=='verify':
            return verify()
        if args.command=='review':
            need(sys.stdin.isatty() and sys.stdout.isatty(),'terminal_required')
            base=review(args.allowance_usd)
            print('Review only. To use this quote run python -IB collection/warm.py run',base.name)
            return
        base=workdir(args.campaign)
        if args.command=='run':
            run(base)
        elif args.command=='cleanup':
            recover(base)
        else:
            analyse(base,args.command=='analyse')


if __name__=='__main__':
    try:
        main()
    except SystemExit:
        raise
    except BaseException as exc:
        code=str(exc) if type(exc) in (ValueError,campaign.Expired) else str(getattr(exc,'code',type(exc).__name__))
        print('Stopped at',code if re.fullmatch('[A-Za-z0-9_]{1,75}',code) else type(exc).__name__,file=sys.stderr)
        if type(exc).__name__=='AuthenticationError':
            if 'Wrong' in str(exc):
                print('AWS account mismatch. Check the default profile.')
            else:
                print('Log in locally with aws login --profile default --region eu-north-1 --remote')
        if code=='verification_required':
            print('After fixing the local dependency run python -IB collection/warm.py verify')
        if HOME.exists():
            for name in pending():
                print('Unverified cleanup | use the owning release to clean up',name)
        sys.exit(1)
