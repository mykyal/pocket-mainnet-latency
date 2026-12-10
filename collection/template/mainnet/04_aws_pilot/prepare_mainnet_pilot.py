#!/usr/bin/env python3
"""Generate a six-instance MainNet AWS pilot plan. Never applies it."""
import argparse
import collections
import datetime as dt
import ipaddress
import hashlib
import re
import json
import os
from pathlib import Path
import secrets
import subprocess
import urllib.request

ACCOUNT = '__AWS_ACCOUNT_ID__'
REGIONS = ['eu-west-2', 'us-east-1', 'ap-south-1']
PROJECT = 'PocketSiteInferenceMainnetPilot'
PROVIDER = '6.36.0'
CLIENT_SHA = 'ad8e37adab636ccd41c205b3b236dc47b87f4cfcb444b4f2e8a6e696d9e2a3e5'


GLOBAL_REGIONS = 'af-south-1 ap-east-1 ap-east-2 ap-northeast-1 ap-northeast-2 ap-northeast-3 ap-south-1 ap-south-2 ap-southeast-1 ap-southeast-2 ap-southeast-3 ap-southeast-4 ap-southeast-5 ap-southeast-7 ca-central-1 ca-west-1 eu-central-1 eu-central-2 eu-north-1 eu-south-1 eu-south-2 eu-west-1 eu-west-2 eu-west-3 il-central-1 mx-central-1 sa-east-1 us-east-1 us-east-2 us-west-1 us-west-2'.split()

def select_pilot_report(report):
    if (report['account_id'] != ACCOUNT or report['revision'] != 'mainnet-v1-reused-amazon-owner-filter'
            or report['mode'] != 'read-only' or report['all_regions_ready'] is not True
            or report['instance_type'] != 't3.micro' or report['planned_instance_count'] != 62
            or report['ready_regions'] != 31 or sorted(report['planned_regions']) != GLOBAL_REGIONS):
        raise ValueError('Unexpected preflight specification')
    rows = {r['region']:r for r in report['regions']}
    if len(report['regions']) != 31 or sorted(rows) != GLOBAL_REGIONS:
        raise ValueError('Unexpected or duplicate region set')
    for region, r in rows.items():
        a = r['ami_observed']; ami = r['ami']
        if (r['ready'] is not True or r['errors'] or r['existing_instances']
                or r['probe_zone'] == r['reference_zone']
                or r['probe_zone_id'] == r['reference_zone_id']
                or any(r[role+'_zone'] not in r['suitable_zones'] or
                       r['available_zones'][r[role+'_zone']] != r[role+'_zone_id']
                       for role in ('probe','reference'))
                or not re.fullmatch(r'ami-[0-9a-f]{17}',ami['id'])
                or ami['id'] != a['ImageId'] or ami['id'] != r['ami_parameter_id']
                or ami['name'] != a['Name'] or ami['owner_id'] != a['OwnerId']
                or ami['owner_verification'] != 'AWS describe-images --owners amazon'
                or a['Architecture'] != 'x86_64' or a['State'] != 'available'
                or a['Public'] is not True or a['RootDeviceType'] != 'ebs'
                or a['VirtualizationType'] != 'hvm'
                or not re.fullmatch(r'al2023-ami-2023\..+-kernel-.+-x86_64', a['Name'])
                or r['quota'].get('sufficient_total_limit') is False):
            raise ValueError('Invalid preflight row: '+region)
    if len({r['ami']['name'] for r in rows.values()}) != 1:
        raise ValueError('AMI release differs between regions; review before planning')
    return {**report, "planned_regions":REGIONS, "regions":[rows[r] for r in REGIONS], "ready_regions":3, "planned_instance_count":6}



def write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + '\n')
    path.chmod(0o600)


def run(args, **kw):
    return subprocess.run(args, check=True, text=True, **kw)


def aws_json(*args):
    env = {k: v for k, v in os.environ.items() if not k.startswith('AWS_')}
    env.update(AWS_PAGER='', AWS_EC2_METADATA_DISABLED='true')
    result = run(['aws', *args, '--profile', 'default', '--region', 'eu-north-1',
                  '--output', 'json', '--no-cli-pager'], env=env, capture_output=True, timeout=60)
    return json.loads(result.stdout)


