"""Remote MainNet pilot/global collector. Live invocation takes one JSON job through SSH stdin.
Private key is never stored or included in output. No AWS credentials required.
"""
import datetime as dt, hashlib, ipaddress, json, math, os, re, resource, socket, subprocess, sys, tempfile, time
from collections import Counter
from pathlib import Path
import discover
import measurement_contract as mc
from launch import CLIENT_SHA, CONTROL
from pilot_bridge import need
HERE=Path(__file__).resolve().parent
MAX_LATE=.10
MAX_CLOCK_ERROR=.05
STATUS_MAX_ATTEMPTS=3
STATUS_ATTEMPT_SECONDS=2.0
STATUS_PROCESS_MARGIN=.15
STATUS_MIN_REQUEST=.20
STATUS_CLOCK_RESERVE=.75
STATUS_LAUNCH_MARGIN=.10
# curl exit codes for transient DNS/connect/transfer/timeout failures only.
TRANSIENT_CURL_CODES={5,6,7,18,28,52,55,56,92}
TRANSIENT_HTTP_CODES={408,429,500,502,503,504}
PHASES=['chain','block_before','known_before','warmup','primary','primary','repeat','primary','primary','primary','primary','repeat','primary','primary','known_after','block_after']

def validate_job(j):
    need(j['schema_version']==1 and j['service']=='eth' and j['client_sha256']==CLIENT_SHA,'Job schema or client mismatch')
    n=len(j['regions']); need(n in (3,31),'Unsupported region count')
    need(re.fullmatch(r'[a-zA-Z0-9-]{1,100}',j['campaign']) and type(j['window']) is int and 1<=j['window']<=(2 if n==3 else 6),'Campaign/window')
    need(len(set(j['regions']))==n and j['region'] in j['regions'] and all(re.fullmatch(r'[a-z]{2}(?:-[a-z]+)+-[0-9]+',r) for r in j['regions']),'Regions')
    need(discover.ADDRESS_RE.fullmatch(j['application']),'Application')
    s=j['session']; need(re.fullmatch('[0-9a-f]{64}',s['session_id']) and s['session_end']-s['session_start']==19,'Session')
    b=mc.block_metadata(j['block']); need(j['known_account']==CONTROL and mc.QUANTITY.fullmatch(j['known_balance']) and int(j['known_balance'],16)>0,'Known-account control')
    need(j['preferred_age'] in (24,48) and all(math.isfinite(j[x]) for x in ('start','deadline')) and j['preferred_age']-1 <= (j['start']-int(b['timestamp'],16))/3600 and (j['deadline']-int(b['timestamp'],16))/3600<=j['preferred_age']+7,'Age/deadline')
    targets={t['hostname']:t for t in j['targets']}
    need(1<=len(targets)==len(j['targets'])<=3 and (n==3 or len(targets)==3),'Target count')
    for host,t in targets.items(): need(mc.urlkey(t['url'])==(host,443,'/') and discover.ADDRESS_RE.fullmatch(t['operator']),'Target')
    rows=j['rows']; need(len(rows)==16*len(targets) and j['deadline']>=j['start']+12*len(rows),'RPC count/deadline')
    ids=set(); seen=set()
    for i,r in enumerate(rows):
        need(r['slot']==i and r['offset_seconds']==12*i and r['window']==j['window'] and r['region']==j['region'] and r['hostname'] in targets,'Slot or identity')
        req=mc.bind_request(r['request_template'],b); need(req['id'] not in ids,'Duplicate request ID'); ids.add(req['id'])
        expected='eth_chainId' if r['phase']=='chain' else 'eth_getBlockByNumber' if r['phase'] in ('block_before','block_after') else 'eth_getBalance'
        need(req['method']==expected,'Phase/method mismatch')
        if r['phase'] in ('primary','warmup'):
            need(req['params'][0] not in seen and req['params'][0]!=CONTROL,'Duplicate primary/warmup'); seen.add(req['params'][0])
        if r['phase'] in ('known_before','known_after'): need(req['params'][0]==CONTROL,'Control address mismatch')
    for host in targets:
        rr=[r for r in rows if r['hostname']==host]; need([r['phase'] for r in rr]==PHASES,'Phase order')
        prim={r['pair']:r for r in rr if r['phase']=='primary'}; need(set(prim)==set(range(1,9)),'Primary pairs')
        rep=[r for r in rr if r['phase']=='repeat']; need([r['pair'] for r in rep]==[2,6] and all(r['request_template']['params']==prim[r['pair']]['request_template']['params'] for r in rep),'Repeat pairs')
    rr=j['rtt_rows']; need(len(rr)==10*n and Counter((r['destination'],r['sample']) for r in rr)==Counter((d,i) for d in j['regions'] for i in range(1,11)) and all(r['window']==j['window'] and r['region']==j['region'] for r in rr),'RTT schedule')
    return targets

