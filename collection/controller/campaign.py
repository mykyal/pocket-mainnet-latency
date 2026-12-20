"""Single campaign, immutable historical anchor and independent regional probes."""
from collections import Counter
import datetime as dt
import subprocess
import time
import threading
from types import SimpleNamespace
from protocol import (ROUNDS,NS,STEP,CLIENT,RPC_SECONDS,RTT_SECONDS,NAMES,Log,save,digest,
                      encode,hash_obj,decode,need,discover,identify,job_for,validate_job,layout)
import coordinator as co
import streams
import infrastructure as infra
import evidence as ev

ROLLOVER=('Session rolled over; rerun discovery','Session changed during discovery; rerun')
MARGIN=(RPC_SECONDS+RTT_SECONDS+1)*NS

class Expired(Exception):
    pass


def height(checks,w,phase):
    """Restart only a failed public read. Qualification reservations happen afterwards."""
    import mainnet_worker as worker
    for i in range(4):
        try:
            return checks.height(w,phase)
        except worker.ChainTransportError as exc:
            if not exc.retryable:
                raise
        except co.StatusProblem as exc:
            if exc.code not in ('status_stale_block','status_syncing'):
                raise
        except ValueError as exc:
            if str(exc) not in ('controller_status_deadline','controller_status_expired'):
                raise
        if checks.gate.stop.wait(1+i):
            raise ValueError('cancelled')
    raise TimeoutError('public_read_unavailable')


def snapshot(app):
    def query(args):
        p=subprocess.run(args,capture_output=True,env=discover.public_env(),timeout=40,stdin=subprocess.DEVNULL)
        if p.returncode:
            raise TimeoutError('public_discovery_failed')
        return decode(p.stdout)
    return discover.discover(app,q=query)


def disposition(w,s,targets,h):
    if h>s['session_end']:
        return 'rolled'
    if w>=0 and h>s['session_start']+1:
        return 'late'
    if not targets or (w<=0 and len(targets)!=4):
        return 'absent'
    return 'selected'


def check_capture(snap,when):
    capture=dt.datetime.fromisoformat(snap['captured_utc'])
    need(capture.tzinfo and capture.timestamp()<=when/NS+.5,'capture_time')


def choose(checks,app,prior,previous,w,log=None,guard=None):
    reserve=MARGIN if w>=0 else 0
    deadline=time.monotonic_ns()+checks.hard_ns-time.time_ns()-reserve
    high=0
    showed=-1e6
    checked=False
    attempts=0
    phase='prelaunch' if w<0 else 'session_poll'
    label='availability' if w<0 else 'qualification' if w==0 else 'round '+str(w)
    def left():
        return min(deadline-time.monotonic_ns(),checks.hard_ns-time.time_ns()-reserve)
    def pause(sec):
        need(not checks.gate.stop.wait(max(0,min(sec,left()/NS))),'cancelled')
    while left()>NS:
        need(not checks.gate.stop.is_set(),'cancelled')
        try:
            h=height(checks,w,phase)
            need(h>=high,'public_height_regression')
            high=h
            blocks=max(0,previous['session_end']+1-h) if previous else 0
            if time.monotonic()-showed>=180:
                print('WAIT |',label,'| blocks to next session',blocks,'| no paid request while waiting',flush=True)
                showed=time.monotonic()
            # Do expensive checks BEFORE collecting the binding. Use time spent waiting for a boundary.
            if guard and not checked and blocks<=3:
                began=time.monotonic()
                guard()
                checked=True
                print('Host and price checks |',round(time.monotonic()-began,3),'s | refreshing inventory',flush=True)
                continue
            if blocks:
                pause(5 if blocks<=2 else 25)
                continue
            snap=snapshot(app)
            observed=time.time_ns()
            s,t,missing=identify(snap,app,prior)
            check_capture(snap,observed)
            if previous:
                need(s['session_start']>previous['session_end'] and s['session_id']!=previous['session_id'],'session_regression')
            if snap['final_observed_height']<high:
                pause(2)
                continue
            h=height(checks,w,'session_confirmation' if w>=0 else 'prelaunch')
            mark=checks.last
            if h<snap['final_observed_height']:
                # A lagging public node cannot grant authority. Refresh the inventory.
                pause(3)
                continue
        except (subprocess.TimeoutExpired,TimeoutError) as error:
            attempts+=1
            if attempts>=6:
                raise ValueError('public_reads_exhausted') from error
            print('Temporary public query failure | refreshing | no permit',flush=True)
            pause(min(20,3*attempts))
            continue
        except ValueError as exc:
            if str(exc) not in ROLLOVER:
                raise
            pause(2)
            continue
        if left()<=NS:
            break
        attempts=0
        decision=disposition(w,s,t,h)
        entry=dict(window=w,decision=decision,snapshot=snap,observed_ns=observed,confirmation=mark,missing=missing)
        if log is not None:
            log.append(entry)
        if decision=='selected':
            print('SESSION |',label,'|',len(t),'suppliers | block',h-s['session_start']+1,
                  '| missing',', '.join(missing) or 'none',flush=True)
            return bind(entry,prior,app)
        print('SESSION |',decision,'|',', '.join(missing) or 'no grants','| waiting',flush=True)
        previous=s
        high=h
        checked=False
    raise Expired('collection_time_elapsed')