def make_config(report, campaign, public_key, controller_cidr):
    if (report['account_id'] != ACCOUNT or not report['all_regions_ready']
            or report['instance_type'] != 't3.micro' or report['planned_instance_count'] != 6
            or len(report['regions']) != 3):
        raise ValueError('Unexpected preflight specification')
    rows = {r['region']: r for r in report['regions']}
    if set(rows) != set(REGIONS):
        raise ValueError('Unexpected region set')
    if ipaddress.IPv4Network(controller_cidr).prefixlen != 32 or not ipaddress.IPv4Network(controller_cidr).network_address.is_global:
        raise ValueError('SSH CIDR must be a single IPv4 address')
    config = {'terraform': {'required_version': '>= 1.17.1, < 2.0.0',
              'required_providers': {'aws': {'source': 'hashicorp/aws', 'version': PROVIDER}}},
              'provider': {'aws': []}, 'resource': {}, 'output': {}}
    R = config['resource']
    def ref(typ, name, attr='id'):
        return '${' + typ + '.' + name + '.' + attr + '}'
    def add(typ, label, alias, **fields):
        R.setdefault(typ, {})[label] = {'provider': 'aws.' + alias, **fields}
    for index, region in enumerate(REGIONS, 1):
        row = rows[region]
        if (not row['ready'] or row['errors'] or row['existing_instances']
                or row['probe_zone'] == row['reference_zone']
                or row['ami']['architecture'] != 'x86_64'
                or row['ami']['owner_verification'] != 'AWS describe-images --owners amazon'
                or row['probe_zone_id'] == row['reference_zone_id']
                or row['quota'].get('sufficient_total_limit') is False):
            raise ValueError('Unexpected regional preflight: ' + region)
        if any(row[k] not in row['suitable_zones'] for k in ['probe_zone', 'reference_zone']):
            raise ValueError('Selected zone not suitable')
        a = region.replace('-', '_')
        config['provider']['aws'].append({'alias': a, 'region': region,
            'allowed_account_ids': [ACCOUNT], 'default_tags': {'tags': {'Project': PROJECT, 'Campaign': campaign}}})
        tag = {'Name': campaign + '-' + region}
        add('aws_vpc', a, a, cidr_block=f'10.{index}.0.0/16', enable_dns_support=True,
            enable_dns_hostnames=True, tags=tag)
        add('aws_internet_gateway', a, a, vpc_id=ref('aws_vpc', a), tags=tag)
        add('aws_route_table', a, a, vpc_id=ref('aws_vpc', a), tags=tag)
        add('aws_route', a, a, route_table_id=ref('aws_route_table', a),
            destination_cidr_block='0.0.0.0/0', gateway_id=ref('aws_internet_gateway', a))
        add('aws_key_pair', a, a, key_name=campaign, public_key=public_key, tags=tag)
        for j, role in enumerate(['probe', 'reference'], 1):
            n = a + '_' + role
            tags = {'Name': campaign + '-' + region + '-' + role, 'Role': role}
            add('aws_subnet', n, a, vpc_id=ref('aws_vpc', a), cidr_block=f'10.{index}.{j}.0/24',
                availability_zone=row[role + '_zone'], map_public_ip_on_launch=False, tags=tags)
            add('aws_route_table_association', n, a, subnet_id=ref('aws_subnet', n),
                route_table_id=ref('aws_route_table', a))
            add('aws_security_group', n, a, name=campaign+'-'+role, description='Temporary research '+role,
                vpc_id=ref('aws_vpc', a), tags=tags)
            add('aws_vpc_security_group_ingress_rule', n+'_ssh', a,
                security_group_id=ref('aws_security_group', n), cidr_ipv4=controller_cidr,
                ip_protocol='tcp', from_port=22, to_port=22, description='Controller SSH only', tags=tags)
            # Both roles may use outbound HTTPS and system services; no inbound public listener.
            add('aws_vpc_security_group_egress_rule', n, a,
                security_group_id=ref('aws_security_group', n), cidr_ipv4='0.0.0.0/0',
                ip_protocol='-1', tags=tags)
            add('aws_instance', n, a, ami=row['ami']['id'], instance_type='t3.micro',
                subnet_id=ref('aws_subnet', n), associate_public_ip_address=True,
                vpc_security_group_ids=[ref('aws_security_group', n)], key_name=ref('aws_key_pair', a, 'key_name'),
                instance_initiated_shutdown_behavior='terminate', disable_api_termination=False,
                credit_specification={'cpu_credits': 'standard'},
                metadata_options={'http_endpoint':'enabled','http_tokens':'required','http_put_response_hop_limit':1},
                root_block_device={'volume_type':'gp3','volume_size':8,'encrypted':True,'delete_on_termination':True},
                user_data=bootstrap(role), tags=tags, volume_tags={**tags,'Project':PROJECT,'Campaign':campaign},
                depends_on=['aws_route.'+a,'aws_route_table_association.'+n,'aws_vpc_security_group_egress_rule.'+n])
            config['output'][n] = {'value': {'region':region, 'role':role,
                'instance_id':ref('aws_instance',n), 'public_ip':ref('aws_instance',n,'public_ip'),
                'zone':row[role+'_zone'], 'zone_id':row[role+'_zone_id']}}
    for destination in REGIONS:
        a = destination.replace('-', '_')
        for origin in REGIONS:
            b = origin.replace('-', '_')
            add('aws_vpc_security_group_ingress_rule', a+'_from_'+b, a,
                security_group_id=ref('aws_security_group', a+'_reference'),
                cidr_ipv4=ref('aws_instance', b+'_probe','public_ip')+'/32',
                ip_protocol='tcp', from_port=443, to_port=443, description='Pilot probe to reference')
    return config