def session_check(j,height):
    s=j['session']; need(s['session_start']<=height<=s['session_end']-5,'Session cutoff')

def run_rpc(j,pre_slot,send,emit,*,resilient=False):
    targets=validate_job(j); prior={}; count=0; blocked=set()
    for r in j['rows']:
        req=mc.bind_request(r['request_template'],j['block']); target=targets[r['hostname']]; slot=j['start']+r['offset_seconds']
        def skip(code, detail=None):
            row={'kind':'skipped',**r,'request_id':req['id'],'failure_code':code}
            if detail is not None:row['pre_slot_status']=detail
            emit(row)
        if resilient and r['hostname'] in blocked:
            skip('supplier_control_failed'); continue
        try:
            pre=pre_slot(slot,j)
            h,bound,actual=pre[:3]
            session_check(j,h)
            if count==0: need(j['session']['session_end']-h>=17,'Too few blocks at first slot')
            need(math.isfinite(bound) and 0<=bound<=MAX_CLOCK_ERROR and 0<=actual-slot<=MAX_LATE and actual+10<=j['deadline'],'Clock, missed slot or deadline')
        except ValueError as e:
            if not resilient: raise
            code=FAILURE_CODES.get(str(e))
            # Unknown errors and incorrect chain data are not ordinary missingness.
            if code not in {'chain_status_transport','chain_status_retry_deadline','clock_slot_deadline','clock_unsynchronised','invalid_clock_error','clock_query_failure','invalid_clock_tracking_format','clock_bound_exceeded','stale_chain_status','session_cutoff','too_few_blocks'}: raise
            skip(code,getattr(e,'status_diagnostic',None))
            if r['phase'] in ('chain','block_before','known_before'): blocked.add(r['hostname'])
            continue
        count+=1
        row={**r,'request':req,'scheduled_epoch':slot,'launch_epoch':actual,'clock_bound_s':bound,'pre_call_height':h,'expected_session':j['session']['session_id'],'actual_block_age_s':actual-int(j['block']['timestamp'],16),'accepted':False,'cache_status':'unknown','backend_contact':'unverified'}
        if len(pre)==4: row['pre_slot_status']=pre[3]
        # Emit the reservation before starting the one logical invocation.
        emit({'kind':'reserved','request_id':req['id'],'window':j['window'],'region':j['region']})
        try:
            stdout,stderr,rc,ns,launched=send(req,target,j,slot)
            row.update(launch_epoch=launched,actual_block_age_s=launched-int(j['block']['timestamp'],16))
            need(0<=launched-slot<=MAX_LATE,'Client launch missed slot')
            row.update(mc.validate(stdout,stderr,rc,req,target,j['session'],j['application'],j['block'],ns)); row['program_ns']=ns
            if row['accepted']:
                val=row['rpc_result']; pair=(r['hostname'],r['pair'])
                if r['phase'] in ('known_before','known_after') and val!=j['known_balance']: row.update(accepted=False,failure_reason='known_balance_mismatch')
                elif r['phase']=='primary': prior[pair]=val
                elif r['phase']=='repeat' and pair not in prior and resilient: row.update(accepted=False,failure_reason='repeat_primary_missing')
                elif r['phase']=='repeat' and prior.get(pair)!=val: row.update(accepted=False,failure_reason='repeat_balance_mismatch')
        except subprocess.TimeoutExpired: row.update(accepted=False,failure_reason='client_timeout' if resilient else 'client_execution_failure')
        except (OSError,subprocess.SubprocessError,ValueError): row.update(accepted=False,failure_reason='client_execution_failure')
        emit({'kind':'rpc',**row})
        if resilient and (row.get('observed_attempts',0)>1 or row.get('failure_reason')=='application_or_service'):
            raise ValueError('Paid request integrity violation')
        if not row['accepted']:
            if not resilient: need(False,'RPC failed; no retry')
            if r['phase'] in ('chain','block_before','known_before') or row.get('failure_reason') in ('operator_or_endpoint','session','application_or_service','chain_id','fixed_block_mismatch','known_balance_mismatch'):
                blocked.add(r['hostname'])
    return len(j['rows']) if resilient else count

