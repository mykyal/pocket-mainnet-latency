#!/usr/bin/env python3
"""Generate and inspect real regional base plans only. Never applies or destroys."""
import argparse, concurrent.futures as cf, datetime as dt, ipaddress, json, os, secrets, subprocess, urllib.request, threading
from pathlib import Path
from global_mainnet_infrastructure import ACCOUNT, PROJECT, PROVIDER, REGIONS, write_json, digest, validate_report, make_config, review_base
from plan_mainnet_global import audit

def clean_env():
    return {k:v for k,v in os.environ.items() if not k.startswith(('AWS_','TF_','POCKET_'))}


# Serialize profile access: concurrent regional plans must not race credential refresh.
AUTH_LOCK = threading.Lock()
MIN_CREDENTIAL_SECONDS = 180
EXPIRY_MARGIN_SECONDS = 60

class AuthenticationError(RuntimeError):
    pass

class TerraformError(RuntimeError):
    def __init__(self, operation, expired=False):
        super().__init__('Terraform '+operation+' failed; see private regional error log')
        self.expired = expired


def remaining_seconds(expiry):
    return (expiry-dt.datetime.now(dt.timezone.utc)).total_seconds()


def credentials():
    env=clean_env()
    env.update(AWS_PAGER='', AWS_EC2_METADATA_DISABLED='true', TF_IN_AUTOMATION='1')
    def get(argv, e):
        try:
            p=subprocess.run(argv,env=e,capture_output=True,text=True,timeout=60)
            if p.returncode: raise AuthenticationError('AWS authentication failed; run aws login --profile default --region eu-north-1')
            return json.loads(p.stdout)
        except (subprocess.TimeoutExpired, json.JSONDecodeError):
            raise AuthenticationError('AWS authentication response unavailable or invalid') from None
    cmd=['aws','sts','get-caller-identity','--region','eu-north-1','--output','json','--no-cli-pager']
    with AUTH_LOCK:
        if get(cmd+['--profile','default'],env).get('Account') != ACCOUNT:
            raise AuthenticationError('Wrong AWS account')
        c=get(['aws','configure','export-credentials','--profile','default','--format','process'],env)
        if not all(isinstance(c.get(k),str) and c[k] for k in ('AccessKeyId','SecretAccessKey','SessionToken')):
            raise AuthenticationError('Temporary credentials required')
        try:
            expiry=dt.datetime.fromisoformat(c['Expiration'].replace('Z','+00:00'))
            if expiry.tzinfo is None: raise ValueError('missing timezone')
        except (KeyError, TypeError, ValueError, AttributeError):
            raise AuthenticationError('Missing or invalid temporary credential expiration') from None
        if remaining_seconds(expiry)<MIN_CREDENTIAL_SECONDS:
            raise AuthenticationError('Less than 180 seconds of credential validity; refresh AWS login')
        env.update(AWS_ACCESS_KEY_ID=c['AccessKeyId'],AWS_SECRET_ACCESS_KEY=c['SecretAccessKey'],AWS_SESSION_TOKEN=c['SessionToken'])
        try:
            if get(cmd,env).get('Account') != ACCOUNT: raise AuthenticationError('Wrong exported credential account')
            if remaining_seconds(expiry)<MIN_CREDENTIAL_SECONDS: raise AuthenticationError('Credential lifetime too short after verification; refresh AWS login')
        except Exception:
            env.clear()
            raise
        finally:
            c.clear()
    return env, expiry


