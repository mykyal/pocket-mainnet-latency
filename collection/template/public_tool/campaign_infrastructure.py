"""Regional planning, one-shot applies, recovery by observation, and independent teardown."""
import concurrent.futures as cf
from decimal import Decimal as D, ROUND_CEILING
import ipaddress
import json
import re
import os
from pathlib import Path
import subprocess
import tempfile
import time
import urllib.request

import global_mainnet_infrastructure as g
import global_mainnet_lifecycle as life
import prepare_mainnet_global as planning
import refresh_mainnet_global_preflight as discovery
import review_mainnet_global_cost as pricing
from campaign_diagnostics import Fault, fault, load, write_json
from regional_transport import bounded

JAKARTA='ap-southeast-3'
SCOPES={'validation':[JAKARTA],'production':g.REGIONS}


def group(regions, fn, journal, label, workers=8):
    values={}; errors={}
    def run(r):
        start=time.monotonic()
        try:
            value=fn(r)
            journal.record(label,r,'region',1,start)
            return value
        except Exception as exc:
            e=fault(label,exc)
            journal.record(label,r,'region',1,start,e,source=e.operation)
            raise e from None
    with cf.ThreadPoolExecutor(max_workers=min(len(regions),workers)) as pool:
        tasks={pool.submit(run,r):r for r in regions}
        for f in cf.as_completed(tasks):
            r=tasks[f]
            try:values[r]=f.result()
            except Fault as e:errors[r]={'operation':e.operation,'code':e.code,'exit_status':e.status}
    return values,errors


def public_cidr():
    with urllib.request.urlopen('https://checkip.amazonaws.com',timeout=10) as response:
        ip=ipaddress.IPv4Address(response.read(100).decode().strip())
    if not ip.is_global:raise Fault('controller_ip','requires_public_ipv4')
    return str(ip)+'/32'


def ipv4_quote(region,query=pricing.aws):
    filters=[{'Type':'TERM_MATCH','Field':'regionCode','Value':region}]
    result=query('pricing','get-products','--service-code','AmazonVPC','--filters',json.dumps(filters))
    matches=[]
    if result.get('NextToken'):raise Fault('ipv4_price','incomplete_price_list')
    for raw in result['PriceList']:
        item=json.loads(raw) if isinstance(raw,str) else raw
        attrs=item['product']['attributes']
        if attrs.get('regionCode')!=region or not re.fullmatch(r'(?:[A-Z0-9]+-)?PublicIPv4:InUseAddress',attrs.get('usagetype','')):continue
        for term in item.get('terms',{}).get('OnDemand',{}).values():
            for dim in term['priceDimensions'].values():
                if dim['unit'].lower() not in ('hrs','hours') or dim['beginRange']!='0' or dim['endRange']!='Inf':continue
                amount=D(dim['pricePerUnit']['USD'])
                if amount.is_finite() and amount>0:
                    matches.append(dict(usd=str(amount),sku=item['product']['sku'],effective_date=term['effectiveDate']))
    if len(matches)!=1:raise Fault('ipv4_price','unavailable_or_ambiguous_price')
    return matches[0]


def quote(regions,journal=None):
    def price_row(r):
        return {'region':r,'compute':pricing.quote(r,'compute'),'storage':pricing.quote(r,'storage'),'ipv4':ipv4_quote(r)}
    def row(r):
        def one(_):
            try:return price_row(r)
            except RuntimeError as exc:
                if str(exc) in ('Throttling','ExpiredToken'):raise Fault('price',str(exc),retryable=True) from None
                raise
        if journal is None:return one(0)
        return bounded('price',{'region':r},time.monotonic()+360,2,one,journal)
    with cf.ThreadPoolExecutor(max_workers=4) as pool: rows=list(pool.map(row,regions))
    return estimate(rows)