def preparation(app,expiry=None,prior=None):
    until=time.time_ns()+2700*NS
    if expiry:
        until=min(until,expiry*NS)
    checks=co.ChainChecks(None,SimpleNamespace(stop=threading.Event()),until)
    try:
        return choose(checks,app,prior,None,-1)
    except Expired:
        raise ValueError('availability_wait_expired') from None
    finally:
        checks.close()


def bind(entry,prior,app):
    snap=entry['snapshot']
    s,t,gaps=identify(snap,app,prior)
    mark=entry['confirmation']
    return dict(snapshot=snap,session=s,targets=t,missing=gaps,prior=prior,observed_ns=entry['observed_ns'],
                height=mark['height'],confirmed_ns=mark['finished_ns'],selection=hash_obj(entry))


def decisions(root,m,count,allow_tail=False):
    """Recheck every selected or skipped session against the saved public observations."""
    statuses=list(ev.lines(root/'controller-status.jsonl'))
    confirmations=[a for a in statuses if a['phase']=='session_confirmation' and a['ok']]
    records=list(ev.lines(root/'selection.jsonl'))
    prev=None
    seen=set()
    prior=m['prior']
    selected=[]
    i=0
    for row in records:
        w=len(selected)
        if allow_tail and w>count:
            break
        snap=row['snapshot']
        mark=row['confirmation']
        observed=row['observed_ns']
        need(row['window']==w and type(w) is int and w<=count,'selection_order')
        s,t,gaps=identify(snap,m['app'],prior)
        check_capture(snap,observed)
        while i<len(confirmations) and confirmations[i]['finished_ns']<observed:
            i+=1
        need(i<len(confirmations),'no_confirmation')
        ev.same(mark,confirmations[i],'confirmation_changed')
        i+=1
        h=mark['height']
        need(mark['ok'] is True and mark['window']==w and mark['phase']=='session_confirmation' and
             observed<=mark['started_ns']<=mark['finished_ns']<=m['hard_ns'] and
             mark['finished_ns']-mark['started_ns']<=10*NS and -5000<=mark['block_age_ms']<=180000 and
             snap['final_observed_height']<=h and gaps==row['missing'],'confirmation')
        need(s['session_id'] not in seen and (not prev or s['session_start']>prev['session_end']),'repeated_session')
        prev=s
        seen.add(s['session_id'])
        outcome=disposition(w,s,t,h)
        need(row['decision']==outcome,'selection_decision')
        if outcome=='selected':
            selected.append(bind(row,prior,m['app']))
            prior=dict(prior,**t)
    need(len(selected)==count+1,'selected_rounds')
    if not allow_tail:
        need(i==len(confirmations),'extra_confirmation')
    ev.same(ev.load(root/'qualification.json'),selected[0],'qualification_binding')
    polls=[a for a in statuses if a['phase']=='pre_reservation' and a['ok']]
    runs=[a for a in ev.lines(root/'qualification.jsonl') if a['kind']=='reserved']
    need(len(polls)==len(runs)==12,'qualification_lease_count')
    high=selected[0]['height']
    for x,y in zip(polls,runs):
        need(x['height']==y['height'] and x['height']>=high and x['window']==0 and
             selected[0]['confirmed_ns']<=y['checked_ns']<=x['started_ns']<=x['finished_ns']<=y['checked_ns']+4*NS
             and -5000<=x['block_age_ms']<=180000,'qualification_status')
        high=x['height']
    return selected


def verified_round(root,job,grants):
    rows=[]
    refs=[]
    stops=[]
    exits=0
    w=job['window']
    for region in layout()['regions']:
        t=streams.Trace(job,region)
        path=root/f'{w}-{region}.jsonl'
        stop=ev.load(root/f'stream-{w}-{region}.json')
        tip='0'*64
        seq=0
        for x in ev.events(path):
            t.receive(x)
            tip=hash_obj([tip,x])
            seq+=1
        why=stop['reason']
        ev.same(stop,dict(t.terminal_record(why),sha256=digest(path),count=seq,tip=tip),'terminal_conflict')
        if why!='done':
            stops.append(dict(window=w,region=region,reason=why))
        exits+=len(t.exits)
        a,b=t.reconcile(grants,why)
        rows.extend(a)
        refs.extend(b)
    return rows,refs,stops,exits


def authority(root):
    grants={}
    for item in ev.lines(root/'global.jsonl'):
        key=item['group'],item['id']
        need(key not in grants and type(item['id']) is int and type(item['reserved_ns']) is int,'duplicate_authority')
        grants[key]=item
    return grants