def check_inputs(plan, infra, controller, historical, fresh, now=None):
    now=now or dt.datetime.now(dt.timezone.utc)
    p=json.loads(plan.read_text()); i=json.loads(infra.read_text()); c=json.loads(controller.read_text()); h=json.loads(historical.read_text()); f=json.loads(fresh.read_text())
    expected={'rpc_attempts':8928,'primary_observations':4464,'repeat_controls':1116,'rtt_attempts':57660,'directed_paths':961,'windows':6,'regions':31,'instances':62}
    if audit(p)!=expected or p['mode']!='planning-only' or p['execution_ready'] is not False or sorted(p['regions'])!=REGIONS:
        raise ValueError('Invalid measurement plan')
    if (i['mode']!='offline-global-infrastructure-review' or i['execution_ready'] is not False or i['plan_sha256']!=digest(plan) or i['controller_review_sha256']!=digest(controller) or i['preflight_sha256']!=digest(historical) or c['plan_sha256']!=digest(plan) or c['execution_ready'] is not False or i['regions']!=31 or i['instances']!=62 or i['base_resources']!=527 or i['reference_rules']!=961 or i['expiry_minutes']!=240 or i['synthetic_plan_reviews']!={'base':31,'reference':31,'destroy':31} or len(set(i['negative_tests']))!=24 or any(i[k]!=0 for k in ('real_terraform_plans','aws_resources_created','real_relays_sent'))):
        raise ValueError('Infrastructure checkpoint or source hashes do not match')
    validate_report(h)
    if fresh.resolve()==historical.resolve(): raise ValueError('Fresh preflight must be a separate file')
    age=(now-dt.datetime.fromisoformat(f['timestamp_utc'])).total_seconds()
    if not 0<=age<=7200: raise ValueError('Fresh preflight must be less than two hours old')
    return validate_report(f)


def tf_call(tf,directory,env,*argv,timeout=600):
    if not argv or argv[0] not in ('init','validate','plan','show'):
        raise ValueError('Only read-only Terraform planning operations allowed')
    p=subprocess.run([str(tf),*argv],cwd=directory,env=env,capture_output=True,text=True,timeout=timeout)
    if p.returncode:
        from campaign_diagnostics import process_failure
        diagnostic = p.stderr or (p.stdout if argv[0] in ('init', 'validate') else '')
        failure=process_failure('tf_'+argv[0],p.returncode,diagnostic)
        if failure.code!='expired_token': raise failure
        raise TerraformError(argv[0], expired=argv[0]=='plan' and 'ExpiredToken' in (p.stdout+'\n'+p.stderr))
    return p.stdout


