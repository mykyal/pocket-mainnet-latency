#!/usr/bin/env python3
"""Offline MainNet global regional infrastructure specification. No AWS or Terraform execution.
"""
import argparse
import collections
import concurrent.futures as cf
import datetime as dt
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import urllib.request

ACCOUNT = '__AWS_ACCOUNT_ID__'
PROJECT = 'PocketSiteInferenceMainnetGlobal'
PROVIDER = '6.36.0'
REGIONS = 'af-south-1 ap-east-1 ap-east-2 ap-northeast-1 ap-northeast-2 ap-northeast-3 ap-south-1 ap-south-2 ap-southeast-1 ap-southeast-2 ap-southeast-3 ap-southeast-4 ap-southeast-5 ap-southeast-7 ca-central-1 ca-west-1 eu-central-1 eu-central-2 eu-north-1 eu-south-1 eu-south-2 eu-west-1 eu-west-2 eu-west-3 il-central-1 mx-central-1 sa-east-1 us-east-1 us-east-2 us-west-1 us-west-2'.split()
COUNTS = {'aws_vpc':1,'aws_internet_gateway':1,'aws_route_table':1,'aws_route':1,
          'aws_key_pair':1,'aws_subnet':2,'aws_route_table_association':2,'aws_security_group':2,
          'aws_vpc_security_group_ingress_rule':2,'aws_vpc_security_group_egress_rule':2,'aws_instance':2}


def write_json(path, data):
    from campaign_diagnostics import write_json as durable_write
    durable_write(path,data)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate_report(report, regions=None):
    regions = REGIONS if regions is None else list(regions)
    require(regions in (REGIONS, ["ap-southeast-3"]), "Unsupported campaign geometry")
    if (report['account_id'] != ACCOUNT or report['revision'] != 'mainnet-v1-reused-amazon-owner-filter'
            or report['mode'] != 'read-only' or report['all_regions_ready'] is not True
            or report['instance_type'] != 't3.micro' or report['planned_instance_count'] != 2*len(regions)
            or report['ready_regions'] != len(regions) or sorted(report['planned_regions']) != regions):
        raise ValueError('Unexpected preflight specification')
    rows = {r['region']:r for r in report['regions']}
    if len(report['regions']) != len(regions) or sorted(rows) != regions:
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
    return rows


def make_config(row, campaign, public_key, controller_cidr):
    network = ipaddress.IPv4Network(controller_cidr)
    if network.prefixlen != 32 or not network.network_address.is_global:
        raise ValueError('SSH CIDR must be one public IPv4 address')
    config = {'terraform': {'required_version': '>= 1.17.1, < 2.0.0',
              'required_providers': {'aws': {'source': 'hashicorp/aws', 'version': PROVIDER}}},
              'provider': {'aws': []}, 'resource': {}, 'output': {}}
    R = config['resource']
    def ref(typ, name, attr='id'):
        return '${' + typ + '.' + name + '.' + attr + '}'
    def add(typ, label, alias, **fields):
        R.setdefault(typ, {})[label] = {'provider': 'aws.' + alias, **fields}
    for index, region in [(REGIONS.index(row['region'])+1, row['region'])]:
        if (not row['ready'] or row['errors'] or row['existing_instances']
                or row['probe_zone'] == row['reference_zone']
                or row['ami']['architecture'] != 'x86_64'
                or row['ami']['owner_verification'] != 'AWS describe-images --owners amazon'):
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
                'zone':row[role+'_zone'], 'zone_id':row[role+'_zone_id'],
                'security_group_id':ref('aws_security_group',n)}}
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
Description=Temporary research instance 240-minute expiry
[Timer]
OnBootSec=240min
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



def review_plan(plan, row, expected_config):
    region = row['region']
    if plan.get('errored') or plan.get('applyable') is False or plan.get('complete') is False:
        raise ValueError('Plan is not complete and applyable')
    changes = plan.get('resource_changes', [])
    counts = collections.Counter(c['type'] for c in changes)
    expected_addresses = {t+'.'+n for t, entries in expected_config['resource'].items() for n in entries}
    if (dict(counts) != COUNTS or len(changes) != 17
            or {c['address'] for c in changes} != expected_addresses
            or any(c.get('mode') != 'managed' or c['change']['actions'] != ['create'] for c in changes)):
        raise ValueError('Unexpected plan actions, types or addresses')
    instances = []
    for c in changes:
        a = c['change']['after']
        if c['type'] == 'aws_vpc_security_group_ingress_rule':
            spec = expected_config['resource'][c['type']][c['name']]
            if (a['ip_protocol'] != 'tcp' or a['from_port'] != 22 or a['to_port'] != 22
                    or a['cidr_ipv4'] != spec['cidr_ipv4']):
                raise ValueError('Unexpected inbound rule')
        if c['type'] != 'aws_instance': continue
        role = a['tags']['Role']
        if (role not in ('probe','reference') or a['ami'] != row['ami']['id']
                or a['instance_type'] != 't3.micro' or a['instance_initiated_shutdown_behavior'] != 'terminate'
                or a['associate_public_ip_address'] is not True
                or a['disable_api_termination'] is not False
                or a['root_block_device'][0]['delete_on_termination'] is not True
                or a['root_block_device'][0]['encrypted'] is not True or a['root_block_device'][0]['volume_size'] != 8
                or a['credit_specification'][0]['cpu_credits'] != 'standard'
                or a['metadata_options'][0]['http_tokens'] != 'required'):
            raise ValueError('Unexpected instance configuration')
        instances.append({'address':c['address'],'role':role,'ami':a['ami'],
                          'zone':row[role+'_zone'],'zone_id':row[role+'_zone_id'],
                          'instance_type':a['instance_type'],'root_volume_gib':8,'shutdown_behavior':'terminate'})
    if {a['role'] for a in instances} != {'probe','reference'} or len(instances)!=2:
        raise ValueError('Unexpected instance roles')
    return {'region':region,'status':'passed','planned_creates':17,'planned_updates':0,'planned_deletes':0,
            'resource_counts':dict(counts),'instances':instances}