def estimate(rows):
    regions=sorted(x['region'] for x in rows)
    if regions not in SCOPES.values():raise Fault('price','unexpected_geometry')
    # Even the targeted rehearsal has the real, independent four-hour shutdown timer.
    hours=D(5)
    compute=sum(2*hours*D(x['compute']['usd']) for x in rows)
    storage=sum(16*hours*D(x['storage']['usd'])/720 for x in rows)
    ipv4=sum(2*hours*D(x['ipv4']['usd']) for x in rows)
    extra=D(5) if regions==g.REGIONS else D('0.50')
    amounts=dict(compute=compute,gp3=storage,ipv4=ipv4,subtotal=compute+storage+ipv4,
                 incidentals=extra,replacements=D(0),total=compute+storage+ipv4+extra)
    return {'hours_per_node':str(hours),'by_region':rows,'replacement_nodes':0,
            **{k:str(v.quantize(D('.01'),rounding=ROUND_CEILING)) for k,v in amounts.items()}}


def matches_saved_review(config_path, plan_path, receipt_path, config, region):
    if not all(path.is_file() for path in (config_path, plan_path, receipt_path)):
        return False
    try:
        receipt = load(receipt_path)
        saved_config = load(config_path)
    except ValueError:
        return False
    return (isinstance(receipt, dict) and receipt.get('status') == 'passed'
            and receipt.get('region') == region and saved_config == config
            and receipt.get('config_sha256') == g.digest(config_path)
            and receipt.get('plan_sha256') == g.digest(plan_path))


def prepare_region_plan(directory, row, config, terraform, cache, journal):
    region = row['region']
    config_path = directory / 'main.tf.json'
    plan_path = directory / 'base.tfplan'
    receipt_path = directory / 'review.json'
    directory.mkdir(mode=0o700, exist_ok=True)
    io = life.TerraformIO(terraform)
    node = {'region': region}

    def review(relative_name):
        terraform_plan = bounded('tf_show', node, time.monotonic() + 200, 2,
                                 lambda _: io.show(directory, relative_name), journal)
        try:
            return g.review_base(terraform_plan, row, config)
        except ValueError as exc:
            raise fault('plan_review', exc) from None

    if matches_saved_review(config_path, plan_path, receipt_path, config, region):
        try:
            report = review(plan_path.name)
        except Fault as exc:
            if exc.code != 'provider_missing':
                raise
            # The reviewed plan stays in place until a checked replacement is ready.
        else:
            report.update(config_sha256=g.digest(config_path), plan_sha256=g.digest(plan_path))
            if load(receipt_path) != report:
                write_json(receipt_path, report)
            return report, 'reused'

    write_json(config_path, config)
    env = planning.clean_env()
    env.update(TF_IN_AUTOMATION='1', AWS_EC2_METADATA_DISABLED='true', TF_PLUGIN_CACHE_DIR=str(cache))
    bounded('provider_init', node, time.monotonic() + 360, 2,
            lambda left: planning.tf_call(terraform, directory, env, 'init', '-input=false', '-no-color',
                                          timeout=min(240, left)), journal)
    planning.tf_call(terraform, directory, env, 'validate', '-no-color')

    # A failed plan, show or review cannot replace the previous regional plan.
    with tempfile.TemporaryDirectory(dir=directory, prefix='.planning-') as temporary:
        pending = Path(temporary) / 'base.tfplan'
        relative_name = str(pending.relative_to(directory))
        bounded('tf_base_plan', node, time.monotonic() + 600, 2,
                lambda left: io.run(directory, 'plan', '-input=false', '-no-color', '-out=' + relative_name,
                                    timeout=min(420, left)), journal)
        report = review(relative_name)
        report.update(config_sha256=g.digest(config_path), plan_sha256=g.digest(pending))
        with pending.open('rb') as file:
            os.fsync(file.fileno())
        os.replace(pending, plan_path)
    write_json(receipt_path, report)
    return report, 'prepared'