def plan_region(tf, d, region, row, local_env):
    # Validate locally, then acquire a new verified credential snapshot immediately before plan.
    attempts=0
    try:
        tf_call(tf,d,local_env,'validate','-no-color')
        for attempt in (1,2):
            env,expiry=credentials()
            try:
                env['TF_PLUGIN_CACHE_DIR']=local_env['TF_PLUGIN_CACHE_DIR']
                lifetime=remaining_seconds(expiry)
                if lifetime<MIN_CREDENTIAL_SECONDS:
                    raise AuthenticationError('Credential lifetime too short before planning')
                attempts+=1
                timeout=min(600,int(lifetime-EXPIRY_MARGIN_SECONDS))
                tf_call(tf,d,env,'plan','-input=false','-no-color','-out=base.tfplan',timeout=timeout)
                break
            except TerraformError as exc:
                if not exc.expired or attempt==2: raise
                # No apply occurred. Only discard a failed plan output in this new directory.
                (d/'base.tfplan').unlink(missing_ok=True)
                print(region,'expired token during plan; re-exporting credentials once',flush=True)
            finally:
                env.clear()
        p=json.loads(tf_call(tf,d,local_env,'show','-json','base.tfplan'))
        cfg=json.loads((d/'main.tf.json').read_text())
        result=review_base(p,row,cfg)
        result.update(config_sha256=digest(d/'main.tf.json'),plan_sha256=digest(d/'base.tfplan'),credential_plan_attempts=attempts)
        return result
    except Exception as e:
        (d/'review-error.txt').write_text(str(e)+'\n')
        code=('authentication' if isinstance(e,AuthenticationError) else 'expired_token' if isinstance(e,TerraformError) and e.expired else 'plan_or_review')
        return {'region':region,'status':'failed','error_type':type(e).__name__,'stage':code,'credential_plan_attempts':attempts}


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    for name in ('plan','infra','controller','historical','fresh','output'):
        ap.add_argument('--'+name,required=True,type=Path)
    a=ap.parse_args(); os.umask(0o077)
    rows=check_inputs(a.plan,a.infra,a.controller,a.historical,a.fresh)
    root=Path(__file__).resolve().parent.parent
    tf=root/'.tools/terraform'
    if not tf.is_file(): raise SystemExit('Project Terraform executable missing')
    verified,_=credentials(); verified.clear()
    env=clean_env(); env.update(AWS_PAGER='',AWS_EC2_METADATA_DISABLED='true',TF_IN_AUTOMATION='1')
    try:
        out=a.output.resolve(); out.mkdir(parents=True,exist_ok=True)
        cache=out/'.provider-cache'; cache.mkdir(mode=0o700,exist_ok=True)
        env['TF_PLUGIN_CACHE_DIR']=str(cache)
        with urllib.request.urlopen('https://checkip.amazonaws.com',timeout=15) as f:
            ip=ipaddress.IPv4Address(f.read(100).decode().strip())
        if not ip.is_global: raise ValueError('Controller must have public IPv4')
        campaign='mainnetglobal-'+dt.datetime.now(dt.timezone.utc).strftime('%Y%m%d-%H%M%S')+'-'+secrets.token_hex(3)
        work=out/'infrastructure'/campaign; work.mkdir(parents=True,mode=0o700,exist_ok=False)
        subprocess.run(['ssh-keygen','-q','-t','ed25519','-N','','-f',str(work/'controller_ssh')],check=True,timeout=30)
        public_key=(work/'controller_ssh.pub').read_text().strip()
        hashes={'plan_sha256':digest(a.plan),'infrastructure_review_sha256':digest(a.infra),'controller_review_sha256':digest(a.controller),'historical_preflight_sha256':digest(a.historical),'fresh_preflight_sha256':digest(a.fresh)}
        write_json(work/'fresh_preflight.json',json.loads(a.fresh.read_text()))
        write_json(work/'manifest.json',{'campaign':campaign,'project':PROJECT,'account':ACCOUNT,'regions':REGIONS,'network':'main','controller_cidr':str(ip)+'/32','phase':'base-plan-only','expiry_minutes':240,**hashes})
        print('Private campaign directory:',work,flush=True)
        failed={}
        for region in REGIONS:
            d=work/region; d.mkdir(mode=0o700)
            write_json(d/'main.tf.json',make_config(rows[region],campaign,public_key,str(ip)+'/32'))
            try:
                tf_call(tf,d,env,'init','-input=false','-no-color')
                print(region,'initialised',flush=True)
            except Exception as e:
                failed[region]={'region':region,'status':'failed','error_type':type(e).__name__,'stage':'init'}
                print(region,'INIT FAILED',flush=True)
        results=list(failed.values())
        with cf.ThreadPoolExecutor(max_workers=3) as pool:
            for task in cf.as_completed([pool.submit(plan_region,tf,work/r,r,rows[r],env) for r in REGIONS if r not in failed]):
                v=task.result(); results.append(v); print(v['region'],v['status'].upper(),flush=True)
        results.sort(key=lambda r:r['region']); n=sum(r['status']=='passed' for r in results)
        report={'mode':'real-base-plan-only','execution_ready':False,'campaign':campaign,'network':'main','provider_version':PROVIDER,'credential_policy':'verified per-region export; minimum 180s validity; 60s expiry margin; one explicit ExpiredToken retry','created_at_utc':dt.datetime.now(dt.timezone.utc).isoformat(),'regions_planned':n,'all_plans_passed':n==31,'planned_instances':2*n,'base_creates':17*n,'future_reference_rules':961,'passed_plan_updates':0,'passed_plan_deletes':0,'aws_resources_created':0,'real_relays_sent':0,**hashes,'region_plans':results,'limitations':['Actual provider plans do not prove capacity or create permission.','Reference ingress is not planned until verified probe IP addresses exist.','Live deployment adapter, cost approval and cleanup remain unvalidated. Never manually apply these plans.']}
        write_json(work/'global_base_plan_review.json',report); write_json(out/'global_base_plan_review.json',report)
        print(f'{n}/31 base plans passed; {17*n} reviewed creations; {2*n} reviewed instances.',flush=True)
        print('PLAN ONLY: no resources created. Report:',out/'global_base_plan_review.json',flush=True)
        return 0 if n==31 else 1
    finally: env.clear()

if __name__=='__main__': raise SystemExit(main())