def bootstrap(role):
    common = '''#!/bin/bash
set -euo pipefail
# Backup expiry: from system boot, not from the end of provisioning.
cat >/etc/systemd/system/pocket-pilot-expiry.service <<'EOF'
[Unit]
Description=Terminate temporary research instance
[Service]
Type=oneshot
ExecStart=/usr/bin/systemctl poweroff
EOF
cat >/etc/systemd/system/pocket-pilot-expiry.timer <<'EOF'
[Unit]
Description=Temporary research instance 120-minute expiry
[Timer]
OnBootSec=120min
AccuracySec=1s
Unit=pocket-pilot-expiry.service
[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl enable --now pocket-pilot-expiry.timer
'''
    if role == 'reference':
        common += '''cat >/usr/local/bin/pocket-reference.py <<'EOF'
import socket
with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(('0.0.0.0', 443))
    s.listen(128)
    while True:
        conn, _ = s.accept()
        conn.close()
EOF
cat >/etc/systemd/system/pocket-reference.service <<'EOF'
[Unit]
Description=TCP connection reference endpoint (no TLS or RPC)
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
ExecStart=/usr/bin/python3 /usr/local/bin/pocket-reference.py
Restart=on-failure
DynamicUser=yes
AmbientCapabilities=CAP_NET_BIND_SERVICE
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
NoNewPrivileges=yes
[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now pocket-reference.service
'''
    return common


