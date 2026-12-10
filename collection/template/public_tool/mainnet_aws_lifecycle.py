"""MainNet pilot AWS lifecycle helpers adapted from the tested Beta pilot."""
import base64, concurrent.futures as cf, hashlib, ipaddress, json, os, signal, subprocess, time, urllib.request
from pathlib import Path
HERE=Path(__file__).resolve().parent
ROOT=HERE.parent
PILOT=ROOT/'mainnet/04_aws_pilot'
TF=ROOT/'.tools/terraform'
import sys
sys.path.insert(0,str(PILOT))
from prepare_mainnet_pilot import ACCOUNT, PROJECT, REGIONS, summary, make_config
BASE_ENV={k:v for k,v in os.environ.items() if not k.startswith(('AWS_','TF_','POCKET_'))}
BASE_ENV.update(AWS_PAGER='',AWS_EC2_METADATA_DISABLED='true',TF_IN_AUTOMATION='1')
def say(*a):print(*a,flush=True)
def save(path,obj):path.write_text(json.dumps(obj,indent=2)+'\n')
def call(argv,timeout=60,**kw):
    kw.setdefault("env",BASE_ENV)
    p=subprocess.run([str(x) for x in argv],timeout=timeout,text=True,**kw)
    if p.returncode:raise RuntimeError(f'{Path(str(argv[0])).name} exited {p.returncode}')
    return p.stdout

def aws(region,*args):
    return json.loads(call(['aws',*args,'--profile','default','--region',region,'--output','json','--no-cli-pager','--cli-connect-timeout','5','--cli-read-timeout','20'],env=BASE_ENV,capture_output=True,timeout=60))

def creds():
    assert aws('eu-north-1','sts','get-caller-identity')['Account']==ACCOUNT
    c=json.loads(call(['aws','configure','export-credentials','--profile','default','--format','process'],env=BASE_ENV,capture_output=True))
    assert all(c.get(k) for k in ('AccessKeyId','SecretAccessKey','SessionToken'))
    env=dict(BASE_ENV,AWS_ACCESS_KEY_ID=c['AccessKeyId'],AWS_SECRET_ACCESS_KEY=c['SecretAccessKey'],AWS_SESSION_TOKEN=c['SessionToken'])
    assert json.loads(call(['aws','sts','get-caller-identity','--region','eu-north-1','--output','json'],env=env,capture_output=True))['Account']==ACCOUNT
    return env

def tf(work,*args,timeout=600,capture=False):
    env=creds()
    try:
        p=subprocess.Popen([str(TF),*args],cwd=work,env=env,text=True,start_new_session=True,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE if capture else None,stderr=subprocess.PIPE if capture else None)
        try:
            stdout,stderr=p.communicate(timeout=timeout)
        except BaseException:
            # Give Terraform time to persist state after a graceful interruption.
            if p.poll() is None:
                os.killpg(p.pid,signal.SIGINT)
                try:p.communicate(timeout=90)
                except subprocess.TimeoutExpired:
                    os.killpg(p.pid,signal.SIGTERM)
                    try:p.communicate(timeout=15)
                    except subprocess.TimeoutExpired:os.killpg(p.pid,signal.SIGKILL);p.communicate()
            raise
        if p.returncode:raise RuntimeError('Terraform '+args[0]+' failed with exit '+str(p.returncode))
        return stdout
    finally:env.clear()

def inventory(campaign):
    out={}
    for region in REGIONS:
        f=['--filters','Name=tag:Project,Values='+PROJECT,'Name=tag:Campaign,Values='+campaign]
        out[region]={}
        a=aws(region,'ec2','describe-instances',*f)
        out[region]['instances']=[i['InstanceId'] for r in a['Reservations'] for i in r['Instances'] if i['State']['Name']!='terminated']
        for op,k,idkey in [('describe-volumes','Volumes','VolumeId'),('describe-vpcs','Vpcs','VpcId'),('describe-subnets','Subnets','SubnetId'),('describe-security-groups','SecurityGroups','GroupId'),('describe-internet-gateways','InternetGateways','InternetGatewayId'),('describe-route-tables','RouteTables','RouteTableId'),('describe-key-pairs','KeyPairs','KeyPairId'),('describe-network-interfaces','NetworkInterfaces','NetworkInterfaceId')]:
            out[region][k]=[i[idkey] for i in aws(region,'ec2',op,*f).get(k,[])]
    return out

def empty(inv):return all(not ids for r in inv.values() for ids in r.values())

