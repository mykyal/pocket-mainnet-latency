import os,subprocess,time,json,discover
BASE_ENV=discover.public_env()
def ssh_base(work):
    from global_mainnet_transport import ssh_options
    return ssh_options(work)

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
