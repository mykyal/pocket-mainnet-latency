"""Read-only reconstruction from reservations, decoded client receipts and probe journal streams."""
from collections import Counter,defaultdict
from pathlib import Path
import re
import datetime as dt

from protocol import (decode,encode,hash_obj,ready_ok,mc,need,NS,NAMES,CONTROL,validated,identify)
def load(p):
    return decode(Path(p).read_bytes())


def lines(p):
    with Path(p).open('rb') as f:
        for line in f:
            need(line.endswith(b'\n') and len(line)<=2**21,'partial_journal')
            yield decode(line)


def same(x,y,code):
    need(encode(x)==encode(y),code)


def receipt(x,req,target,s,app,block,arm):
    raw=x['reply']
    need(re.fullmatch('[0-9a-f]{64}',raw['body_sha256']),'missing_body_digest')
    need(hash_obj(raw['response'])==raw['body_sha256'],'body_digest')
    return validated(raw,x['elapsed_ns'],req,target,s,app,block,arm)


def anchor(root,m,reservations):
    b=load(root/'qualification.json')
    s,t,missing=identify(b['snapshot'],m['app'],m['prior'])
    need(not missing and b['prior']==m['prior'] and s==b['session'] and t==b['targets'],'anchor_session')
    events=list(lines(root/'qualification.jsonl'))
    need(len(events)==28,'qualification_incomplete')
    for n,x in zip(NAMES,events[:4]):
        need(x['kind']=='ready' and x['supplier']==n,'qualification_ready')
        ready_ok(x['ready'],t[n],s,m['app'])
    decision=load(root/'anchor.json')['decision_ns']
    heads=[]
    blocks=[]
    values=[]
    last={}
    previous=b['observed_ns']
    for i in range(12):
        n=NAMES[i%4]
        a,x=events[4+i*2:6+i*2]
        need(a['kind']=='reserved' and x['kind']=='outcome' and a['id']==x['id']==i+1,'qualification_order')
        req=a['request']
        block=blocks[0] if blocks else None
        if i==4:
            h=min(heads,key=lambda z:int(z['number'],16))
            need(previous<=decision<=a['checked_ns'],'anchor_decision_time')
            num=hex(int(h['number'],16)-round((int(h['timestamp'],16)-(decision/NS-86400))/12))
            need(0<int(num,16)<=int(h['number'],16),'historical_height')
        params=['finalized',False] if i<4 else [num,False] if i<8 else [CONTROL,num]
        method='eth_getBlockByNumber' if i<8 else 'eth_getBalance'
        same(req,dict(jsonrpc='2.0',id=1000001+i,method=method,params=params),'qualification_template')
        grant=reservations.pop(('qualification',i+1))
        need(a['identity']==grant['identity']==hash_obj([m,b,n,req]),'qualification_authority')
        when=x['dispatch_ns']
        need(previous<=a['checked_ns']<=grant['reserved_ns']<=when<=a['checked_ns']+5*NS and
             s['session_start']<=a['height']<=s['session_end']-(17 if i<4 else 5) and
             when>=last.get(n,0)+12*NS and when<=x['end_ns']<=min(when+10*NS,m['hard_ns']),'qualification_time')
        last[n]=when
        previous=x['end_ns']
        if i<8:
            block=mc.block_metadata(x['reply']['response']['result'])
            req=dict(req,params=[block['number'],False])
            (heads if i<4 else blocks).append(block)
        result=receipt(x,req,t[n],s,m['app'],block,'reuse')
        same(x['record'],result,'qualification_report')
        if i>=8:
            values.append(result['rpc_result'])
    need(all(x==blocks[0] and x['number']==num for x in blocks) and
         23*3600<=previous/NS-int(blocks[0]['timestamp'],16)<=25*3600+60 and
         len(set(values))==1 and int(values[0],16)>0,'anchor_invalid')
    same(load(root/'anchor.json'),dict(block=blocks[0],balance=values[0],decision_ns=decision,exits=dict.fromkeys(NAMES,0)),
         'anchor_mismatch')
    return s,t,blocks[0],values[0]


def events(path):
    chain='0'*64
    for seq,entry in enumerate(lines(path),1):
        event=entry['event']
        chain=hash_obj([chain,event])
        same(entry,dict(seq=seq,digest=chain,event=event),'chain_conflict')
        yield event


def reconcile(root,d):
    """Salvage every valid prefix. Missing/partial evidence never grants a retry."""
    root=Path(root)
    grants=set()
    observed=set()
    local=set()
    unused=set()
    rejected=set()
    rtts=set()
    damaged=[]
    for p in sorted(root.glob('*.jsonl')):
        try:
            for y in lines(p):
                if p.name=='global.jsonl':
                    grants.add((y['group'],y['id']))
                    continue
                if p.name=='selection.jsonl':
                    need(y['decision'] in ('selected','rolled','absent','late'),'selection_entry')
                    continue
                e=y.get('event',y)
                k=e['kind']
                if k=='rtt':
                    v=e['record']
                    if v['accepted'] is True:
                        rtts.add(tuple(v[i] for i in ('window','region','destination','sample')))
                if k=='unused':
                    unused.add(('rpc',e['id']))
                if k=='invalid':
                    rejected.add(('rpc',e['id']))
                if k in ('reserved','outcome'):
                    ident=('qualification' if p.name=='qualification.jsonl' else 'rpc',e['id'])
                    (local if k=='reserved' else observed).add(ident)
        except Exception:
            damaged.append(p.name)
    budget=d['budget']
    ids=[('qualification',i+1) for i in range(budget['qualification_allowance'])]
    ids.extend(('rpc',r['id']) for r in d['rows'])
    attempts=[dict(group=k[0],id=k[1],state='reported_unverified' if k in observed else
                   'rejected_unverified' if k in rejected else
                   'unused_unverified' if k in unused else
                   'uncertain' if k in grants|local else 'no_reservation_record') for k in ids]
    missing=[i for i,v in enumerate(d['rtt'],1) if tuple(v[k] for k in
             ('window','region','destination','sample')) not in rtts]
    return dict(complete=False,scientifically_eligible=False,can_retry=False,damaged=damaged,
                grants=len(grants),local_reservations=len(local),unmatched=len(grants^local),
                totals=dict(Counter(r['state'] for r in attempts)),attempts=attempts,missing_rtt=missing)