def audit(root,count=ROUNDS,partial=False):
    need(type(count) is int and 1<=count<=ROUNDS,'round_count')
    m=ev.load(root/'meta.json')
    selected=decisions(root,m,count,partial)
    d=layout()
    grants=authority(root)
    if partial:
        grants={k:v for k,v in grants.items() if k[0]=='qualification' or k[1]<=count*1488}
    total=len(grants)
    prev,prior,block,balance=ev.anchor(root,m,grants)
    rows=[]
    refs=[]
    stops=[]
    exits=0
    expected=set()
    for w,b in enumerate(selected[1:],1):
        b.update(block=block,balance=balance)
        job=ev.load(root/f'window-{w}.json')
        ev.same(job,job_for(m,w,b,job['start_ns']),'job_changed')
        a,r,lost,e=verified_round(root,job,grants)
        ev.same(ev.load(root/f'round-{w}.json'),dict(window=w,warm=sum(x['eligible'] for x in a),
                tcp=sum(x['accepted'] for x in r),interruptions=lost,states=dict(Counter(x['state'] for x in a)),
                reported_exits=e,sha256=hash_obj([a,r])),'round_checkpoint')
        rows.extend(a)
        refs.extend(r)
        stops.extend(lost)
        exits+=e
        expected.update(f'{w}-{reg}.jsonl' for reg in d['regions'])
    if not partial:
        need({p.name for p in root.glob('[0-9]*-*.jsonl')}==expected and
             {p.name for p in root.glob('stream-*.json')}=={'stream-'+n[:-1] for n in expected}
             and {p.name for p in root.glob('window-*.json')}=={f'window-{w}.json' for w in range(1,count+1)},'unplanned_stream')
    states=Counter(x['state'] for x in rows)
    need(not grants and len(rows)==count*1488 and len(refs)==count*4805 and
         total==12+len(rows)-states['skipped']<=8940,'accounting')
    good=sum(x['accepted'] for x in refs)
    summary=dict(source=m['source'],rounds=count,verified=True,complete_schedule=count==ROUNDS,
             scope='warm',attempts=dict(states),issued=total,qualification=12,
             warm=sum(x['eligible'] for x in rows),primary_slots=count*744,
             reconnects=sum(x.get('actual')=='reconnect' for x in rows),
             reported_exits=exits,tcp=good,missing_tcp=len(refs)-good,interruptions=stops,
             missing_suppliers=[list(b['missing']) for b in selected[1:]])
    # The private archive contains the actual session IDs and timestamps.
    return dict(schema='warm-1',source=m['source'],rounds=count,records=rows,rtt=refs),summary


def execute(work,root,m,nodes,binary,key,gate,identity):
    checks=co.ChainChecks(root,gate,m['hard_ns'])
    log=co.Log(root/'selection.jsonl')
    prior=m['prior']
    probes=[n for n in nodes if n['role']=='probe']
    def guard():
        identity()
        need(infra.pocket_rate()==m['rate'],'pocket_rate_changed')
    def lease():
        # The time of a successful read starts a new lease before a reservation.
        h=height(checks,0,'pre_reservation')
        return h,checks.last['started_ns']
    try:
        b=choose(checks,m['app'],prior,None,0,log,guard)
        save(root/'qualification.json',b)
        pool=co.QualificationPool(binary,CLIENT,key,m['app'],work/'anchor-clients')
        print('Checking the same historical block and known balance across all four suppliers.',flush=True)
        block,balance=co.qualify(root,m,b,pool,gate,co.LocalTime(),lease)
        ev.anchor(root,m,authority(root))
        print('Common block qualified | 12 verified replies',flush=True)
        previous,prior=b['session'],b['targets']
        for w in range(1,ROUNDS+1):
            try:
                b=choose(checks,m['app'],prior,previous,w,log,guard)
            except Expired:
                if w==1:
                    raise
                return audit(root,w-1,partial=True)
            previous=b['session']
            prior=dict(prior,**b['targets'])
            b.update(block=block,balance=balance)
            job=job_for(m,w,b,time.time_ns())
            infra.verify_pins(work,nodes)
            validate_job(job,probes[0]['region'])
            save(root/f'window-{w}.json',job)
            print('Round',w,'of',ROUNDS,'| 31 independent probes |',len(b['targets']),'active suppliers',flush=True)
            streams.coordinate(work,job,probes,key,root,gate)
            grants={k:v for k,v in authority(root).items() if k[0]=='rpc' and (w-1)*1488<k[1]<=w*1488}
            rows,refs,lost,exits=verified_round(root,job,grants)
            need(not grants,'unmatched_grants')
            info=dict(window=w,warm=sum(x['eligible'] for x in rows),tcp=sum(x['accepted'] for x in refs),
                      interruptions=lost,states=dict(Counter(x['state'] for x in rows)),reported_exits=exits)
            save(root/f'round-{w}.json',dict(info,sha256=hash_obj([rows,refs])))
            print('Round saved |',info['warm'],'warm of 744 |',info['tcp'],'TCP of 4805 |',info['states'],flush=True)
        return audit(root)
    finally:
        log.close()
        checks.close()

