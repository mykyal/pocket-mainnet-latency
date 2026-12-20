"""Shared immutable study contracts. This module has no AWS or signing calls."""
import hashlib
from functools import lru_cache
import ipaddress
import json
import os
from pathlib import Path
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'collection/template/public_tool'))
from worker import need, NS, classify
import discover
import measurement_contract as mc
from launch import CONTROL, BLOCK, eligible_targets
BUILD = json.loads((ROOT/'collection/build.json').read_bytes())
CLIENT = BUILD['sha256']
need(re.fullmatch('[0-9a-f]{64}', CLIENT) is not None, 'invalid_client_digest')
TERRAFORM = '1eaecd79a92a0114d70017b5d5e274c12e5b4561d971ff0b5e24073cddd287dc'

CONFIG=json.loads((ROOT/'collection/design.json').read_text())
NAMES=tuple(CONFIG['suppliers'])
HOSTS=tuple(CONFIG['hosts'])
ORIGINS=['ap-east-1','ap-east-2','eu-central-1','eu-west-2','eu-south-2']
REGIONS=dict(global_regions=CONFIG['regions'],pilot=ORIGINS,uniform=ORIGINS,rehearsal=['ap-southeast-3'])
REGIONS['global']=REGIONS.pop('global_regions')
CAMPAIGN = r'pv2-[0-9]{8}-[0-9]{6}-[a-f0-9]{12}'
MAX_LINE = 2**21


def encode(obj):
    return json.dumps(obj,sort_keys=True,separators=(',',':'),allow_nan=False).encode()


def hash_obj(obj):
    return hashlib.sha256(encode(obj)).hexdigest()


def digest(path):
    with Path(path).open('rb') as fp:
        return hashlib.file_digest(fp,'sha256').hexdigest() if hasattr(hashlib,'file_digest') else hashlib.sha256(fp.read()).hexdigest()


def decode(data):
    def strict(pairs):
        d=dict(pairs)
        need(len(d)==len(pairs),'duplicate_key')
        return d
    def fail(_):
        raise ValueError('nonfinite')
    return json.loads(data,object_pairs_hook=strict,parse_constant=fail)


def save(path,obj):
    path=Path(path)
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'wb') as f:
        f.write(encode(obj)+b'\n')
        f.flush()
        os.fsync(f.fileno())
    sync(path.parent)