def new_plans(work,regions,tf,cidr,journal):
    public=work/'controller_ssh.pub'
    if not public.exists():
        subprocess.run(['ssh-keygen','-q','-t','ed25519','-N','','-f',str(work/'controller_ssh')],check=True,timeout=20)
    if not (work/'controller_ssh').is_file():raise Fault('keygen','missing_controller_identity')
    def inspect(r):
        def one(_):
            result=discovery.check(r)
            if not result['ready']:
                details=' '.join(result['errors'])
                transient=any(x in details for x in ('throttled','expired_token','network_timeout','connection','aws_unavailable'))
                code=next((x for x in ('access_denied','capacity','throttled','expired_token','network_timeout','connection','aws_unavailable') if x in details),'region_not_ready')
                write_json(work/(r+'-preflight-failure.json'),result)
                raise Fault('regional_discovery',code,retryable=transient)
            return result
        return bounded('regional_discovery',{'region':r},time.monotonic()+480,2,one,journal)
    reports,err=group(regions,inspect,journal,'regional_discovery',6)
    if err:
        for region, error in sorted(err.items()):
            print(f"Planning failed: {region} {error['operation']} {error['code']}", flush=True)
        raise Fault('regional_discovery','see_region_events')
    scan={'account_id':g.ACCOUNT,'revision':'mainnet-v1-reused-amazon-owner-filter','mode':'read-only',
          'instance_type':'t3.micro','ready_regions':sum(x['ready'] for x in reports.values()),
          'planned_regions':regions,'planned_instance_count':2*len(regions),
          'all_regions_ready':all(x['ready'] for x in reports.values()),'regions':[reports[r] for r in regions]}
    write_json(work/'preflight.json',scan)
    rows=g.validate_report(scan,regions)
    cache=work.parent/'provider-cache';cache.mkdir(mode=0o700,exist_ok=True)
    # All regional working directories share one provider cache. Finish each
    # region's provider setup, validation, plan and show before touching the next.
    key = public.read_text().strip()
    plans = {}
    for index, region in enumerate(regions, 1):
        print(f'Planning {index}/{len(regions)} {region}', flush=True)
        started = time.monotonic()
        try:
            config = g.make_config(rows[region], work.name, key, cidr)
            report, action = prepare_region_plan(work / region, rows[region], config, tf, cache, journal)
        except Exception as exc:
            error = fault('base_plan', exc)
            journal.record('base_plan', region, 'region', 1, started, error, source=error.operation)
            status = '' if error.status is None else f' (exit {error.status})'
            print(f'Planning failed: {region} {error.operation} {error.code}{status}', flush=True)
        else:
            plans[region] = report
            journal.record('base_plan', region, 'region', 1, started, plan_action=action)
            print(f'  {action} and reviewed', flush=True)
    if len(plans) != len(regions):
        print(f'Reviewed {len(plans)}/{len(regions)} regions.', flush=True)
        raise Fault('base_plan', 'see_region_events')
    return rows, plans