def summary(plan, campaign):
    changes = [c for c in plan.get('resource_changes', []) if c['change']['actions'] != ['no-op']]
    counts = collections.Counter(c['type'] for c in changes)
    allowed = {'aws_vpc':3,'aws_internet_gateway':3,'aws_route_table':3,'aws_route':3,
               'aws_key_pair':3,'aws_subnet':6,'aws_route_table_association':6,'aws_security_group':6,
               'aws_vpc_security_group_ingress_rule':15,'aws_vpc_security_group_egress_rule':6,'aws_instance':6}
    if dict(counts) != allowed or any(c['change']['actions'] != ['create'] for c in changes):
        raise ValueError('Unexpected plan resource types, counts or actions. Do not apply.')
    instances=[]
    for c in changes:
        if c['type'] != 'aws_instance': continue
        a=c['change']['after']
        if (a['instance_type']!='t3.micro' or a['instance_initiated_shutdown_behavior']!='terminate'
                or not a['associate_public_ip_address'] or a['root_block_device'][0]['delete_on_termination'] is not True
                or a['root_block_device'][0]['encrypted'] is not True or a['root_block_device'][0]['volume_size']!=8
                or a['credit_specification'][0]['cpu_credits']!='standard'
                or a['metadata_options'][0]['http_tokens']!='required'):
            raise ValueError('Unexpected instance configuration')
        instances.append({'address':c['address'],'ami':a['ami'],'instance_type':a['instance_type'],
                          'shutdown_behavior':a['instance_initiated_shutdown_behavior'],
                          'root_volume_gib':a['root_block_device'][0]['volume_size'],
                          'role':a['tags']['Role']})
    return {'campaign':campaign,'account':ACCOUNT,'provider_version':PROVIDER,'regions':REGIONS,
            'planned_creates':len(changes),'planned_updates':0,'planned_deletes':0,
            'resource_counts':dict(counts),'instances':instances,'mode':'plan-only',
            'reference_ingress':'TCP 443 from three probe public IPv4 /32 addresses only',
            'ssh_ingress':'TCP 22 from controller public IPv4 /32 only',
            'expiry':'120 minutes from boot, best effort; controller cleanup still required'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--controller-ip',help='Optional public IPv4 of your Ubuntu SSH client')
    args=parser.parse_args()
    os.umask(0o077)
    pilot=Path(__file__).resolve().parent
    root=pilot.parents[1]
    original_path=pilot.parent/'03_aws_preflight/mainnet_aws_preflight.json'
    report_full=json.loads(original_path.read_text())
    report=select_pilot_report(report_full)
    age=dt.datetime.now(dt.timezone.utc)-dt.datetime.fromisoformat(report['timestamp_utc'])
    if not 0 <= age.total_seconds() <= 86400:
        raise SystemExit('Preflight report is stale or future dated. Rerun mainnet_aws_preflight.py.')
    binary=root/'.tools/pocket-ap-mainnet'
    if hashlib.sha256(binary.read_bytes()).hexdigest()!=CLIENT_SHA:
        raise SystemExit('Guarded client checksum mismatch.')
    if aws_json('sts','get-caller-identity')['Account']!=ACCOUNT:
        raise SystemExit('Wrong AWS account.')
    # Check temporary CLI credentials without writing or printing them.
    env={k:v for k,v in os.environ.items() if not k.startswith(('AWS_','TF_'))}
    c=run(['aws','configure','export-credentials','--profile','default','--format','process'],
          env=env,capture_output=True,timeout=60)
    credential=json.loads(c.stdout)
    if not all(credential.get(k) for k in ['AccessKeyId','SecretAccessKey','SessionToken']):
        raise SystemExit('Temporary AWS login credentials required.')
    env.update(AWS_ACCESS_KEY_ID=credential['AccessKeyId'],AWS_SECRET_ACCESS_KEY=credential['SecretAccessKey'],
               AWS_SESSION_TOKEN=credential['SessionToken'],AWS_EC2_METADATA_DISABLED='true',TF_IN_AUTOMATION='1',AWS_PAGER='')
    identity=json.loads(run(['aws','sts','get-caller-identity','--region','eu-north-1','--output','json'],
                            env=env,capture_output=True,timeout=60).stdout)
    if identity['Account']!=ACCOUNT: raise SystemExit('Exported credential account mismatch.')
    if args.controller_ip: ip=args.controller_ip
    else:
        with urllib.request.urlopen('https://checkip.amazonaws.com',timeout=15) as f:
            ip=f.read(100).decode().strip()
    ip=ipaddress.IPv4Address(ip)
    if not ip.is_global: raise SystemExit('Controller must use a public IPv4 address.')
    campaign='mainnetpilot-'+dt.datetime.now(dt.timezone.utc).strftime('%Y%m%d-%H%M%S')+'-'+secrets.token_hex(3)
    work=pilot/'infrastructure'/campaign
    work.mkdir(parents=True,mode=0o700)
    print('Private plan directory:',work,flush=True)
    run(['ssh-keygen','-q','-t','ed25519','-N','','-f',str(work/'controller_ssh')],timeout=30)
    tfconfig=make_config(report,campaign,(work/'controller_ssh.pub').read_text().strip(),str(ip)+'/32')
    write_json(work/'main.tf.json',tfconfig)
    write_json(work/'preflight_snapshot.json',report)
    tf=str(root/'.tools/terraform')
    def terraform(*argv,**kw):
        if argv[0] not in ('init','validate','plan','show'):
            raise RuntimeError('Plan-only command rejected')
        return run([tf,*argv],cwd=work,env=env,timeout=600,**kw)
    terraform('init','-input=false','-no-color')
    terraform('validate','-no-color')
    terraform('plan','-input=false','-no-color','-out=pilot.tfplan')
    plan=json.loads(terraform('show','-json','pilot.tfplan',capture_output=True).stdout)
    review=summary(plan,campaign)
    review.update(network='main', client_sha256=CLIENT_SHA,
                  original_preflight_sha256=hashlib.sha256(original_path.read_bytes()).hexdigest(),
                  plan_sha256=hashlib.sha256((work/'pilot.tfplan').read_bytes()).hexdigest(),
                  config_sha256=hashlib.sha256((work/'main.tf.json').read_bytes()).hexdigest(),
                  region_quotas={r['region']:r['quota'].get('value','unknown') for r in report['regions']},
                  availability_zones={r['region']:{'probe':r['probe_zone'],'reference':r['reference_zone']} for r in report['regions']})
    write_json(work/'plan_review.json',review)
    write_json(pilot/'mainnet_pilot_plan_review.json',review)
    print(json.dumps(review,indent=2))
    print('PLAN ONLY: No AWS resources created. Do not apply yet.')

if __name__=='__main__':
    main()
