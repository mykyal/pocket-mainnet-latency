"""Regional lifecycle building blocks. No standalone deployment entrypoint.
Call only from an approved, exclusively locked campaign runner. Tests inject I/O.
"""
import concurrent.futures as cf, json, os, signal, subprocess, time, ipaddress, re
from pathlib import Path
import global_mainnet_infrastructure as g
import prepare_mainnet_global as auth

need=g.require
load=lambda p:json.loads(p.read_text())

def parallel(fn, regions, workers=6):
    values={}; errors={}
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        tasks={pool.submit(fn,r):r for r in regions}
        for f in cf.as_completed(tasks):
            r=tasks[f]
            try:values[r]=f.result()
            except Exception as e:errors[r]=type(e).__name__
    return values,errors

class TerraformIO:
    """Real subprocess adapter, not a launch command. Refresh per operation.
    No mutating operation retry. Preserve state via graceful interruption.
    """
    def __init__(self,tf):self.tf=Path(tf);self.deadline=None
    def run(self,d,*args,timeout=420):
        need(args and args[0] in ('show','state','output','plan','apply'),'Unsupported Terraform operation')
        if args[0]=='apply':need(args[-1] in ('base.tfplan','reference.tfplan','cleanup.tfplan'),'Only saved plans may be applied')
        if args[0]=='state':need(args==('state','list'),'Only state listing supported')
        e=auth.clean_env(); e.update(TF_IN_AUTOMATION='1',AWS_EC2_METADATA_DISABLED='true',AWS_PAGER='')
        if args[0] in ('plan','apply'):
            e,expiry=auth.credentials()
            timeout=min(timeout,int(auth.remaining_seconds(expiry)-60))
            if timeout<120:
                e.clear(); raise ValueError('Insufficient credential lifetime for Terraform operation')
        try:
            if self.deadline is not None:
                reserve=110 if args[0] in ('plan','apply') else 2
                timeout=min(timeout,int(self.deadline-time.monotonic()-reserve))
                need(timeout>=(120 if args[0] in ('plan','apply') else 1),'Insufficient remaining operation time')
            p=subprocess.Popen([str(self.tf),*args],cwd=d,env=e,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,start_new_session=True)
            try:out,err=p.communicate(timeout=timeout)
            except BaseException:
                if p.poll() is None:
                    try:os.killpg(p.pid,signal.SIGINT)
                    except ProcessLookupError:pass
                    try:p.communicate(timeout=90)
                    except subprocess.TimeoutExpired:
                        try:os.killpg(p.pid,signal.SIGTERM)
                        except ProcessLookupError:pass
                        try:p.communicate(timeout=15)
                        except subprocess.TimeoutExpired:
                            os.killpg(p.pid,signal.SIGKILL);p.communicate()
                raise
            if p.returncode:
                # Private regional diagnostic only, not an exported report.
                from campaign_diagnostics import process_failure
                raise process_failure('tf_'+args[0],p.returncode,err)
            return out
        finally:e.clear()
    def state(self,d):
        return self.run(d,'state','list',timeout=90).splitlines() if (d/'terraform.tfstate').exists() else []
    def show(self,d,plan):return json.loads(self.run(d,'show','-json',plan,timeout=90))
    def state_values(self,d):return json.loads(self.run(d,'show','-json',timeout=90))
    def plan(self,d,kind):
        need(kind in ('reference','cleanup'),'Unexpected plan type')
        opts=['-destroy'] if kind=='cleanup' else []
        self.run(d,'plan',*opts,'-input=false','-no-color','-out='+kind+'.tfplan')
        return self.show(d,kind+'.tfplan')
    def apply(self,d,kind):
        need(kind in ('base','reference','cleanup'),'Unexpected apply type')
        self.run(d,'apply','-input=false','-no-color','-parallelism=5',kind+'.tfplan',timeout=600)
    def outputs(self,d):return [x['value'] for x in json.loads(self.run(d,'output','-json',timeout=90)).values()]

# Campaign tag inventory includes security-group rules; missing API categories are errors.
OPS=[('describe-volumes','Volumes','VolumeId'),('describe-vpcs','Vpcs','VpcId'),('describe-subnets','Subnets','SubnetId'),('describe-security-groups','SecurityGroups','GroupId'),('describe-internet-gateways','InternetGateways','InternetGatewayId'),('describe-route-tables','RouteTables','RouteTableId'),('describe-key-pairs','KeyPairs','KeyPairId'),('describe-network-interfaces','NetworkInterfaces','NetworkInterfaceId'),('describe-security-group-rules','SecurityGroupRules','SecurityGroupRuleId')]

