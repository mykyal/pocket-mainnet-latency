import datetime as dt, hashlib, ipaddress, json, math, os, re, resource, socket, subprocess, sys, tempfile, time
from collections import Counter
from pathlib import Path
import discover
import measurement_contract as mc
from launch import CONTROL
from launch import need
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
