#!/usr/bin/env python3
"""Pocket site inference launch entry point, v1: read-only planning (no relay or AWS execution)."""
import argparse
import datetime as dt
import getpass
import hashlib
import json
import os
import random
import re
import resource
import secrets
import sys
import warnings
from pathlib import Path
from urllib.parse import urlsplit
import discover

PILOT_REGIONS = ['eu-west-2', 'us-east-1', 'ap-south-1']
CONTROL = '0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2' # Ethereum MainNet WETH
BLOCK = '$FIXED_BLOCK'

def need(ok, message):
    if not ok: raise ValueError(message)

def load(path):
    return json.loads(Path(path).read_text())

def eligible_targets(report, service, hosts, previous=None):
    need(report['network']=='main' and report['schema_version']==1, 'Unsupported discovery schema/network')
    need(service=='eth', 'Service discovered, but no validated measurement adapter is implemented for it yet')
    need(report['delegated_gateway_count']==0, 'Delegated applications not supported by this pilot')
    need(report['stake']['denom']=='upokt' and int(report['stake']['amount'])>1000000000, 'Application stake too low for pilot reserve')
    need(1<=len(hosts)<=3 and len(set(hosts))==len(hosts), 'Select one to three distinct pilot domains')
    inv=next(x for x in report['inventories'] if x['service_id']==service)
    domains={d['hostname']:d for d in inv['domains']}
    need(len(domains)==len(inv['domains']), 'Duplicate hostnames in inventory')
    need(inv['session_start']<=inv['observed_height']<=inv['session_end'] and inv['session_start']<=report['final_observed_height']<=inv['session_end'], 'Stale or inconsistent snapshot')
    result=[]
    for host in hosts:
        need(host in domains, 'Selected hostname not eligible in this snapshot: '+host)
        d=domains[host]; ops=set(d['eligible_eth_operators']); candidates=set()
        for e in d['endpoints']:
            u=discover.endpoint(e['url'])
            if (u is not None and u.hostname==host and u.scheme=='https' and u.port in (None,443) and u.path in ('','/') and e['rpc_type']=='JSON_RPC'):
                candidates.update((op,e['url']) for op in e['operators'] if op in ops and discover.ADDRESS_RE.fullmatch(op))
        need(candidates, 'No compatible HTTPS JSON-RPC operator for '+host)
        # Preserve the exact previously selected endpoint, not merely hostname, when repinning.
        old=(previous or {}).get(host)
        if old:
            candidates={c for c in candidates if c[1]==old['url']}
            need(candidates, 'Previously pinned endpoint unavailable: '+host)
        op,url=sorted(candidates,key=lambda c:(not(old and c[0]==old['operator']),c[0],c[1]))[0]
        result.append({'hostname':host,'url':url,'operator':op,'eligible_operator_count':len({c[0] for c in candidates})})
    return result
