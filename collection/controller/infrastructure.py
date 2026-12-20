"""Account-specific, inspectable V2 materialisation of the retained 2.0.1 lifecycle."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D,ROUND_CEILING
import hashlib
import io
import shlex
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import threading
import time

from protocol import (ROOT,CLIENT,TERRAFORM,REGIONS,CAMPAIGN,NS,need,encode,decode,save,
                      hash_obj,digest,discover)
from probe import check_stage

TEMPLATE=ROOT/'collection/template'
FIVE=sorted(REGIONS['pilot'])
REMOTE=['collection/design.json','collection/build.json']+['collection/controller/'+f+'.py' for f in
    ('protocol','probe','agent','worker','probe_runtime')]+[
    'collection/template/public_tool/'+f+'.py' for f in ('discover','launch','mainnet_worker','measurement_contract')]

def replace(s,old,new):
    need(s.count(old)==1,'release_2_0_1_context_changed')
    return s.replace(old,new)


def adapted(path,account):
    """Only the materialised private copy changes. No mutation of imported constants."""
    s=path.read_text().replace('__AWS_ACCOUNT_ID__',account)
    if path.name=='global_mainnet_infrastructure.py':
        s=replace(s,'(REGIONS, ["ap-southeast-3"])',f'(REGIONS, ["ap-southeast-3"], {FIVE!r})')
        s=replace(s,"(REGIONS, ['ap-southeast-3'])",f"(REGIONS, ['ap-southeast-3'], {FIVE!r})")
        s=replace(s,'geometry = REGIONS if set(ips) == set(REGIONS) else ["ap-southeast-3"]',
                  f'geometry = {FIVE!r} if sorted(ips)=={FIVE!r} else REGIONS if set(ips)==set(REGIONS) else ["ap-southeast-3"]')
        # The boot timer remains. A persistent wall timer also survives a reboot.
        s=replace(s,'systemctl enable --now pocket-pilot-expiry.timer',
                  """systemctl enable --now pocket-pilot-expiry.timer