def aws_read(region,*args):
    # Only read calls allowed. Export and verify credentials for each call.
    need(len(args)>=2 and args[0]=='ec2' and (args[1].startswith('describe-') or args[1]=='get-console-output'),'Not an AWS read operation')
    env,expiry=auth.credentials()
    try:
        p=subprocess.run(['aws',*args,'--region',region,'--output','json','--no-cli-pager','--cli-connect-timeout','5','--cli-read-timeout','20'],env=env,text=True,capture_output=True,timeout=60)
        need(p.returncode==0,'AWS read failed'); return json.loads(p.stdout)
    finally:env.clear()

def inventory(region,campaign,read=aws_read):
    f=['--filters','Name=tag:Project,Values='+g.PROJECT,'Name=tag:Campaign,Values='+campaign]
    a=read(region,'ec2','describe-instances',*f)
    out={'instances':[i['InstanceId'] for res in a['Reservations'] for i in res['Instances'] if i['State']['Name']!='terminated']}
    for op,k,idkey in OPS:out[k]=[x[idkey] for x in read(region,'ec2',op,*f)[k]]
    need(set(out)==set(g.INVENTORY_KEYS),'Incomplete inventory')
    return out

def verify_node(n,campaign,row,read=aws_read):
    r=n['region'];role=n['role'];need(r==row['region'] and role in ('probe','reference'),'Unexpected node role')
    need(re.fullmatch('i-[0-9a-f]+',n['instance_id']) and re.fullmatch('sg-[0-9a-f]+',n['security_group_id']) and ipaddress.IPv4Address(n['public_ip']).is_global,'Invalid instance identity')
    a=read(r,'ec2','describe-instances','--instance-ids',n['instance_id']);vs=[i for res in a['Reservations'] for i in res['Instances']];need(len(vs)==1,'Instance lookup mismatch')
    v=vs[0];tags={t['Key']:t['Value'] for t in v['Tags']}
    need(tags.get('Project')==g.PROJECT and tags.get('Campaign')==campaign and tags.get('Role')==role and v['InstanceId']==n['instance_id'] and v['PublicIpAddress']==n['public_ip'] and v['InstanceType']=='t3.micro' and v['ImageId']==row['ami']['id'] and v['Placement']['AvailabilityZone']==row[role+'_zone']==n['zone'] and n['zone_id']==row[role+'_zone_id'] and {s['GroupId'] for s in v['SecurityGroups']}=={n['security_group_id']} and v['State']['Name'] in ('pending','running'),'AWS instance attribution mismatch')
    return n