def sleep_until(t,mono_deadline=None):
    while time.time()<t:
        if mono_deadline is not None:need(time.monotonic()<mono_deadline,'Clock, missed slot or deadline')
        time.sleep(max(0,min(.2,t-time.time(),(mono_deadline-time.monotonic()) if mono_deadline is not None else .2)))

def clock_bound(timeout=2):
    p=subprocess.run(['chronyc','-n','tracking'],capture_output=True,text=True,timeout=timeout,check=True,env=discover.public_env())
    d={k.strip():v.strip() for line in p.stdout.splitlines() if ':' in line for k,v in [line.split(':',1)]}
    need(d.get('Leap status')=='Normal' and 1<=int(d['Stratum'])<=15,'Clock unsynchronised')
    def val(k): return float(d[k].split()[0])
    dispersion=val('Root dispersion');delay=val('Root delay')
    need(math.isfinite(dispersion) and dispersion>=0 and math.isfinite(delay),'Invalid clock error')
    error=abs(val('System time'))+dispersion+max(0,delay)/2
    need(math.isfinite(error) and error>=0,'Invalid clock error'); return error

def parse_chain_timestamp(value):
    # CometBFT emits UTC RFC3339 timestamps, potentially with nanoseconds.
    # Python 3.9 fromisoformat only accepts certain fractional widths.
    need(isinstance(value,str),'Invalid chain timestamp')
    m=re.fullmatch(r'([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.([0-9]{1,9}))?(?:Z|\+00:00)',value)
    need(m is not None,'Invalid chain timestamp')
    try:
        stamp=dt.datetime.fromisoformat(m[1]+'.'+(m[2] or '').ljust(6,'0')[:6]+'+00:00').timestamp()
    except (ValueError,OverflowError):
        raise ValueError('Invalid chain timestamp') from None
    return stamp

class ChainTransportError(ValueError):
    def __init__(self, code, retryable):
        super().__init__('Chain status transport failure')
        self.code=code; self.retryable=retryable


