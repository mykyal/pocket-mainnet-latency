#!/usr/bin/env python3
"""Read-only MainNet AWS readiness scan for the 31 historical Pocket probe regions."""
import argparse
import concurrent.futures as cf
import datetime as dt
import json
import os
import re
from pathlib import Path
import subprocess

ACCOUNT = '__AWS_ACCOUNT_ID__'
PROFILE = 'default'
INSTANCE = 't3.micro'
REGIONS = '''af-south-1 ap-east-1 ap-east-2 ap-northeast-1 ap-northeast-2 ap-northeast-3 ap-south-1 ap-south-2 ap-southeast-1 ap-southeast-2 ap-southeast-3 ap-southeast-4 ap-southeast-5 ap-southeast-7 ca-central-1 ca-west-1 eu-central-1 eu-central-2 eu-north-1 eu-south-1 eu-south-2 eu-west-1 eu-west-2 eu-west-3 il-central-1 mx-central-1 sa-east-1 us-east-1 us-east-2 us-west-1 us-west-2'''.split()
AMI = '/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64'
ENV = {k:v for k,v in os.environ.items() if not k.startswith(('AWS_', 'POCKET_'))}
ENV.update(AWS_PAGER='', AWS_EC2_METADATA_DISABLED='true', AWS_MAX_ATTEMPTS='2')


def aws(region, service, op, *args):
    p = subprocess.run(['aws', service, op, '--profile', PROFILE, '--region', region,
                        '--output', 'json', '--no-cli-pager', '--cli-connect-timeout', '8',
                        '--cli-read-timeout', '20', *args], env=ENV, capture_output=True,
                       text=True, timeout=75)
    if p.returncode:
        from campaign_diagnostics import process_failure
        raise process_failure(op,p.returncode,p.stderr)
    return json.loads(p.stdout)


def check(region):
    r = {'region':region, 'ready':False, 'errors':[], 'quota':None}
    try:
        zones = aws(region,'ec2','describe-availability-zones','--filters','Name=state,Values=available','Name=zone-type,Values=availability-zone')['AvailabilityZones']
        available = {x['ZoneName']:x['ZoneId'] for x in zones}
        offered = {x['Location'] for x in aws(region,'ec2','describe-instance-type-offerings','--location-type','availability-zone','--filters',f'Name=instance-type,Values={INSTANCE}')['InstanceTypeOfferings']}
        suitable = sorted(set(available)&offered)
        r.update(available_zones=available,suitable_zones=suitable)
        if len(suitable)<2: raise RuntimeError('Fewer than two suitable availability zones')
        for role,zone in zip(('probe','reference'),suitable):
            r[role+'_zone']=zone; r[role+'_zone_id']=available[zone]
        ami = aws(region,'ssm','get-parameter','--name',AMI)['Parameter']['Value']
        r['ami_parameter_id'] = ami
        if not re.fullmatch(r'ami-[0-9a-f]+', ami):
            raise RuntimeError('Unexpected SSM AMI identifier')
        images = aws(region,'ec2','describe-images','--image-ids',ami)['Images']
        if len(images)!=1: raise RuntimeError('AMI lookup did not return exactly one image')
        im=images[0]
        r['ami_observed'] = {k:im.get(k) for k in ('ImageId','Name','Architecture','State','OwnerId','ImageOwnerAlias','Public','RootDeviceType','VirtualizationType','CreationDate')}
        if im.get('ImageId') != ami: raise RuntimeError('AMI ID mismatch')
        if im.get('Architecture')!='x86_64': raise RuntimeError('AMI architecture is not x86_64')
        if im.get('State')!='available': raise RuntimeError('AMI state is not available')
        if im.get('Public') is not True: raise RuntimeError('AMI is not public')
        if im.get('RootDeviceType')!='ebs' or im.get('VirtualizationType')!='hvm':
            raise RuntimeError('AMI is not EBS-backed HVM')
        if not re.fullmatch(r'al2023-ami-2023\..+-kernel-.+-x86_64', im.get('Name') or ''):
            raise RuntimeError('Unexpected Amazon Linux 2023 standard AMI name')
        # AWS verifies the owner alias server-side. Regional publisher IDs need not match.
        trusted=aws(region,'ec2','describe-images','--image-ids',ami,'--owners','amazon')['Images']
        if len(trusted)!=1 or trusted[0].get('ImageId')!=ami or trusted[0].get('OwnerId')!=im.get('OwnerId'):
            raise RuntimeError('AMI did not pass AWS Amazon owner filter')
        r['ami']={'id':ami,'name':im['Name'],'architecture':im['Architecture'],'owner_id':im['OwnerId'],'creation_date':im.get('CreationDate'),'owner_verification':'AWS describe-images --owners amazon','public':True}
        active=aws(region,'ec2','describe-instances','--filters','Name=instance-state-name,Values=pending,running,stopping,stopped,shutting-down','Name=tag:Project,Values=PocketSiteInferenceMainnetGlobal')['Reservations']
        r['existing_instances']=[{'id':i['InstanceId'],'state':i['State']['Name']} for group in active for i in group['Instances']]
        if r['existing_instances']: raise RuntimeError('Existing project instances require reconciliation')
        r['ready']=True
    except Exception as e:
        r['errors'].append(str(e))
    # Quota lookup is optional and may be denied by the existing organisation policy.
    if r['ready']:
        try:
            q=aws(region,'service-quotas','get-service-quota','--service-code','ec2','--quota-code','L-1216C47A')['Quota']
            r['quota']={'name':q['QuotaName'],'value':q['Value'],'required_vcpus':4,'sufficient_total_limit':q['Value']>=4}
            if q['Value']<4:
                r['ready']=False; r['errors'].append('Standard On-Demand vCPU quota below four')
        except Exception as e:
            r['quota']={'status':'unknown','reason':str(e)}
    return r


def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    args=parser.parse_args()
    output=args.output.resolve()
    if output.exists(): raise SystemExit('Output already exists; use a new fresh preflight filename')
    output.parent.mkdir(parents=True,exist_ok=True)
    ident=aws('eu-north-1','sts','get-caller-identity')
    if ident['Account']!=ACCOUNT: raise SystemExit('Wrong AWS account; stopping')
    print('READ ONLY | account', ACCOUNT, '| regions',len(REGIONS),flush=True)
    rows=[]
    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        for f in cf.as_completed([ex.submit(check,r) for r in REGIONS]):
            row=f.result(); rows.append(row)
            print(row['region'], 'PASS' if row['ready'] else 'FAIL', 'quota:', (row['quota'] or {}).get('value','unknown'),flush=True)
            if row['errors']: print('  ',row['errors'][0],flush=True)
    rows.sort(key=lambda r:r['region']); n=sum(r['ready'] for r in rows)
    result={'timestamp_utc':dt.datetime.now(dt.timezone.utc).isoformat(),'mode':'read-only','revision':'mainnet-v1-reused-amazon-owner-filter','account_id':ACCOUNT,'instance_type':INSTANCE,'planned_regions':REGIONS,'ready_regions':n,'all_regions_ready':n==len(REGIONS),'planned_instance_count':2*n,'regions':rows,'limitations':['Readiness is not launch permission or capacity. Unknown quota is not a pass on quota. No resource creation or IAM changes performed.']}
    with output.open('x') as handle: handle.write(json.dumps(result,indent=2)+'\n')
    print(f'{n}/{len(REGIONS)} region discovery checks passed. Report: {output}',flush=True)
    print('No AWS resources created or modified.')
    return 0 if n==len(REGIONS) else 1

if __name__=='__main__':
    raise SystemExit(main())
