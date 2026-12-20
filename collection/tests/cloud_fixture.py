"""In-memory EC2 and Terraform adapters for exercising the actual scoped lifecycle."""
from pathlib import Path
import base64
import copy
import hashlib
import json
import time

from protocol import REGIONS,encode,save,need,digest
import infrastructure as infra

ACCOUNT='123456789012'
CIDR='9.9.9.9/32'


def preflight(g,regions):
    rows=[]
    for r in regions:
        ami='ami-'+'1'*17
        name='al2023-ami-2023.7-kernel-6.1-x86_64'
        owner='000000000001'
        rows.append(dict(region=r,ready=True,errors=[],existing_instances=[],probe_zone=r+'a',reference_zone=r+'b',
             probe_zone_id='az1',reference_zone_id='az2',suitable_zones=[r+'a',r+'b'],
             available_zones={r+'a':'az1',r+'b':'az2'},ami_parameter_id=ami,quota={'sufficient_total_limit':True},
             ami=dict(id=ami,name=name,architecture='x86_64',owner_id=owner,owner_verification='AWS describe-images --owners amazon'),
             ami_observed=dict(ImageId=ami,Name=name,OwnerId=owner,Architecture='x86_64',Public=True,
                               RootDeviceType='ebs',State='available',VirtualizationType='hvm')))
    return g.validate_report(dict(account_id=ACCOUNT,revision='mainnet-v1-reused-amazon-owner-filter',
        mode='read-only',all_regions_ready=True,instance_type='t3.micro',planned_instance_count=2*len(rows),
        ready_regions=len(rows),planned_regions=regions,regions=rows),regions)


def pin(n,wrong=False):
    import regional_transport as rt
    blob=rt.ED_PREFIX+b'x'*32
    signed=rt.ED_PREFIX+b'z'*32 if wrong else blob
    fingerprint='SHA256:'+base64.b64encode(hashlib.sha256(signed).digest()).decode().rstrip('=')
    console=f'{rt.BEGIN}\n256 {fingerprint} host (ED25519)\n{rt.END}'
    line=n['public_ip']+' ssh-ed25519 '+base64.b64encode(blob).decode()
    return rt.authenticate_once(n,lambda *a:dict(InstanceId=n['instance_id'],Output=console),lambda *a:line)


