#!/usr/bin/env python3
"""Read-only cost review. No apply, no private key, no relay, no spending approval."""
import argparse, concurrent.futures, datetime as dt, hashlib, json, os, subprocess, re, time
from decimal import Decimal, ROUND_CEILING
from pathlib import Path

ACCOUNT='__AWS_ACCOUNT_ID__'
D=Decimal
HOURS=D('5') # 4h instance expiry plus 1h planning/cleanup allowance
IPV4=D('0.005') # https://aws.amazon.com/vpc/pricing/
CONTINGENCY=D('5') # illustrative allowance for transfer/other incidental charges
TOTAL=8937

def require(condition, message):
    if not condition: raise ValueError(message)

def digest(path): return hashlib.sha256(path.read_bytes()).hexdigest()

def validate(base, fresh):
    r=json.loads(base.read_text()); f=json.loads(fresh.read_text())
    require(r['fresh_preflight_sha256']==digest(fresh),'Fresh preflight checksum mismatch')
    require(r['mode']=='real-base-plan-only' and r['execution_ready'] is False and r['all_plans_passed'] is True,'Base plans not validated')
    require((r['regions_planned'],r['planned_instances'],r['base_creates'],r['future_reference_rules'])==(31,62,527,961),'Wrong plan size')
    require(all(r[k]==0 for k in ('passed_plan_updates','passed_plan_deletes','aws_resources_created','real_relays_sent')),'Unexpected plan actions')
    require(f['account_id']==ACCOUNT and f['all_regions_ready'] is True and f['ready_regions']==31 and f['planned_instance_count']==62,'Wrong preflight')
    regions={x['region']:x for x in f['regions']}
    require(len(regions)==31 and set(regions)==set(f['planned_regions'])=={x['region'] for x in r['region_plans']} and len(r['region_plans'])==31,'Region mismatch')
    for x in r['region_plans']:
        y=regions[x['region']]
        require(x['status']=='passed' and x['planned_creates']==17 and x['planned_updates']==x['planned_deletes']==0,'Unsafe plan')
        require(y['ready'] is True and not y['existing_instances'],'Preflight inventory not empty')
        require(len(x['instances'])==2 and {i['role'] for i in x['instances']}=={'probe','reference'},'Wrong instance roles')
        for i in x['instances']:
            require(i['instance_type']=='t3.micro' and i['root_volume_gib']==8 and i['shutdown_behavior']=='terminate' and i['ami']==y['ami']['id'] and i['zone_id']==y[i['role']+'_zone_id'],'Unexpected instance specification')
    return r,sorted(regions)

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

def calculate(rows):
    require(len(rows)==31 and len({x['region'] for x in rows})==31,'Incomplete regional pricing')
    compute=sum(D(x['compute']['usd'])*2*HOURS for x in rows)
    storage=sum(D(x['storage']['usd'])*16*HOURS/D(720) for x in rows) # conservative 30-day month
    ip=62*HOURS*IPV4
    subtotal=compute+storage+ip
    return {k:str(v.quantize(D('.01'),rounding=ROUND_CEILING)) for k,v in {'compute_usd':compute,'storage_usd':storage,'public_ipv4_usd':ip,'subtotal_usd':subtotal,'contingency_usd':CONTINGENCY,'planning_envelope_usd':subtotal+CONTINGENCY}.items()}

def relay_price(service,params):
    require(service['id']=='eth' and int(params['num_blocks_per_session'])==20,'Unexpected service or session geometry')
    cu=int(service['compute_units_per_relay']); m=int(params['compute_units_to_tokens_multiplier']); g=int(params['compute_unit_cost_granularity'])
    require(min(cu,m,g)>0,'Invalid relay rate')
    unit=D(cu)*m/g/1000000
    return {'compute_units':cu,'multiplier':m,'granularity':g,'total_logical_attempts':TOTAL,'nominal_pokt_per_relay':str(unit),'nominal_total_pokt':str(unit*TOTAL)}

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    for name in ('base','fresh','output'): ap.add_argument('--'+name,required=True,type=Path)
    a=ap.parse_args(); os.umask(0o077)
    r,regions=validate(a.base,a.fresh)
    require(aws('sts','get-caller-identity')['Account']==ACCOUNT,'Wrong AWS account')
    report={'mode':'read-only-cost-review','execution_ready':False,'approval_granted':False,'campaign':r['campaign'],'base_review_sha256':digest(a.base),'fresh_preflight_sha256':digest(a.fresh),'plan_sha256':r['plan_sha256'],'quoted_at_utc':dt.datetime.now(dt.timezone.utc).isoformat(),'assumed_hours_per_instance_and_volume':str(HOURS),'ipv4_usd_per_hour':str(IPV4),'ipv4_source':'https://aws.amazon.com/vpc/pricing/','regions':[],'errors':[],'aws_resources_created':0,'real_relays_sent':0,'limitations':['Estimate only, not a hard AWS cap; storage can persist after expiry, taxes and actual transfer may differ.','Five hours per instance and volume, 30-day storage month, $5 incidental allowance chosen for planning; not an approved budget.','No discounts, credits or free tiers assumed in gross cost.','Pricing API access may be denied by account policy; no guessed prices substituted.','Nominal relay cost is not verified on-chain settlement.']}
    report['pricing_matcher']='v2-regional-standard-usage'
    def region_quote(region):
        row={'region':region}; errors=[]
        for kind in ('compute','storage'):
            try:
                # Read-only transient pricing failure: one bounded retry, not a paid relay.
                try: row[kind]=quote(region,kind)
                except (subprocess.TimeoutExpired,RuntimeError) as e:
                    if not isinstance(e,subprocess.TimeoutExpired) and str(e) not in ('Throttling','AWSQueryFailed'):raise
                    time.sleep(1);row[kind]=quote(region,kind)
            except Exception as e:
                item={'region':region,'kind':kind,'error':str(e) if isinstance(e,(RuntimeError,ValueError)) else type(e).__name__}
                if isinstance(e,PriceMatchError): item['diagnostic']=e.diagnostic
                errors.append(item)
        return row,errors
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for row,errors in pool.map(region_quote,regions):
            print(row['region'], 'PASS' if not errors else 'FAILED '+ '; '.join(x['kind']+': '+x['error'] for x in errors),flush=True)
            if errors: report['errors'].extend(errors)
            report['regions'].append(row)
    if not report['errors']: report['aws_estimate']=calculate(report['regions'])
    try:
        import discover
        s=discover.query(['pocketd','query','service','show-service','eth','--network=main','--output','json'])['service']
        p=discover.query(['pocketd','query','shared','params','--network=main','--output','json'])['params']
        report['relay_estimate']=relay_price(s,p)
    except Exception as e: report['errors'].append({'stage':'public_chain_price','error':type(e).__name__})
    report['complete']=not report['errors']
    a.output.parent.mkdir(parents=True,exist_ok=True)
    with a.output.open('x') as h: json.dump(report,h,indent=2); h.write('\n')
    print(json.dumps({k:report[k] for k in ('complete','aws_estimate','relay_estimate') if k in report},indent=2))
    print('PASS: read-only cost review; no deployment or relays' if report['complete'] else 'STOP: incomplete cost review; no deployment or relays')
    if not report['complete']: raise SystemExit(1)

if __name__=='__main__': main()