def cleanup(work,out,campaign):
    say('CLEANUP: removing only this campaign Terraform state.')
    result={'verified':False,'campaign':campaign,'checks':[]}
    try:
        # The private configuration is checked against the original generator before any destroy.
        check_config(work,campaign,check_ip=False)
        state=tf(work,'state','list',capture=True,timeout=60).splitlines() if (work/'terraform.tfstate').exists() else []
        config=json.loads((work/'main.tf.json').read_text())
        allowed={typ+'.'+name for typ,rs in config['resource'].items() for name in rs}
        if not set(state)<=allowed:raise RuntimeError('Unexpected state resources; manual review required')
        if state:
            try:tf(work,'destroy','-auto-approve','-input=false','-no-color',timeout=720)
            except Exception as exc:result['destroy_error_type']=type(exc).__name__
        # Do not claim success when there are untracked resources or failed inventory requests.
        state_after=tf(work,'state','list',capture=True,timeout=60).splitlines() if (work/'terraform.tfstate').exists() else []
        for i in range(2):
            result['checks'].append(inventory(campaign))
            if i==0:time.sleep(10)
        result['verified']=not state_after and all(empty(x) for x in result['checks']) and 'destroy_error_type' not in result
        result['remaining_state_addresses']=state_after
    except BaseException as e:
        result['error_type']=type(e).__name__; say('Cleanup not verified:',type(e).__name__)
    save(out/'cleanup.json',result)
    say('Cleanup verified:',result['verified'])
    return result['verified']

def check_config(work,campaign,check_ip=True):
    if any(p.name!='main.tf.json' for p in work.iterdir() if p.name.endswith(('.tf','.tf.json'))):raise RuntimeError('Unexpected Terraform configuration files')
    actual=json.loads((work/'main.tf.json').read_text()); pre_path=work/'preflight_snapshot.json'
    pre=json.loads((pre_path).read_text())
    cidr=actual['resource']['aws_vpc_security_group_ingress_rule']['eu_west_2_probe_ssh']['cidr_ipv4']
    assert ipaddress.ip_network(cidr).version==4
    expected=make_config(pre,campaign,(work/'controller_ssh.pub').read_text().strip(),cidr)
    if actual!=expected:raise RuntimeError('Private Terraform config differs from reviewed generator')
    if check_ip:
        with urllib.request.urlopen('https://checkip.amazonaws.com',timeout=15) as f: ip=f.read(100).decode().strip()
        if str(ipaddress.IPv4Address(ip))+'/32'!=cidr:raise RuntimeError('Controller IP changed; regenerate plan before launch')
    return actual

def ssh_base(work):
    from global_mainnet_transport import ssh_options
    return ssh_options(work)

def ssh(work,host,command,timeout=60):return call(['ssh',*ssh_base(work),'ec2-user@'+host,command],timeout=timeout,capture_output=True)

def authenticate_host(node,deadline):
    # Compare ssh-keyscan output with the authenticated EC2 console fingerprint before trust.
    ip=node['public_ip']; instance=node['instance_id']; region=node['region']
    while time.monotonic()<deadline:
        try:
            console=aws(region,'ec2','get-console-output','--instance-id',instance,'--latest').get('Output') or ''
            if 'BEGIN SSH HOST KEY FINGERPRINTS' not in console:
                try:console=base64.b64decode(console,validate=True).decode(errors='replace')
                except Exception:pass
            if 'BEGIN SSH HOST KEY FINGERPRINTS' not in console:raise ValueError('console not ready')
            block=console.split('BEGIN SSH HOST KEY FINGERPRINTS',1)[1].split('END SSH HOST KEY FINGERPRINTS',1)[0]
            scanned=call(['ssh-keyscan','-T','5','-t','ed25519',ip],capture_output=True,timeout=10)
            for line in scanned.splitlines():
                if line.startswith(ip+' ssh-ed25519 '):
                    fp='SHA256:'+base64.b64encode(hashlib.sha256(base64.b64decode(line.split()[2],validate=True)).digest()).decode().rstrip('=')
                    if fp in block:return line
        except Exception:pass
        time.sleep(5)
    raise RuntimeError('Could not verify EC2 console SSH fingerprint')

def parallel(fn,items):
    with cf.ThreadPoolExecutor(max_workers=6) as ex:return list(ex.map(fn,items))

# Readiness diagnostics are collected BEFORE staging software or sending the application key.
# Never include raw remote stdout/stderr in exported results.
READINESS_COMMAND = r"""python3 - <<'POCKET_READY'
import json, subprocess, time, math, shutil, socket

def run(args):
    try:
        p=subprocess.run(args,capture_output=True,text=True,timeout=4)
        return p.returncode,p.stdout.strip()
    except (OSError,subprocess.SubprocessError): return -1,''

def active(unit):return run(['systemctl','is-active','--quiet',unit])[0]==0
r={'expiry_timer_active':active('pocket-pilot-expiry.timer'),
   'ntp_flag':run(['timedatectl','show','-p','NTPSynchronized','--value'])[1]=='yes',
   'python3_available':bool(shutil.which('python3')),
   'openssl_available':bool(shutil.which('openssl')),
   'curl_available':bool(shutil.which('curl')),
   'chronyc_available':bool(shutil.which('chronyc')),
   'reference_service_active':active('pocket-reference.service'),
   'reference_tcp_local':False,'chrony_bound_s':None,'chrony_normal':False,
   'cloud_init_status':'unknown'}
rc,out=run(['cloud-init','status'])
for label in ('done','running','error','disabled','not run'):
    if out=='status: '+label:r['cloud_init_status']=label
try:
    with socket.create_connection(('127.0.0.1',443),timeout=1):r['reference_tcp_local']=True
except OSError:pass
rc,out=run(['chronyc','-n','tracking'])
try:
    d={k.strip():v.strip() for line in out.splitlines() if ':' in line for k,v in [line.split(':',1)]}
    r['chrony_normal']=rc==0 and d.get('Leap status')=='Normal' and int(d['Stratum'])>=1
    def val(k):return float(d[k].split()[0])
    bound=abs(val('System time'))+val('Root dispersion')+max(0,val('Root delay'))/2
    if math.isfinite(bound) and bound>=0:r['chrony_bound_s']=bound
except (ValueError,KeyError,IndexError):pass
r['uptime_s']=float(open('/proc/uptime').read().split()[0]);r['remote_epoch']=time.time()
print(json.dumps(r,allow_nan=False))
POCKET_READY
"""