expiry=$(date -u -d '+240 minutes' '+%Y-%m-%d %H:%M:%S UTC')
cat >/etc/systemd/system/pocket-v2-absolute.timer <<EOF
[Unit]
Description=Independent absolute expiry
[Timer]
OnCalendar=$expiry
Persistent=true
AccuracySec=1s
Unit=pocket-pilot-expiry.service
[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl enable --now pocket-v2-absolute.timer""")
    elif path.name=='campaign_infrastructure.py':
        s=replace(s,"SCOPES={'validation':[JAKARTA],'production':g.REGIONS}",
                  'SCOPES='+repr({k:sorted(v) for k,v in REGIONS.items()}))
        # Scope identity must agree with the peer set even if another mode is valid.
        s=replace(s,'spec=g.extension(r,ips)',"spec=g.extension(r,ips); g.require(set(ips)==set(self.regions),'wrong peer scope')")
        s=replace(s,'g.review_reference(plan,r,ips,groups[r],cfg)',
                  """g.review_reference(plan,r,ips,groups[r],cfg)
                write_json(d/'phase-b-review.json',dict(region=r,peers=ips,group=groups[r],
                           sha256=g.digest(d/'reference.tfplan')),exclusive=True)""")
    elif path.name=='global_mainnet_lifecycle.py':
        s=replace(s,"spec=g.extension(r,load(self.work/'probe_ips.json'))",
          "peers=load(self.work/'probe_ips.json');need(set(peers)==set(self.regions),'Wrong scope');spec=g.extension(r,peers)")
        s=replace(s,"self.io.apply(d,'cleanup')",
                  """from campaign_diagnostics import write_json
            write_json(d/'destroy-reviewed.json',dict(sha256=g.digest(d/'cleanup.tfplan'),state=state))
            self.io.apply(d,'cleanup')""")
    return s.encode()


def materialize(work,account,create):
    need(re.fullmatch('[0-9]{12}',account),'account_id')
    base=work/'engine'
    expected={}
    for src in sorted(TEMPLATE.rglob('*.py')):
        rel=src.relative_to(TEMPLATE)
        out=base/rel
        data=adapted(src,account)
        if create:
            out.parent.mkdir(parents=True,exist_ok=True)
            with out.open('xb') as f:
                f.write(data)
        need(out.resolve()==out and out.read_bytes()==data,'engine_source_changed')
        expected[str(rel)]=hashlib.sha256(data).hexdigest()
    need({str(p.relative_to(base)) for p in base.rglob('*') if p.is_file()}==set(expected),'extra_engine_file')
    # Only one account is ever loaded by a controller process.
    sys.path.insert(0,str(base/'public_tool'))
    import campaign_infrastructure as ci
    import campaign_diagnostics as diag
    need(ci.g.ACCOUNT==account and ci.discovery.ACCOUNT==account and
         ci.SCOPES=={k:sorted(v) for k,v in REGIONS.items()},'engine_binding')
    return ci,diag,hash_obj(expected)


def tool(name,sha,paths):
    for p in paths:
        if p and Path(p).is_file() and os.access(p,os.X_OK) and digest(p)==sha:
            return Path(p).resolve()
    raise ValueError(name+'_pin_not_found')


def tools(cleanup=False):
    import shutil
    home=Path.home()
    base=ROOT.parent
    tf=tool('terraform',TERRAFORM,[base/'.tools/terraform',shutil.which('terraform')])
    return tf,None if cleanup else tool('qualified_client',CLIENT,[base/'pocket-ap'])


def price(ci,d,extra,*,price_row=None,read_rate=None):
    import review_mainnet_global_cost as pricing
    need(extra.is_finite() and extra>0,'explicit_incidental_allowance_required')
    def one(r):
        return dict(region=r,compute=pricing.quote(r,'compute'),storage=pricing.quote(r,'storage'),
                    ipv4=ci.ipv4_quote(r))
    with ThreadPoolExecutor(max_workers=3) as pool:
        rows=list(pool.map(price_row or one,sorted(d['regions'])))
    need([v['region'] for v in rows]==sorted(d['regions']),'pricing_regions')
    nominal=D(0)
    rate=None
    if d['rows']:
        rate=(read_rate or pocket_rate)()
        need(D(rate['per_relay']).is_finite() and D(rate['per_relay'])>0,'invalid_pocket_price')
        nominal=D(rate['per_relay'])*d['budget']['total_logical_relay_ceiling']
    def cost(key,count):
        values=[D(x[key]['usd']) for x in rows]
        need(all(v.is_finite() and v>0 for v in values),'price_unavailable')
        return count*5*sum(values)
    compute,storage,ip=cost('compute',2),cost('storage',D(16)/720),cost('ipv4',2)
    return dict(rows=rows,compute=str(compute),disk=str(storage),ip=str(ip),
                extra_usd=str(extra),hours_priced=5,boot_expiry_minutes=240,rate=rate,
                nominal_pokt=str(nominal),planning_usd=str((compute+storage+ip+extra).quantize(D('.01'),rounding=ROUND_CEILING)))


def pocket_rate():
    import review_mainnet_global_cost as pricing
    def query(argv):
        for i in range(3):
            try:
                return discover.query(argv)
            except ValueError as exc:
                if not str(exc).startswith('Read-only network query failed: ') or i==2:
                    raise
            except subprocess.TimeoutExpired:
                if i==2:
                    raise
            time.sleep(i+1)
    service=query(['pocketd','query','service','show-service','eth','--network=main','--output','json'])['service']
    params=query(['pocketd','query','shared','params','--network=main','--output','json'])['params']
    rate=pricing.relay_price(service,params)
    return dict(per_relay=rate['nominal_pokt_per_relay'],cu=rate['compute_units'],
                multiplier=rate['multiplier'],granularity=rate['granularity'])


def stage_manifest():
    files=REMOTE
    return {p:digest(ROOT/p) for p in files}|{'client':CLIENT}


def bundle(work,binary,expected):
    files=stage_manifest()
    need(hash_obj(files)==expected and digest(binary)==CLIENT,'bundle_source_changed')
    p=work/'probe.tar'
    with tarfile.open(p,'x',format=tarfile.GNU_FORMAT) as tar:
        for rel,h in files.items():
            path=ROOT/rel if rel!='client' else binary
            need(digest(path)==h,'stage_input')
            tar.add(path,arcname=rel,recursive=False)
        obj=encode(files)
        info=tarfile.TarInfo('files.json')
        info.mode=0o600
        info.size=len(obj)
        tar.addfile(info,io.BytesIO(obj))
    return p,digest(p)


def snapshot(work,regions):
    """Bind regional saved plans, provider executables, lockfiles, SSH public key and scans."""
    files=['controller_ssh.pub','preflight.json']
    for r in regions:
        base=work/r
        files.extend(f'{r}/{n}' for n in ('main.tf.json','base.tfplan','review.json','.terraform.lock.hcl'))
        # Terraform commonly symlinks the architecture directory into the shared plugin cache.
        folder=base/'.terraform/providers/registry.terraform.io/hashicorp/aws/6.36.0/linux_amd64'
        providers=list(folder.glob('terraform-provider-aws_v*'))
        need(len(providers)==1 and re.fullmatch('terraform-provider-aws_v6[.]36[.]0(_x[0-9]+)?',providers[0].name)
             and providers[0].is_file() and os.access(providers[0],os.X_OK) and
             (providers[0].resolve().is_relative_to(work) or
              providers[0].resolve().is_relative_to(work.parent/'provider-cache')),
             'provider_missing_or_unexpected')
        files.append(str(providers[0].relative_to(work)))
    return {p:digest(work/p) for p in files}


def read_adapter(ci):
    """Account-checked temporary credential snapshot for bounded, read-only inventory calls."""
    lock=threading.Lock()
    cached={}
    def read(region,*args):
        need(args[0]=='ec2' and (args[1].startswith('describe-') or args[1]=='get-console-output'),'read_filter')
        with lock:
            if not cached or ci.planning.remaining_seconds(cached['expiry'])<125:
                env,expiry=ci.planning.credentials()
                cached.update(env=env,expiry=expiry)
            env=cached['env'].copy()
        try:
            proc=subprocess.run(['aws',*args,'--region',region,'--output','json','--no-cli-pager',
                                 '--cli-connect-timeout','5','--cli-read-timeout','20'],env=env,
                                capture_output=True,timeout=60)
            if proc.returncode:
                from campaign_diagnostics import process_failure
                raise process_failure('read',proc.returncode,proc.stderr.decode(errors='replace'))
            return decode(proc.stdout)
        finally:
            env.clear()
    def resilient(region,*args):
        from campaign_diagnostics import Fault
        for i in range(3):
            try:
                return read(region,*args)
            except Fault as exc:
                if not exc.retryable or i==2:
                    raise
            except subprocess.TimeoutExpired:
                if i==2:
                    raise
            time.sleep(1+i)
    return resilient


def lifecycle(ci,work,review,tf,log,read,simulation=None):
    class CheckedIO(ci.life.TerraformIO):
        def apply(self,d,kind):
            if kind=='base':
                h=review['plans'][d.name]['plan_sha256']
            else:
                file='phase-b-review.json' if kind=='reference' else 'destroy-reviewed.json'
                h=decode((d/file).read_bytes())['sha256']
            need(digest(self.tf)==TERRAFORM and digest(d/(kind+'.tfplan'))==h,'apply_digest')
            for rel,sha in review['files'].items():
                if rel.startswith(d.name+'/') and not rel.endswith('/base.tfplan'):
                    need(digest(work/rel)==sha,'deployment_artifact_changed')
            return super().apply(d,kind)

    class CheckedLifecycle(ci.RegionalLifecycle):
        def config(self,r):
            directory=self.work/r
            need(not any(p.name.endswith(('.tfvars','.tfvars.json')) for p in directory.iterdir()),
                 'unreviewed_variables')
            return super().config(r)

        def destroy(self,r):
            # Capture all identifiable state resources before their tags or state can disappear.
            d=self.work/r
            self.config(r)
            if self.io.state(d):
                mod=self.io.state_values(d)['values']['root_module']
                mapping={'aws_instance':'instances','aws_vpc':'Vpcs','aws_subnet':'Subnets',
                         'aws_security_group':'SecurityGroups'}
                path=d/'observed-ids.json'
                ids=decode(path.read_bytes()) if path.exists() else {}
                for x in mod['resources']:
                    k=mapping.get(x['type'])
                    if k and x['values'].get('id'):
                        ids[k]=sorted(set(ids.get(k,[]))|{x['values']['id']})
                ci.write_json(path,ids)
            return super().destroy(r)
    io_impl=CheckedIO(tf) if simulation is None else simulation
    if simulation is None:
        need(review['source']=='aws_review','simulation_forbidden')
    return CheckedLifecycle(work,review,io_impl,read,log)


def check_nodes(ci,nodes,review,read):
    regions=REGIONS[review['mode']]
    need(len(nodes)==len(regions)*2 and {(n['region'],n['role']) for n in nodes}==
         {(r,k) for r in regions for k in ('probe','reference')},'node_set')
    ips={x['public_ip']+'/32' for x in nodes if x['role']=='probe'}
    def one(n):
        r=n['region']
        ci.life.verify_node(n,review['campaign'],review['pre'][r],read)
        sg=n['security_group_id']
        rules=read(r,'ec2','describe-security-group-rules','--filters','Name=group-id,Values='+sg)['SecurityGroupRules']
        ingress=[x for x in rules if not x['IsEgress']]
        actual={(x['IpProtocol'],x['FromPort'],x['ToPort'],x['CidrIpv4']) for x in ingress}
        wanted={('tcp',22,22,review['cidr'])}
        if n['role']=='reference':
            wanted|={('tcp',443,443,ip) for ip in ips}
        need(actual==wanted and len(ingress)==len(actual),'live_ingress')
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(one,nodes))


def prepare_hosts(work,nodes,deadline,read,journal,binary,stage):
    import regional_transport as rt
    path,tar_hash=bundle(work,binary,stage)
    entry='agent.py'
    class Hosts(rt.HostPreparation):
        def prepare_one(self,n):
            end=min(self.deadline,time.monotonic()+600)
            def auth(left):
                with self.auth_slots:
                    need(time.monotonic()<end,'host_deadline')
                    return rt.authenticate_once(n,read,timeout=min(left,10))
            line=rt.bounded('authenticate',n,end,90,auth,self.journal)
            self.pin(n,line)
            def check(left):
                sample=rt.pilot.readiness_sample(self.work,n,timeout=min(35,left))
                if sample['failed_checks']:
                    raise rt.Fault('readiness','host_not_ready',retryable=True)
                return sample
            info=rt.bounded('readiness',n,end,60,check,self.journal)
            def ssh(cmd,secs):
                return self.ssh(n,cmd,min(secs,max(0,self.deadline-time.monotonic())))
            # Keep the short-lived IMDSv2 token inside one process.
            metadata="""import urllib.request as u
client=u.build_opener(u.ProxyHandler({}))
base='http://169.254.169.254/latest/'
t=client.open(u.Request(base+'api/token',headers={'X-aws-ec2-metadata-token-ttl-seconds':'30'},method='PUT'),timeout=3).read(2048)
print(client.open(u.Request(base+'meta-data/instance-id',headers={'X-aws-ec2-metadata-token':t.decode()}),timeout=3).read(80).decode())"""
            def verify_host(left):
                return ssh('systemctl is-active --quiet pocket-v2-absolute.timer && python3 -I -c '+
                            shlex.quote(metadata),min(20,left))
            output=rt.bounded('verify_host',n,end,3,verify_host,self.journal)
            need(output.strip()==n['instance_id'],'instance_changed')
            if n['role']=='probe':
                def upload(left):
                    ssh('umask 077 && mkdir -p -m 700 ~/pv2 && test ! -L ~/pv2',min(left,30))
                    rt.command(['scp','-C',*rt.transport.ssh_options(work),str(path),
                                'ec2-user@'+n['public_ip']+':pv2/'],min(300,end-time.monotonic()))
                    cmd=("cd ~/pv2 && echo '"+tar_hash+"  probe.tar' | sha256sum --check --quiet - && "
                         "tar -xf probe.tar && chmod 700 client && python3 -IB collection/controller/"+entry+" smoke "+stage)
                    before=time.time_ns()
                    smoke=decode(ssh(cmd,45))
                    need(smoke['ready'] is True and smoke['client']==CLIENT and smoke['stage']==stage and
                         before-NS//2<=smoke['now']<=time.time_ns()+NS//2,'stage_smoke')
                with self.upload_slots:
                    rt.bounded('staging',n,end,3,upload,self.journal)
            return dict(region=n['region'],node=n['instance_id'],pin=hashlib.sha256(line.encode()).hexdigest(),
                        role=n['role'],clock_bound=info['chrony_bound_s'],uptime=info['uptime_s'])
    records,failures=Hosts(work,nodes,deadline,read,journal,binary).prepare()
    save(work/'hosts.json',dict(records=records,failures=failures))
    need(not failures and len(records)==len(nodes),'host_preparation')


def verify_pins(work,nodes):
    reports=decode((work/'hosts.json').read_bytes())
    by_id={x['node']:x for x in reports['records']}
    need(not reports['failures'] and len(by_id)==len(nodes)==len(reports['records']),'pin_receipts')
    lines=[]
    for n in nodes:
        entry=decode((work/n['region']/(n['role']+'-pin.json')).read_bytes())
        line=entry['line']
        r=by_id[n['instance_id']]
        need(entry['instance_id']==n['instance_id'] and (r['role'],r['region'])==(n['role'],n['region'])
             and re.fullmatch(re.escape(n['public_ip'])+r' ssh-ed25519 [a-zA-Z0-9+/]{68}',line)
             and hashlib.sha256(line.encode()).hexdigest()==r['pin'],'host_pin_changed')
        lines.append(line)
    kh=work/'known_hosts'
    need(not kh.is_symlink() and kh.read_text()==''.join(x+'\n' for x in sorted(lines)),'known_hosts_changed')