class Cloud:
    def __init__(self,folder,ci,diag,mode='rehearsal',fault='',*,existing=None):
        self.ci=ci
        self.g=g=ci.g
        self.regions=sorted(REGIONS[mode])
        self.first=self.regions[0]
        self.mode,self.fault=mode,fault
        self.campaign='pv2-20261214-000000-012345abcdef'
        if existing:
            self.work=existing
            self.campaign=existing.name
        else:
            self.work=folder/self.campaign
            self.work.mkdir(parents=True)
        self.intents=[]
        self.cfg,self.nodes,self.store,self.base_plan,self.ids={},{},{},{},{}
        pre=preflight(g,self.regions)
        plans={}
        (self.work/'controller_ssh.pub').write_text('ssh-ed25519 offline')
        for i,r in enumerate(self.regions,1):
            d=self.work/r
            d.mkdir()
            self.store[r]={}
            self.nodes[r]=[dict(instance_id=f'i-{i:016x}{j}',security_group_id=f'sg-{i:016x}{j}',
                       region=r,role=role,zone=pre[r][role+'_zone'],zone_id=pre[r][role+'_zone_id'],
                       public_ip=f'8.8.{i}.{j}') for j,role in enumerate(['probe','reference'],1)]
            self.cfg[r]=g.make_config(pre[r],self.campaign,'ssh-ed25519 offline',CIDR)
            save(d/'main.tf.json',self.cfg[r])
            self.base_plan[r]=dict(resource_changes=self.changes(r,self.cfg[r]))
            save(d/'base.tfplan',self.base_plan[r])
            rep=g.review_base(self.show(d,'base.tfplan'),pre[r],self.cfg[r])
            plans[r]=dict(rep,config_sha256=digest(d/'main.tf.json'),plan_sha256=digest(d/'base.tfplan'))
        self.review=dict(pre=pre,plans=plans,cidr=CIDR,mode=mode,campaign=self.campaign,source='simulation')
        self.life=infra.lifecycle(ci,self.work,self.review,None,diag.Journal(self.work/'events.jsonl'),self.read,self)

    def changes(self,r,cfg):
        changes=[]
        for typ,entries in cfg['resource'].items():
            for name,v in entries.items():
                after=copy.deepcopy(v)
                if typ=='aws_instance':
                    for k in ('root_block_device','metadata_options','credit_specification'):
                        after[k]=[after[k]]
                if typ=='aws_vpc_security_group_ingress_rule' and v['from_port']==443:
                    after['security_group_id']=self.nodes[r][1]['security_group_id']
                changes.append(dict(address=typ+'.'+name,name=name,type=typ,mode='managed',
                                    change=dict(actions=['create'],after=after)))
        return changes

    def show(self,d,path):
        return copy.deepcopy(self.base_plan[d.name])

    def state(self,d):
        return sorted(self.store[d.name])

    def state_values(self,d):
        return {'values':{'root_module':{'resources':list(self.store[d.name].values())}}}

    def outputs(self,d):
        return self.nodes[d.name]

    def plan(self,d,kind):
        r=d.name
        if kind=='reference':
            changes=self.changes(r,json.loads((d/'reference.tf.json').read_text()))
        else:
            changes=[dict(address=x['address'],mode='managed',type=x['type'],
                          change=dict(actions=['delete'],before=copy.deepcopy(x['values']))) for x in self.store[r].values()]
            if self.fault=='ownership':
                changes[0]['change']['before']['tags_all']['Campaign']='someone-else'
        doc=dict(resource_changes=changes)
        (d/(kind+'.tfplan')).write_bytes(encode(doc))
        return doc

    def apply(self,d,kind):
        r=d.name
        need((d/('destroy-reviewed.json' if kind=='cleanup' else kind+'-apply-intent.json')).exists(),'missing_intent')
        self.intents.append((r,kind))
        if kind=='cleanup':
            self.store[r]={}
            return
        changes=json.loads((d/(kind+'.tfplan')).read_text())['resource_changes']
        a=r.replace('-','_')
        for x in changes:
            typ=x['type']
            name=x['name']
            tag=dict(Campaign=self.campaign,Project=self.g.PROJECT)
            vals=dict(id=x['address'],tags_all=tag)
            if typ=='aws_route':
                vals.update(route_table_id='aws_route_table.'+a,gateway_id='aws_internet_gateway.'+a)
            if typ=='aws_route_table_association':
                vals.update(route_table_id='aws_route_table.'+a,subnet_id='aws_subnet.'+name)
            self.store[r][x['address']]=dict(address=x['address'],type=typ,values=vals)
            if self.fault=='partial' and r==self.first and kind=='base':
                raise TimeoutError('lost after first create')
        if self.fault=='lost' and r==self.first:
            raise TimeoutError('acknowledgement lost')

    def read(self,r,service,op,*params):
        need(service=='ec2' and op.startswith('describe-'),'unexpected_operation')
        nodes=self.nodes[r]
        if op=='describe-instances':
            entries=[]
            if self.store[r]:
                for n in nodes:
                    if params[0]=='--instance-ids' and params[1]!=n['instance_id']:
                        continue
                    tags=dict(Role=n['role'],Campaign=self.campaign,Project=self.g.PROJECT)
                    entries.append(dict(InstanceId=n['instance_id'],Tags=[dict(Key=k,Value=v) for k,v in tags.items()],
                        State={'Name':'running'},PublicIpAddress=n['public_ip'],InstanceType='t3.micro',
                        ImageId='ami-'+'1'*17,Placement={'AvailabilityZone':n['zone']},
                        SecurityGroups=[{'GroupId':n['security_group_id']}],VpcId='vpc-test',SubnetId='subnet-test',
                        BlockDeviceMappings=[{'Ebs':{'VolumeId':'vol-test'}}],NetworkInterfaces=[{'NetworkInterfaceId':'eni-test'}]))
            return dict(Reservations=[dict(Instances=entries)])
        if op=='describe-security-group-rules' and params[-1].startswith('Name=group-id'):
            entries=[dict(IsEgress=False,IpProtocol='tcp',FromPort=22,ToPort=22,CidrIpv4=CIDR)]
            if params[-1].endswith(nodes[1]['security_group_id']):
                entries.extend(dict(IsEgress=False,IpProtocol='tcp',FromPort=443,ToPort=443,
                    CidrIpv4=n[0]['public_ip']+'/32') for n in self.nodes.values())
            if self.fault=='broad':
                entries[-1]['CidrIpv4']='0.0.0.0/0'
            return dict(SecurityGroupRules=entries)
        if op=='describe-volumes' and self.fault=='residual' and (r,'cleanup') in self.intents:
            return {'Volumes':[dict(VolumeId='vol-test')]}
        category=next(k for a,k,_ in self.ci.life.OPS if a==op)
        return {category:[]}

    def up(self):
        nodes,errors=self.life.provision(time.monotonic()+1000)
        if errors:
            raise ValueError('provision_failed '+str(errors))
        infra.check_nodes(self.ci,nodes,self.review,self.read)
        for n in nodes:
            pin(n,self.fault=='host_key')
        return nodes

    def down(self):
        return self.life.teardown(self.work,sleep=lambda _:None)