def read_chain_sample(timeout=3):
    # A single public, read-only HTTP request. Never retry internally in curl.
    try:
        p=subprocess.run(['curl','-q','-fsS','--max-time',f'{timeout:.3f}','--write-out','\n%{http_code}',discover.RPC],capture_output=True,timeout=timeout+STATUS_PROCESS_MARGIN,env=discover.public_env())
    except subprocess.TimeoutExpired:
        raise ChainTransportError('process_timeout',True) from None
    except (OSError,subprocess.SubprocessError):
        raise ChainTransportError('process_failure',False) from None
    body,sep,raw_code=p.stdout.rpartition(b'\n')
    http=int(raw_code) if sep and re.fullmatch(rb'[0-9]{3}',raw_code) else 0
    if p.returncode:
        if p.returncode==22 and http in TRANSIENT_HTTP_CODES:
            raise ChainTransportError('http_'+str(http),True)
        if p.returncode in TRANSIENT_CURL_CODES:
            raise ChainTransportError('curl_'+str(p.returncode),True)
        raise ChainTransportError('nonretryable_transport',False)
    if not 200<=http<300:
        raise ChainTransportError('invalid_http_response',False)
    try:
        s=json.loads(body)['result']
        network=s['node_info']['network']; info=s['sync_info']; syncing=info['catching_up']
        h=int(info['latest_block_height']); raw=info['latest_block_time']
    except (ValueError,KeyError,TypeError,AttributeError,OverflowError):
        raise ValueError('Invalid chain status schema') from None
    need(network=='pocket' and syncing is False,'Wrong chain or syncing')
    need(h>0,'Invalid chain status schema')
    stamp=parse_chain_timestamp(raw)
    age=time.time()-stamp
    need(-5<=age<=180,'Stale or future chain status')
    return {'height':h,'chain_age_s':age,'timestamp_fraction_digits':len(raw.split('.')[1].split('Z')[0].split('+')[0]) if '.' in raw else 0}

def status_with_retry(deadline,wall_deadline,seed=''):
    """Bound retries by both clocks; never retry invalid successful status data."""
    start=time.monotonic(); attempts=0; errors=[]
    def remaining():return min(deadline-time.monotonic(),wall_deadline-time.time())
    def diagnostics():return {'attempts':attempts,'transport_failures':list(errors),'elapsed_s':max(0,time.monotonic()-start)}
    try:
        while attempts<STATUS_MAX_ATTEMPTS:
            timeout=min(STATUS_ATTEMPT_SECONDS,remaining()-STATUS_PROCESS_MARGIN)
            if timeout<STATUS_MIN_REQUEST:
                raise ValueError('Chain status retry deadline')
            attempts+=1
            try:
                sample=read_chain_sample(timeout)
            except ChainTransportError as e:
                errors.append(e.code)
                if not e.retryable or attempts==STATUS_MAX_ATTEMPTS:raise
                # Small deterministic region-specific spread, avoiding a retry herd.
                jitter=.05+.15*hashlib.sha256(f'{seed}:{attempts}'.encode()).digest()[0]/255
                if remaining()<jitter+STATUS_MIN_REQUEST+STATUS_PROCESS_MARGIN:
                    raise ValueError('Chain status retry deadline') from None
                time.sleep(jitter)
                continue
            need(remaining()>=0,'Chain status retry deadline')
            return sample,diagnostics()
        raise ValueError('Chain status retry deadline')
    except ValueError as e:
        e.status_diagnostic=diagnostics()
        raise


def checked_clock_bound(timeout=2):
    try:
        return clock_bound(timeout)
    except (OSError,subprocess.SubprocessError):
        raise ValueError('Clock query failure') from None
    except (ValueError,KeyError,TypeError,IndexError) as e:
        if type(e) is ValueError and str(e) in ('Clock unsynchronised','Invalid clock error'):
            raise
        raise ValueError('Invalid clock tracking format') from None

def readiness_probe():
    # No job, no key, no paid relay; same status/clock path as actual worker.
    report={'python_version':'.'.join(map(str,sys.version_info[:3])),'ready':False}
    try:
        sample,diagnostic=status_with_retry(time.monotonic()+5.25,time.time()+5.25,socket.gethostname())
        report.update(sample,pre_slot_status=diagnostic)
        bound=checked_clock_bound()
        report['clock_bound_s']=bound
        need(0<=bound<=MAX_CLOCK_ERROR,'Clock bound exceeded')
        report['ready']=True
    except Exception as e:
        failure=fatal_record(e)
        report.update(error_type=type(e).__name__,failure_code=failure['failure_code'])
        if 'pre_slot_status' in failure:report['pre_slot_status']=failure['pre_slot_status']
    return report