class RegionalLifecycle(life.Lifecycle):
    def __init__(self,work,inputs,io,read,journal):
        self.work=work;self.pre=inputs['pre'];self.rows=inputs['plans']
        self.m={'controller_cidr':inputs['cidr']};self.campaign=work.name
        self.regions=SCOPES[inputs['mode']];self.io=io;self.read=read;self.journal=journal

    def once(self,r,kind,limits,review,inspect):
        d=self.work/r
        marker=d/(kind+'-apply-intent.json')
        expected_intent=dict(campaign=self.campaign,region=r,kind=kind)
        if marker.exists() and load(marker)!=expected_intent:raise Fault(kind,'apply_intent_changed')
        if not marker.exists():
            if time.monotonic()+120>=limits:raise Fault(kind,'insufficient_setup_time')
            review()
            if time.monotonic()+120>=limits:raise Fault(kind,'insufficient_setup_time')
            write_json(marker,expected_intent,exclusive=True)
            try:self.io.apply(d,kind)
            except Exception as exc:
                self.journal.record('tf_'+kind,r,'region',1,self._apply_start[r,kind],fault('tf_'+kind,exc))
        # A killed subprocess or lost acknowledgement can leave a fully committed graph.
        # Read-only reconciliation follows even when apply reported an error. No second apply.
        def reconcile(_):
            try:return inspect()
            except Fault as e:
                if e.code in ('partial_state','not_visible','throttled','connection','network_timeout'):
                    raise Fault('reconcile_'+kind,e.code,status=e.status,retryable=True) from None
                raise
        return bounded('reconcile_'+kind,{'region':r},min(limits,time.monotonic()+120),3,reconcile,self.journal,pause=3)

    def remember_nodes(self,r,nodes):
        # Keep provider-independent identifiers for the disposable instances and their attached storage.
        # EC2 describes them even after a tag change. The record never grants permission to delete.
        target=self.work/r/'observed-ids.json'
        ids=load(target) if target.exists() else {}
        def add(kind,value):
            if value:ids[kind]=sorted(set(ids.get(kind,[]))|{value})
        for n in nodes:
            reply=self.read(r,'ec2','describe-instances','--instance-ids',n['instance_id'])
            values=[i for group in reply['Reservations'] for i in group['Instances']]
            if len(values)!=1 or values[0]['InstanceId']!=n['instance_id']:raise Fault('inventory','instance_changed')
            node=values[0];add('instances',n['instance_id']);add('Vpcs',node.get('VpcId'));add('Subnets',node.get('SubnetId'))
            add('SecurityGroups',n['security_group_id'])
            for b in node.get('BlockDeviceMappings',[]):add('Volumes',b.get('Ebs',{}).get('VolumeId'))
            for eni in node.get('NetworkInterfaces',[]):add('NetworkInterfaces',eni.get('NetworkInterfaceId'))
        write_json(target,ids)

    def scan(self,r):
        result=life.inventory(r,self.campaign,self.read)
        path=self.work/r/'observed-ids.json'
        if not path.exists():return result
        ids=load(path)
        fields={'instances':('describe-instances','instance-id','InstanceId'),
                'Volumes':('describe-volumes','volume-id','VolumeId'),'Vpcs':('describe-vpcs','vpc-id','VpcId'),
                'Subnets':('describe-subnets','subnet-id','SubnetId'),'SecurityGroups':('describe-security-groups','group-id','GroupId'),
                'NetworkInterfaces':('describe-network-interfaces','network-interface-id','NetworkInterfaceId')}
        for category,keys in ids.items():
            op,attr,key=fields[category]
            reply=self.read(r,'ec2',op,'--filters','Name='+attr+',Values='+','.join(keys))
            found=([i['InstanceId'] for res in reply['Reservations'] for i in res['Instances'] if i['State']['Name']!='terminated']
                   if category=='instances' else [row[key] for row in reply[category]])
            result[category]=sorted(set(found)|set(result[category]))
        return result

    def provision(self,deadline):
        self.io.deadline=deadline
        self._apply_start={}
        def base(r):
            d=self.work/r; cfg,ext=self.config(r); expected=g.addresses(cfg)
            def review():
                if ext or self.io.state(d) or (d/'terraform.tfstate').exists():
                    raise Fault('base','unexpected_existing_state')
                # An empty state cannot justify a fresh create if this campaign already has tagged resources.
                if any(life.inventory(r,self.campaign,self.read).values()):
                    raise Fault('base','inventory_without_recorded_apply')
                if g.digest(d/'base.tfplan')!=self.rows[r]['plan_sha256']:
                    raise Fault('base','saved_plan_changed')
                result=g.review_base(self.io.show(d,'base.tfplan'),self.pre[r],cfg)
                if result!={k:v for k,v in self.rows[r].items() if k not in ('plan_sha256','config_sha256')}:
                    raise Fault('base','saved_plan_review_changed')
            def inspect():
                state=set(self.io.state(d)); allowed=expected|(g.addresses(ext) if ext else set())
                if not state<=allowed:raise Fault('base','unexpected_state_address')
                if not expected<=state:raise Fault('base','partial_state')
                nodes=self.io.outputs(d)
                if len(nodes)!=2 or {(x['region'],x['role']) for x in nodes}!={(r,'reference'),(r,'probe')}:
                    raise Fault('base','output_identity')
                verified=[life.verify_node(n,self.campaign,self.pre[r],self.read) for n in nodes]
                self.remember_nodes(r,verified)
                return verified
            self._apply_start[r,'base']=time.monotonic()
            return self.once(r,'base',deadline,review,inspect)
        bases,errors=group(self.regions,base,self.journal,'base')
        if errors:return [],errors
        nodes=[n for r in self.regions for n in bases[r]]
        if len({n['public_ip'] for n in nodes})!=len(nodes) or len({n['instance_id'] for n in nodes})!=len(nodes):
            raise Fault('inventory','duplicate_node')
        ips={n['region']:n['public_ip'] for n in nodes if n['role']=='probe'}
        file=self.work/'probe_ips.json'
        if file.exists() and load(file)!=ips:raise Fault('inventory','probe_addresses_changed')
        write_json(file,ips)
        groups={n['region']:n['security_group_id'] for n in nodes if n['role']=='reference'}
        def rules(r):
            d=self.work/r;cfg,ext=self.config(r);spec=g.extension(r,ips)
            def review():
                if set(self.io.state(d))!=g.addresses(cfg):raise Fault('reference','unexpected_base_state')
                write_json(d/'reference.tf.json',spec)
                plan=bounded('tf_reference_plan',{'region':r},deadline,2,lambda _:self.io.plan(d,'reference'),self.journal)
                g.review_reference(plan,r,ips,groups[r],cfg)
            def inspect():
                state=set(self.io.state(d));wanted=g.addresses(cfg)|g.addresses(spec)
                if not state<=wanted:raise Fault('reference','unexpected_state_address')
                if state!=wanted:raise Fault('reference','partial_state')
                # Verify live inbound 443 membership and controller-only SSH, including untagged rules.
                result=self.read(r,'ec2','describe-security-group-rules','--filters','Name=group-id,Values='+groups[r])
                inbound=[x for x in result['SecurityGroupRules'] if not x['IsEgress']]
                actual={(x.get('IpProtocol'),x.get('FromPort'),x.get('ToPort'),x.get('CidrIpv4')) for x in inbound}
                wanted={('tcp',443,443,ip+'/32') for ip in ips.values()}|{('tcp',22,22,self.m['controller_cidr'])}
                if actual!=wanted or len(inbound)!=len(wanted):raise Fault('reference','ingress_identity')
                return len(ips)
            self._apply_start[r,'reference']=time.monotonic()
            return self.once(r,'reference',deadline,review,inspect)
        _,errors=group(self.regions,rules,self.journal,'reference')
        return nodes,errors

    def teardown(self,out,sleep=time.sleep):
        self.io.deadline=None
        states,errors=group(self.regions,self.destroy,self.journal,'destroy',6)
        scans=[]
        for round_no in range(2):
            def scan(r):
                return bounded('cleanup_inventory',{'region':r},time.monotonic()+240,3,
                               lambda _:self.scan(r),self.journal,pause=2)
            values,failed=group(self.regions,scan,self.journal,'inventory',8)
            scans.append({'regions':values,'errors':failed})
            result=dict(campaign=self.campaign,states=states,destroy_errors=errors,inventories=scans,
                        verified=g.cleanup_verified(states,errors,scans,self.regions))
            write_json(out/'cleanup.json',result)
            if round_no==0:sleep(10)
        return result