# Phase B is generated only after every probe IP has been independently verified
# against EC2 in the eventual live adapter. These functions do not make AWS calls.
INVENTORY_KEYS = ('instances','Volumes','Vpcs','Subnets','SecurityGroups',
                  'InternetGateways','RouteTables','KeyPairs','NetworkInterfaces','SecurityGroupRules')

def require(condition, message):
    if not condition:
        raise ValueError(message)

def addresses(cfg):
    return {t+'.'+n for t, entries in cfg['resource'].items() for n in entries}

def extension(region, ips):
    geometry = REGIONS if set(ips) == set(REGIONS) else ["ap-southeast-3"]
    require(region in geometry and set(ips)==set(geometry), 'Incomplete probe inventory')
    require(len(set(ips.values()))==len(geometry) and all(ipaddress.IPv4Address(x).is_global for x in ips.values()), 'Invalid probe addresses')
    a=region.replace('-','_')
    return {'resource':{'aws_vpc_security_group_ingress_rule':{
        a+'_from_'+origin.replace('-','_'):{'provider':'aws.'+a,
          'security_group_id':'${aws_security_group.'+a+'_reference.id}',
          'cidr_ipv4':ips[origin]+'/32','ip_protocol':'tcp','from_port':443,'to_port':443,
          'description':'MainNet reference from '+origin,
          'tags':{'Role':'reference','OriginRegion':origin}}
        for origin in geometry}}}

def review_base(plan,row,cfg):
    result=review_plan(plan,row,cfg)
    expected={t+'.'+n:v for t,entries in cfg['resource'].items() for n,v in entries.items()}
    for c in plan['resource_changes']:
        a=c['change']['after']; e=expected[c['address']]
        if c['type']=='aws_instance':
            for k in ('ami','instance_type','instance_initiated_shutdown_behavior','associate_public_ip_address','disable_api_termination'):
                require(a.get(k)==e[k],'Instance plan differs: '+k)
            require(a.get('user_data') in (e['user_data'], hashlib.sha1(e['user_data'].encode()).hexdigest()),'Wrong bootstrap')
            require(a.get('tags',{}).get('Role')==e['tags']['Role'],'Wrong role')
            require(a.get('root_block_device',[{}])[0].get('volume_type')=='gp3','Wrong volume type')
        if c['type']=='aws_key_pair':
            require(a.get('public_key','').strip()==e['public_key'].strip(),'Wrong controller public key in plan')
        if c['type']=='aws_subnet':
            require(a.get('availability_zone')==e['availability_zone'],'Wrong availability zone')
    return result

def review_reference(plan,region,ips,group,base):
    require(bool(re.fullmatch(r'sg-[0-9a-f]+',group)), 'Invalid security group ID')
    require(not plan.get('errored') and plan.get('complete') is not False and plan.get('applyable') is not False,'Invalid reference plan')
    ext=extension(region,ips)
    expected=ext['resource']['aws_vpc_security_group_ingress_rule']
    changes=plan.get('resource_changes',[])
    require(len({c['address'] for c in changes})==len(changes),'Duplicate plan addresses')
    new=[c for c in changes if c['change']['actions']!=['no-op']]
    require(len(new)==len(ips) and {c['address'] for c in new}==addresses(ext),'Wrong reference plan addresses')
    require(all(c['address'] in addresses(base)|addresses(ext) and c.get('mode')=='managed' for c in changes),'Unexpected reference-plan resource')
    for c in new:
        a=c['change']['after']; e=expected[c['name']]
        require(c['change']['actions']==['create'] and c['type']=='aws_vpc_security_group_ingress_rule' and a['cidr_ipv4']==e['cidr_ipv4'] and a['from_port']==a['to_port']==443 and a['ip_protocol']=='tcp' and a['security_group_id']==group,'Unsafe reference ingress')
    return True

def allowed_state(base,ext,state):
    allowed=addresses(base)|(addresses(ext) if ext is not None else set())
    require(len(state)==len(set(state)) and set(state)<=allowed,'Unexpected state addresses')
    return allowed

def review_destroy(plan,allowed,state):
    require(not plan.get('errored') and plan.get('complete') is not False and plan.get('applyable') is not False,'Invalid destroy plan')
    changes=plan.get('resource_changes',[])
    require(len({c['address'] for c in changes})==len(changes),'Duplicate destroy addresses')
    require(all(c.get('mode')=='managed' and c['address'] in allowed and c['change']['actions'] in (['delete'],['no-op']) for c in changes),'Unsafe destroy actions')
    require({c['address'] for c in changes if c['change']['actions']==['delete']}==set(state),'Destroy plan does not match state')
    return True

def cleanup_verified(states,errors,inventories,regions=None):
    regions = REGIONS if regions is None else regions
    if list(regions) not in (REGIONS, ['ap-southeast-3']): return False
    # Missing regions, missing inventory categories, failed scans, or nonempty
    # states must never count as verified cleanup.
    return (set(states)==set(regions) and not errors and all(v==[] for v in states.values())
      and len(inventories)==2 and all(set(scan)=={'regions','errors'} and scan['errors']=={} and set(scan['regions'])==set(regions)
        and all(set(row)==set(INVENTORY_KEYS) and all(ids==[] for ids in row.values())
                for row in scan['regions'].values()) for scan in inventories))