def live_slot(slot,j):
    global STAGE
    STAGE='pre_slot_wait'; sleep_until(slot-6)
    slot_mono=time.monotonic()+slot-time.time()
    STAGE='pre_slot_chain_status'; sample,diagnostic=status_with_retry(slot_mono-STATUS_CLOCK_RESERVE,slot-STATUS_CLOCK_RESERVE,j['region']); h=sample['height']
    STAGE='pre_slot_session'; session_check(j,h)
    STAGE='pre_slot_clock'; remaining=min(slot_mono-time.monotonic(),slot-time.time())-STATUS_LAUNCH_MARGIN
    need(remaining>0,'Clock, missed slot or deadline')
    bound=checked_clock_bound(min(2,remaining))
    STAGE='pre_slot_timing'; need(time.time()<=slot and time.monotonic()<=slot_mono,'Clock, missed slot or deadline')
    sleep_until(slot,slot_mono+MAX_LATE); need(time.monotonic()<=slot_mono+MAX_LATE,'Clock, missed slot or deadline')
    return h,bound,time.time(),diagnostic

def send_live(req,target,j,key,slot):
    config={'network':'main','app':{'private_key_hex':'','service_id':'eth','suppliers':{'allow':[target['operator']],'allow_hosts':[target['hostname']]}},'listeners':[{'addr':'127.0.0.1:8545','service_id':'eth','rpc_type':'json_rpc'}]}
    with tempfile.TemporaryDirectory(prefix='pocket-pilot-') as tmp:
        p=Path(tmp)/'config.yaml'; p.write_text(json.dumps(config))
        argv=[str(HERE/'pocket-ap-mainnet'),'call','--config',str(p),'--network','main','--service','eth','--rpc-type','json_rpc','--timeout','8s','-v','-d','-']
        env=discover.public_env(); env.update(POCKET_APP_PRIVATE_KEY=key,POCKET_AP_RESEARCH_TIMING='1')
        launched=time.time(); need(0<=launched-slot<=MAX_LATE and launched+10<=j['deadline'],'Client launch missed slot or deadline')
        t=time.perf_counter_ns()
        try: proc=subprocess.run(argv,input=json.dumps(req).encode(),capture_output=True,env=env,timeout=10)
        finally: env.clear()
        return proc.stdout,proc.stderr,proc.returncode,time.perf_counter_ns()-t,launched

def run_rtt(j,refs,deadline,connect,emit,now=time.time,*,resilient=False):
    validate_job(j); need(set(refs)==set(j['regions']) and all(ipaddress.IPv4Address(x).is_global for x in refs.values()),'Invalid reference IPs')
    for r in j['rtt_rows']:
        if resilient and now()+4>deadline:
            emit({'kind':'skipped',**r,'failure_code':'rtt_deadline'}); continue
        need(now()+4<=deadline,'RTT deadline')
        started=now()
        try: ms=connect(refs[r['destination']])
        except OSError:
            if not resilient: raise
            ms=None
        ok=isinstance(ms,(float,int)) and math.isfinite(ms) and ms>0
        ended=now()
        ok=ok and started<=ended<=deadline
        emit({'kind':'rtt',**r,'rtt_ms':ms if ok else None,'accepted':ok,'started_epoch':started,'ended_epoch':ended,'destination_ip':refs[r['destination']]})
        if not resilient: need(ok,'RTT failed; no retry')
    return len(j['rtt_rows'])

def connect_live(ip):
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as s:
        s.settimeout(3); t=time.perf_counter_ns()
        try: s.connect((ip,443)); return (time.perf_counter_ns()-t)/1e6
        except OSError: return None