class Lifecycle:
    """Regional plan/apply/cleanup coordinator. Requires externally checked launch gate,
    exclusive lock, durable execution marker and separate execution approval.
    No CLI. Caller must ensure cleanup runs even on interrupt or collection failure.
    """
    def __init__(self,work,b,pre,manifest,io,read=aws_read):
        self.work=Path(work);self.b=b;self.pre=pre;self.m=manifest;self.io=io;self.read=read
        self.campaign=b['campaign'];self.rows={x['region']:x for x in b['region_plans']}
    def config(self,r):
        d=self.work/r
        need(d.is_dir() and not d.is_symlink() and not any((d/name).is_symlink() for name in
             ('main.tf.json','reference.tf.json','terraform.tfstate','terraform.tfstate.backup','base.tfplan','reference.tfplan','cleanup.tfplan')),
             'Unsafe regional state path')
        cfg=g.make_config(self.pre[r],self.campaign,(self.work/'controller_ssh.pub').read_text().strip(),self.m['controller_cidr'])
        need(load(d/'main.tf.json')==cfg and g.digest(d/'main.tf.json')==self.rows[r]['config_sha256'],'Changed base config')
        ext=d/'reference.tf.json';need({p.name for p in d.iterdir() if p.name.endswith(('.tf','.tf.json'))}==({'main.tf.json','reference.tf.json'} if ext.exists() else {'main.tf.json'}),'Unexpected Terraform configuration')
        spec=None
        if ext.exists():spec=g.extension(r,load(self.work/'probe_ips.json'));need(load(ext)==spec,'Changed reference config')
        return cfg,spec
    def base(self,r,deadline):
        d=self.work/r;cfg,ext=self.config(r);need(ext is None and not self.io.state(d) and not (d/'terraform.tfstate').exists(),'Campaign already has state')
        need(time.monotonic()+120<deadline,'Insufficient base deployment time')
        need(g.digest(d/'base.tfplan')==self.rows[r]['plan_sha256'],'Changed base plan')
        actual=g.review_base(self.io.show(d,'base.tfplan'),self.pre[r],cfg)
        need(actual=={k:v for k,v in self.rows[r].items() if k not in ('config_sha256','plan_sha256','credential_plan_attempts')},'Base plan review mismatch')
        self.io.apply(d,'base') # no retry, even if partial state exists
        nodes=self.io.outputs(d);need(len(nodes)==2 and {(n['region'],n['role']) for n in nodes}=={(r,'probe'),(r,'reference')},'Wrong output nodes')
        return [verify_node(n,self.campaign,self.pre[r],self.read) for n in nodes]
    def prepare_ips(self,nodes):
        need(len(nodes)==62 and {(n['region'],n['role']) for n in nodes}=={(r,k) for r in g.REGIONS for k in ('probe','reference')} and len({n['instance_id'] for n in nodes})==62 and len({n['public_ip'] for n in nodes})==62,'Incomplete or duplicate node inventory')
        for n in nodes:verify_node(n,self.campaign,self.pre[n['region']],self.read)
        ips={n['region']:n['public_ip'] for n in nodes if n['role']=='probe'}
        for r in g.REGIONS:g.extension(r,ips)
        need(not (self.work/'probe_ips.json').exists(),'Probe inventory already exists');g.write_json(self.work/'probe_ips.json',ips);return ips
    def reference(self,r,ips,group,deadline):
        d=self.work/r;cfg,ext=self.config(r);need(ext is None and ips==load(self.work/'probe_ips.json'),'Unexpected reference phase')
        need(time.monotonic()+120<deadline,'Insufficient reference deployment time')
        need(set(self.io.state(d))==g.addresses(cfg),'Incomplete base state')
        refs=[n for n in self.io.outputs(d) if n['role']=='reference'];need(len(refs)==1 and refs[0]['security_group_id']==group,'Wrong reference group')
        verify_node(refs[0],self.campaign,self.pre[r],self.read)
        spec=g.extension(r,ips);g.write_json(d/'reference.tf.json',spec)
        p=self.io.plan(d,'reference');g.review_reference(p,r,ips,group,cfg)
        need(time.monotonic()+120<deadline,'Insufficient reference apply time')
        self.io.apply(d,'reference') # no retry
        need(set(self.io.state(d))==g.addresses(cfg)|g.addresses(spec),'Incomplete reference state')
        return 31
    def destroy(self,r):
        d=self.work/r;cfg,ext=self.config(r);state=self.io.state(d);allowed=g.allowed_state(cfg,ext,state)
        if state:
            # Check tagged resource ownership in saved state, not just address names.
            module=self.io.state_values(d)['values']['root_module'];need(not module.get('child_modules'),'Unexpected state modules')
            resources=module['resources'];need(len(resources)==len(state) and {x['address'] for x in resources}==set(state),'State values do not match addresses')
            for x in resources:
                if x['type'] not in ('aws_route','aws_route_table_association'):
                    tags=x['values'].get('tags_all',{});need(tags.get('Project')==g.PROJECT and tags.get('Campaign')==self.campaign,'State resource ownership mismatch')
            p=self.io.plan(d,'cleanup');g.review_destroy(p,allowed,state)
            from campaign_diagnostics import check_destroy_ownership
            check_destroy_ownership(p,self.campaign)
            self.io.apply(d,'cleanup')
        return self.io.state(d)
    def cleanup(self,out,sleep=time.sleep):
        # Attempt every region even if another fails. Inventory never inferred from state.
        states,errors=parallel(self.destroy,g.REGIONS); scans=[]
        for i in range(2):
            rows,errs=parallel(lambda r:inventory(r,self.campaign,self.read),g.REGIONS,8);scans.append({'regions':rows,'errors':errs})
            if i==0:sleep(10)
        result={'campaign':self.campaign,'states':states,'destroy_errors':errors,'inventories':scans,'verified':g.cleanup_verified(states,errors,scans)}
        g.write_json(out,result);return result