def readiness_failures(r,role):
    required=['expiry_timer_active','python3_available','chronyc_available','chrony_normal']
    if role=='probe':required+=['openssl_available','curl_available']
    failed=[k for k in required if r.get(k) is not True]
    bound=r.get('chrony_bound_s')
    if not isinstance(bound,(int,float)) or not 0<=bound<=.05:failed.append('chrony_bound_s')
    if role=='reference':
        failed.extend(k for k in ('reference_service_active','reference_tcp_local') if r.get(k) is not True)
    if not 0<=r.get('uptime_s',float('inf'))<240*60:failed.append('uptime_s')
    if not r.get('controller_clock_consistent'):failed.append('controller_clock_consistent')
    if r.get('cloud_init_status')!='done':failed.append('cloud_init_status')
    return failed

def readiness_sample(work,node,timeout=35):
    t=time.time()
    try:
        p=subprocess.run(['ssh',*ssh_base(work),'ec2-user@'+node['public_ip'],READINESS_COMMAND],env=BASE_ENV,capture_output=True,text=True,timeout=timeout)
    except subprocess.TimeoutExpired:return {'failed_checks':['ssh_timeout']}
    except OSError:return {'failed_checks':['ssh_process_error']}
    end=time.time()
    if p.returncode:
        # Classify only known failure categories. Never expose arbitrary remote messages.
        err=p.stderr.lower(); reason='ssh_or_remote_command_failed'
        for fragment,label in [('permission denied','ssh_permission_denied'),('host key verification failed','ssh_host_key_failed'),('remote host identification has changed','ssh_host_key_changed'),('connection timed out','ssh_connection_timeout'),('connection refused','ssh_connection_refused'),('python3: command not found','remote_python_missing')]:
            if fragment in err:reason=label;break
        return {'failed_checks':[reason],'exit_code':p.returncode}
    try:
        import math
        r=json.loads(p.stdout); remote=r.pop('remote_epoch')
        if type(remote) not in (int,float) or not all(math.isfinite(x) for x in (remote,t,end)) or end<t:
            raise ValueError('Invalid clock sample')
        # Remote timestamp was generated during the SSH round trip. These
        # bounds include command execution and network delay; they are not NTP.
        clock={'remote_minus_controller_lower_s':remote-end,
               'remote_minus_controller_upper_s':remote-t,
               'ssh_elapsed_s':end-t}
        r['controller_clock_consistent']=t-1<=remote<=end+1
        # Allow only the known, typed diagnostic fields into the archive.
        bools=('expiry_timer_active','ntp_flag','python3_available','openssl_available','curl_available','chronyc_available','reference_service_active','reference_tcp_local','chrony_normal','controller_clock_consistent')
        if not all(type(r[k]) is bool for k in bools):raise ValueError('bad diagnostic shape')
        if r['cloud_init_status'] not in ('done','running','error','disabled','not run','unknown'):raise ValueError('bad status')
        import math
        for k in ('uptime_s','chrony_bound_s'):
            if k=='chrony_bound_s' and r[k] is None:continue
            if type(r[k]) not in (int,float) or not math.isfinite(r[k]):raise ValueError('bad diagnostic number')
        r={k:r[k] for k in (*bools,'cloud_init_status','uptime_s','chrony_bound_s')}
        r.update(clock)
        r['failed_checks']=readiness_failures(r,node['role']);return r
    except (TypeError,ValueError,KeyError,AttributeError,OverflowError):return {'failed_checks':['invalid_remote_diagnostics']}

def ready(work,node,deadline):
    # Return failure records instead of losing every node's diagnostic on the first exception.
    identity={'region':node['region'],'role':node['role']}; attempts=[]
    while time.monotonic()<deadline:
        r=readiness_sample(work,node); attempts.append(r)
        if not r['failed_checks']:
            say('READY',node['region'],node['role']);return {**identity,'ready':True,'attempts':attempts}
        if len(attempts)==1 or r['failed_checks']!=attempts[-2]['failed_checks']:
            say('NOT READY',node['region'],node['role'],','.join(r['failed_checks']))
        time.sleep(min(5,max(0,deadline-time.monotonic())))
    say('READINESS FAILED',node['region'],node['role'],','.join(attempts[-1]['failed_checks']) if attempts else 'deadline')
    return {**identity,'ready':False,'attempts':attempts}