def sync(folder):
    fd=os.open(folder,os.O_RDONLY|os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Log:
    """Each acknowledged line also exists durably on this side of the connection."""
    def __init__(self,path):
        self.fp=open(path,'xb')
        sync(Path(path).parent)

    def append(self,obj):
        line=encode(obj)
        need(len(line)<MAX_LINE,'oversize_event')
        self.fp.write(line+b'\n')
        self.fp.flush()
        os.fsync(self.fp.fileno())

    def close(self):
        self.fp.close()


def ready_ok(record,t,s,app):
    need(record==dict(kind='ready',operator=t['operator'],url=t['url'],application=app,
                      session=s['session_id'],end=s['session_end']),'wrong_ready')


def validated(reply,elapsed,req,target,s,app,b,condition):
    """Reparse the signed client's bounded, decoded evidence. Never accept stdout alone."""
    need(reply.get('kind')=='reply' and type(reply.get('id')) is int and reply['id']==req['id']
         and type(elapsed) is int and 0<elapsed<=10*NS,'reply_binding')
    result=mc.validate(encode(reply['response']),reply['diagnostics'].encode(),0,req,target,s,app,b,elapsed)
    need(result['accepted'],'rpc_contract')
    label=classify(condition,reply)
    for key in ('acquired_ns','wrote_ns','first_byte_ns','dns_starts','tls_handshakes'):
        need(type(reply.get(key)) is int and reply[key]>=0,'trace')
        result[key]=reply[key]
    need(0<=result['acquired_ns']<=result['first_byte_ns']<=result['response_body_ns'] and
         result['wrote_ns']<=result['response_body_ns'],'trace_time')
    result.update(id=req['id'],actual=label,condition=condition,reused=reply['reused'],connections=1,writes=1)
    return result


def safe_reply(r):
    """Allowlist protocol fields and the exact diagnostics read by the validator."""
    keys='kind id reused connections writes dns_starts tls_handshakes acquired_ns wrote_ns first_byte_ns'.split()
    out={k:r[k] for k in keys}
    body=r['response']
    need(type(body) is dict and set(body)=={'id','jsonrpc','result'} and len(encode(body))<1024*1024,'body')
    out['body_sha256']=hash_obj(body)
    result=body['result']
    if isinstance(result,dict):
        mc.block_metadata(result)
    else:
        need(isinstance(result,str) and mc.QUANTITY.fullmatch(result),'quantity')
    out['response']=body
    text=r['diagnostics']
    lines=[x.strip() for x in text.splitlines() if x.startswith(('app:','session:','service:','attempt ','research_timing_v1 '))]
    need(len(lines)==5 and len(text)<8192 and 'upstream returned HTTP ' not in text,'diagnostics')
    out['diagnostics']='\n'.join(lines)+'\n'
    return out

ROUNDS,STEP,SAMPLES=6,5,5
RPC_SECONDS,RTT_SECONDS=540,240
PHASES=('chain','block_before','known_before',1,2,3,'repeat',4,5,6,'known_after','block_after')
LIMITS=dict(setup_s=3300,total_s=12600,expiry_min=240)
POLICY=dict(version='warm-1',rounds=ROUNDS,interval_s=STEP,tcp=SAMPLES,dispatch_s=RPC_SECONDS,
            reference_s=RTT_SECONDS,session_rule='first_six_eligible',no_retry=True)
MINIMUM=dict(primary=3,reference=3,training_sessions=3,origins=16)

@lru_cache(None)
def layout():
    regs=REGIONS['global']
    need(len(regs)==len(set(regs))==31 and len(NAMES)==len(set(HOSTS))==4,'geometry')
    rows=[]
    tcp=[]
    for w in range(1,ROUNDS+1):
        for j,region in enumerate(regs):
            for ph in PHASES:
                for i in range(4):
                    n=NAMES[(i+j+w-1)%4]
                    primary=type(ph) is int
                    sample=ph if primary else 2 if ph=='repeat' else None
                    rows.append(dict(id=1+len(rows),window=w,region=region,supplier=n,
                                     phase='primary' if primary else ph,sample=sample))
            for k in range(1,SAMPLES+1):
                for dest in sorted(regs,key=lambda dest:hash_obj([w,region,k,dest])):
                    tcp.append(dict(id=len(tcp)+1,region=region,destination=dest,window=w,sample=k))
    budget=dict(windows=ROUNDS,hosts=62,distributed=len(rows),primary=sum(x['phase']=='primary' for x in rows),
                qualification_allowance=12,total_logical_relay_ceiling=12+len(rows),reference_connects=len(tcp))
    need((budget['primary'],len(rows),len(tcp))==(4464,8928,28830),'budget_check')
    return dict(study='warm',regions=regs,suppliers=list(NAMES),rows=rows,rtt=tcp,budget=budget,
                policy=POLICY,analysis=MINIMUM)


@lru_cache(None)
def layout_hash():
    return hash_obj(layout())


def request(row,nonce,block):
    phase=row['phase']
    method='eth_getBalance'
    if phase=='chain':
        method,params='eth_chainId',[]
    elif phase.startswith('block_'):
        method,params='eth_getBlockByNumber',[BLOCK,False]
    elif phase.startswith('known_'):
        params=[CONTROL,BLOCK]
    else:
        need(phase in ('primary','repeat') and row['sample'] in range(1,7),'phase')
        target='0x'+hash_obj([nonce,row['window'],row['region'],row['supplier'],row['sample']])[-40:]
        need(target!=CONTROL,'workload_collision')
        params=[target,BLOCK]
    return mc.bind_request(dict(jsonrpc='2.0',id=row['id'],method=method,params=params),block)


def identify(snap,app,prior=None):
    """Absent or unpinned suppliers receive no traffic."""
    need(discover.ADDRESS_RE.fullmatch(app) and snap['application_address']==app and
         snap['network']=='main' and snap['schema_version']==1 and
         snap['mode']=='read-only-discovery' and snap['services'].count('eth')==1 and
         snap['delegated_gateway_count']==0 and snap['stake']['denom']=='upokt'
         and int(snap['stake']['amount'])>1000000000,'application_binding')
    inv,=[x for x in snap['inventories'] if x['service_id']=='eth']
    s={k:inv[k] for k in ('session_id','session_start','session_end')}
    need(re.fullmatch('[0-9a-f]{64}',s['session_id']) and
         all(type(x) is int for x in (s['session_start'],s['session_end'],inv['observed_height'],snap['final_observed_height']))
         and s['session_start']>0 and s['session_end']==s['session_start']+19
         and s['session_start']<=inv['observed_height']<=snap['final_observed_height']<=s['session_end'],'session')
    hosts={d['hostname'] for d in inv['domains']}
    need(len(hosts)==len(inv['domains'])>0,'duplicate_or_empty_inventory')
    if prior is not None:
        need(set(prior)==set(NAMES) and all(prior[n]['hostname']==h for n,h in zip(NAMES,HOSTS)),'endpoint_set')
    pins={t['hostname']:t for t in prior.values()} if prior else None
    targets={}
    missing={}
    for n,h in zip(NAMES,HOSTS):
        if h not in hosts:
            missing[n]='absent'
            continue
        try:
            targets[n]=eligible_targets(snap,'eth',[h],pins)[0]
        except ValueError as error:
            if str(error)=='No compatible HTTPS JSON-RPC operator for '+h:
                missing[n]='no_compatible_operator'
            elif str(error)=='Previously pinned endpoint unavailable: '+h:
                missing[n]='pinned_url_unavailable'
            else:
                raise
    need(len(set(t['operator'] for t in targets.values()))==len(targets),'shared_signer')
    return s,targets,missing


def job_for(meta,w,b,start):
    return dict(meta=meta,binding=b,window=w,start_ns=start,end_ns=start+RPC_SECONDS*NS,
                rtt_end_ns=start+(RPC_SECONDS+RTT_SECONDS)*NS,references=meta['references'])


def validate_job(job,region):
    m=job['meta']
    w=job['window']
    b=job['binding']
    need(m['purpose']=='warm' and m['scope']=='global' and m['layout']==layout_hash()
         and m['client']==CLIENT and encode(m['policy'])==encode(POLICY) and
         m['source'] in ('simulation','validated_measurements') and re.fullmatch(CAMPAIGN,m['campaign'])
         and all(re.fullmatch('[0-9a-f]{64}',m[k]) for k in ('review','nonce','stage')),'job_identity')
    refs=m['references']
    start=job['start_ns']
    need(type(start) is int and type(w) is int and 1<=w<=ROUNDS and region in refs and
         set(refs)==set(REGIONS['global']) and len(set(refs.values()))==31
         and all(ipaddress.IPv4Address(x).is_global for x in refs.values()) and
         encode(job)==encode(job_for(m,w,b,start)) and job['rtt_end_ns']<=m['hard_ns'],'job_geometry')
    s,t,gaps=identify(b['snapshot'],m['app'],b['prior'])
    need(t and (s,t,gaps)==(b['session'],b['targets'],b['missing'])
         and b['observed_ns']<=b['confirmed_ns']<=start and s['session_start']<=
         b['snapshot']['final_observed_height']<=b['height']<=s['session_start']+1,'job_session')
    stamp=int(mc.block_metadata(b['block'])['timestamp'],16)
    need(start/NS-stamp>=23*3600 and job['end_ns']/NS-stamp<=31*3600 and
         mc.QUANTITY.fullmatch(b['balance']) and int(b['balance'],16)>0,'bad_anchor')
    return layout()


def grant(digest,row,deadline):
    return dict(kind='permit',id=row['id'],job=digest,origin=row['region'],until_ns=deadline)


def status_ok(st,s,at,first,deadline):
    need(set(st)=={'height','session_id','checked_ns','clock_error_ns'} and
         st['session_id']==s['session_id'] and all(type(x) is int for x in
         (st['checked_ns'],st['height'],st['clock_error_ns'],at)),'session_identity')
    need(0<=st['clock_error_ns']<=NS//20 and 0<=at-st['checked_ns']<=12*NS,'status_age')
    need(s['session_start']<=st['height']<=s['session_end']-(17 if first else 5),'session_cutoff')
    need(at+10*NS<=deadline,'local_deadline')


def actual(v,first):
    if first:
        need(not v['reused'],'unexpected_first_reuse')
        return 'initial'
    if not v['reused']:
        return 'reconnect'
    return 'ambiguous' if v['tls_handshakes'] or v['dns_starts'] else 'warm'

