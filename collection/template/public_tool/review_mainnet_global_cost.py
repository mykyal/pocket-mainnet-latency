#!/usr/bin/env python3
"""Read-only cost review. No apply, no private key, no relay, no spending approval."""
import argparse, concurrent.futures, datetime as dt, hashlib, json, os, subprocess, re, time
from decimal import Decimal, ROUND_CEILING
from pathlib import Path

ACCOUNT='__AWS_ACCOUNT_ID__'
D=Decimal
TOTAL=8940
def require(condition, message):
    if not condition: raise ValueError(message)

def env():
    e={k:v for k,v in os.environ.items() if not k.startswith(('AWS_','POCKET_','TF_'))}
    e.update(AWS_PAGER='',AWS_EC2_METADATA_DISABLED='true'); return e

def aws(*args):
    q=subprocess.run(['aws',*args,'--profile','default','--region','us-east-1','--output','json','--no-cli-pager'],env=env(),capture_output=True,text=True,timeout=90)
    if q.returncode:
        code=next((s for s in ('AccessDenied','ExpiredToken','Unauthorized','Throttling','InvalidClientTokenId') if s in q.stderr),'AWSQueryFailed')
        raise RuntimeError(code)
    return json.loads(q.stdout)

class PriceMatchError(ValueError):
    def __init__(self, message, diagnostic):
        super().__init__(message)
        self.diagnostic=diagnostic

def extract(products, attrs, unit, kind):
    family='Compute Instance' if kind=='compute' else 'Storage'
    usage='BoxUsage:t3.micro' if kind=='compute' else 'EBS:VolumeUsage.gp3'
    matches={}; observed=[]
    for raw in products:
        p=json.loads(raw) if isinstance(raw,str) else raw
        prod=p['product']; a=prod['attributes']
        if any(a.get(k)!=v for k,v in attrs.items()): continue
        label={k:a.get(k) for k in ('regionCode','locationType','location','operation','usagetype','capacitystatus')}
        label.update(sku=prod['sku'],family=prod.get('productFamily'))
        # Exact usage suffix; exclude host, dedicated, reservation and auxiliary charges.
        eligible=(prod.get('productFamily')==family and
                  re.fullmatch(r'(?:[A-Z0-9]+-)?'+re.escape(usage),a.get('usagetype','')) is not None and
                  (kind!='compute' or a.get('operation')=='RunInstances'))
        label['eligible']=eligible; label['positive_dimensions']=[]
        for t in p.get('terms',{}).get('OnDemand',{}).values():
            for dim in t['priceDimensions'].values():
                if dim.get('unit')!=unit or dim.get('beginRange')!='0' or dim.get('endRange')!='Inf': continue
                v=D(dim['pricePerUnit']['USD'])
                if not v.is_finite() or v<=0: continue
                date=t['effectiveDate']; label['positive_dimensions'].append({'usd':str(v),'effective_date':date})
                if eligible:
                    matches[(v,prod['sku'],date)]={'usd':str(v),'sku':prod['sku'],'effective_date':date,'unit':unit,'usage_type':a['usagetype'],'location_type':a['locationType'],'operation':a.get('operation'),'product_family':family}
        observed.append(label)
    if len(matches)!=1:
        raise PriceMatchError(f'{kind}: expected one matching price; found {len(matches)}',{'kind':kind,'returned_products':len(products),'matching_dimensions':len(matches),'candidates':observed[:40],'candidates_truncated':len(observed)>40})
    return next(iter(matches.values()))

def quote(region, kind, query=aws):
    attrs={'regionCode':region,'locationType':'AWS Region'}
    if kind=='compute':
        attrs.update(instanceType='t3.micro',operatingSystem='Linux',tenancy='Shared',preInstalledSw='NA',capacitystatus='Used',licenseModel='No License required',operation='RunInstances'); unit='Hrs'
    else:
        attrs.update(volumeApiName='gp3'); unit='GB-Mo'
    filt=[{'Type':'TERM_MATCH','Field':k,'Value':v} for k,v in attrs.items()]
    result=query('pricing','get-products','--service-code','AmazonEC2','--filters',json.dumps(filt))
    require(not result.get('NextToken'),'Incomplete pricing response')
    return extract(result['PriceList'],attrs,unit,kind)

def relay_price(service,params):
    require(service['id']=='eth' and int(params['num_blocks_per_session'])==20,'Unexpected service or session geometry')
    cu=int(service['compute_units_per_relay']); m=int(params['compute_units_to_tokens_multiplier']); g=int(params['compute_unit_cost_granularity'])
    require(min(cu,m,g)>0,'Invalid relay rate')
    unit=D(cu)*m/g/1000000
    return {'compute_units':cu,'multiplier':m,'granularity':g,'total_logical_attempts':TOTAL,'nominal_pokt_per_relay':str(unit),'nominal_total_pokt':str(unit*TOTAL)}
