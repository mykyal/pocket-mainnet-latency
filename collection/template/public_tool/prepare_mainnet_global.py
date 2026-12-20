#!/usr/bin/env python3
"""Generate and inspect real regional base plans only. Never applies or destroys."""
import argparse, concurrent.futures as cf, datetime as dt, ipaddress, json, os, secrets, subprocess, urllib.request, threading
from pathlib import Path
from global_mainnet_infrastructure import ACCOUNT, PROJECT, PROVIDER, REGIONS, write_json, digest, validate_report, make_config, review_base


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