# Diagnostics contain only fixed labels; never exception text or input packets.
FAILURE_CODES = {
    'Paid request integrity violation':'paid_integrity',
    'Late worker launch':'late_worker_launch',
    'Application key mismatch':'application_key_mismatch',
    'Client checksum':'client_checksum',
    'Session cutoff':'session_cutoff',
    'Too few blocks at first slot':'too_few_blocks',
    'Clock, missed slot or deadline':'clock_slot_deadline',
    'Wrong chain or syncing':'wrong_chain_or_syncing',
    'Stale or future chain status':'stale_chain_status',
    'Clock unsynchronised':'clock_unsynchronised',
    'Invalid clock error':'invalid_clock_error',
    'RPC failed; no retry':'rpc_rejected',
    'RTT timing':'rtt_start_deadline',
    'RTT failed; no retry':'rtt_failed',
    'RTT deadline':'rtt_deadline',
    'Invalid chain timestamp':'invalid_chain_timestamp',
    'Chain status transport failure':'chain_status_transport',
    'Chain status retry deadline':'chain_status_retry_deadline',
    'Invalid chain status schema':'invalid_chain_status_schema',
    'Clock query failure':'clock_query_failure',
    'Invalid clock tracking format':'invalid_clock_tracking_format',
    'Clock bound exceeded':'clock_bound_exceeded',
}
STAGE='initialization'
STARTUP_SLACK_S=None
def fatal_record(e):
    code=FAILURE_CODES.get(str(e),'unspecified') if isinstance(e,ValueError) else 'unspecified'
    # Only allowlisted strings leave the worker.
    record={'kind':'fatal','error_type':type(e).__name__,'stage':STAGE,'failure_code':code}
    if hasattr(e,'status_diagnostic'): record['pre_slot_status']=e.status_diagnostic
    if STARTUP_SLACK_S is not None and math.isfinite(STARTUP_SLACK_S): record['startup_slack_s']=STARTUP_SLACK_S
    return record

def main():
    global STAGE, STARTUP_SLACK_S
    os.umask(0o077); resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    STAGE='job_input'; packet=json.loads(sys.stdin.readline(2_000_000)); j=packet['job']; STAGE='job_validation'; validate_job(j); mode=packet['mode']
    need(mode in ('rpc','rtt'),'Mode')
    resilient=packet.get('resilient',False); need(type(resilient) is bool and (not resilient or len(j['regions'])==31),'Invalid resilience mode')
    # Prevent duplicate invocation of the same phase on this temporary probe. No secret written.
    lock=HERE/f"{j['campaign']}-{j['window']}-{j['region']}-{mode}.reserved"
    def emit(x): print(json.dumps(x,allow_nan=False),flush=True)
    if mode=='rpc':
        STAGE='key_validation'; key=packet.pop('key'); need(discover.address_from_key(key)==j['application'],'Application key mismatch'); key=key.strip().removeprefix('0x').removeprefix('0X')
        STAGE='binary_validation'; need(hashlib.sha256((HERE/'pocket-ap-mainnet').read_bytes()).hexdigest()==CLIENT_SHA,'Client checksum')
        STAGE='startup_deadline'; STARTUP_SLACK_S=j['start']-6-time.time(); need(STARTUP_SLACK_S>0,'Late worker launch')
    else:
        STAGE='rtt_startup'; need('key' not in packet,'RTT does not require key')
        need(j['start']+12*len(j['rows'])<=packet['rtt_start']<=packet['rtt_deadline']<=j['deadline'] and time.time()<=packet['rtt_start'],'RTT timing')
    STAGE='phase_reservation'
    with lock.open('x') as f: f.write('reserved\n'); f.flush(); os.fsync(f.fileno())
    fd=os.open(HERE,os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)
    STAGE='rpc_execution' if mode=='rpc' else 'rtt_execution'
    if mode=='rpc': count=run_rpc(j,live_slot,lambda q,t,j,slot:send_live(q,t,j,key,slot),emit,resilient=resilient)
    else:
        sleep_until(packet['rtt_start']); count=run_rtt(j,packet['references'],packet['rtt_deadline'],connect_live,emit,resilient=resilient)
    emit({'kind':'end','mode':mode,'count':count,'complete':True,'window':j['window'],'region':j['region']})

if __name__=='__main__':
    try: main()
    except Exception as e:
        print(json.dumps(fatal_record(e)),flush=True); sys.exit(1)
