"""Offline integration. No AWS, Pocket endpoints, real key or client."""
import os
import sys
import tempfile
import subprocess
from pathlib import Path
import datetime as dt
import json
from contextlib import ExitStack
from unittest.mock import patch
HERE=Path(__file__).resolve().parent
sys.path[:0]=[str(HERE),str(HERE.parent/'collection')]
import helpers as sim
import origin
from cloud_fixture import Cloud,ACCOUNT
from protocol import (NS,save,hash_obj,layout,layout_hash,identify,need,CLIENT,POLICY,ROOT,digest,
                      NAMES,encode,job_for,validate_job,request)
import infrastructure as infra, evidence as ev, coordinator as co, campaign, streams


def reject(fn):
    try:fn()
    except (ValueError,AssertionError,KeyError,FileNotFoundError):return
    raise AssertionError('accepted damaged evidence')


def meta(nodes):
    _,prior,_=identify(sim.snapshot(0),sim.APP)
    return dict(campaign='pv2-20261216-000000-012345abcdef',source='simulation',scope='global',
        nonce='1'*64,review='2'*64,client=CLIENT,stage=hash_obj(infra.stage_manifest()),layout=layout_hash(),
        app=sim.APP,prior=prior,rate=sim.PRICE,hard_ns=sim.BASE+12600*NS,
        references={r['region']:r['public_ip'] for r in nodes if r['role']=='reference'},purpose='warm',policy=POLICY)


def mock_staging(cloud,nodes,diag):
    """Real staging orchestration and durable host pins with no remote access."""
    import time
    import cloud_fixture
    import regional_transport as rt
    work=cloud.work
    stage=hash_obj(infra.stage_manifest())
    expected={n['public_ip']:n for n in nodes}
    path=work/'probe.tar'
    path.write_bytes(b'placeholder')
    uploaded=[]
    pins={ip:cloud_fixture.pin(n) for ip,n in expected.items()}
    failure=next(ip for ip,n in expected.items() if n['role']=='probe')
    def fake_transport(argv,timeout):
        assert timeout>0 and 'StrictHostKeyChecking=yes' in argv and 'IdentityAgent=none' in argv
        assert 'UserKnownHostsFile='+str(work/'known_hosts') in argv
        target=next(x for x in argv if str(x).startswith('ec2-user@'))
        ip=target.split('@')[1].split(':')[0]
        assert pins[ip] in (work/'known_hosts').read_text().splitlines()
        if argv[0]=='scp':
            assert target.endswith(':pv2/') and str(path) in argv
            uploaded.append(ip)
            if ip==failure and uploaded.count(ip)==1:
                raise rt.Fault('scp','connection',retryable=True)
            return ''
        assert argv[0]=='ssh'
        cmd=argv[-1]
        if 'meta-data/instance-id' in cmd:
            assert 'pocket-v2-absolute.timer' in cmd
            return expected[ip]['instance_id']
        if 'mkdir' in cmd:
            return ''
        assert ip in uploaded and digest(path) in cmd and 'agent.py smoke '+stage in cmd
        return encode(dict(stage=stage,ready=True,client=CLIENT,now=time.time_ns())).decode()
    bounded=rt.bounded
    def instant(*a,**kw):
        return bounded(*a,**dict(kw,pause=0))
    with ExitStack() as s:
        for mod,key,value in [(infra,'bundle',lambda *a:(path,digest(path))),(rt,'command',fake_transport),
                (rt,'bounded',instant),(rt,'authenticate_once',lambda n,*a,**kw:pins[n['public_ip']]),
                (rt.pilot,'readiness_sample',lambda *a,**kw:dict(failed_checks=[],uptime_s=125,chrony_bound_s=.001))]:
            s.enter_context(patch.object(mod,key,value))
        infra.prepare_hosts(work,nodes,time.monotonic()+60,cloud.read,diag.Journal(work/'staging.jsonl'),None,stage)
    assert len(uploaded)==32 and len(set(uploaded))==31 and uploaded.count(failure)==2
    infra.verify_pins(work,nodes)
    file=work/'known_hosts'
    old=file.read_bytes()
    file.write_bytes(old[:-2]+b'X\n')
    reject(lambda:infra.verify_pins(work,nodes))
    file.write_bytes(old)
    print('PASS staged 31 simulated probes with a transient upload fault and detected later host pin drift',flush=True)



def full_run(out,ci,cloud,nodes):
    out.mkdir()
    design=layout()
    m=meta(nodes)
    save(out/'meta.json',m)
    gate=co.Authority(out/'global.jsonl',design)
    clock=sim.Virtual(sim.BASE,identify(sim.snapshot(0),sim.APP)[0])
    class Calendar:
        queries=0
        def time_ns(self):return clock.t
        def monotonic(self):return (clock.t-sim.BASE)/NS
        def monotonic_ns(self):return clock.t-sim.BASE
        def height(self):return 100+(clock.t-sim.BASE)//(60*NS)
        def wait(self,s):
            clock.t+=int(s*NS)
            return False
        def public(self,timeout):
            import mainnet_worker as worker
            self.queries+=1
            if self.queries==4:
                raise co.StatusProblem('status_stale_block',181)
            if self.queries in (1,2,3,12):raise worker.ChainTransportError('curl_28',True)
            return dict(height=self.height(),chain_age_s=70)
        failed=False
        def inventory(self,app):
            num=(self.height()-100)//20
            if num==1 and not self.failed:
                self.failed=True
                raise subprocess.TimeoutExpired('read',40)
            snap=sim.snapshot(num)
            inv=snap['inventories'][0]
            if num==2:inv['domains'].pop(3)
            snap['captured_utc']=dt.datetime.fromtimestamp(clock.t/NS,dt.timezone.utc).isoformat()
            snap['final_observed_height']=inv['observed_height']=self.height()
            return snap
    cal=Calendar()
    def verify():
        infra.check_nodes(ci,nodes,cloud.review,cloud.read)
        cal.wait(50.769)
    faults=['tcp','timeout','crash','stale','pipe','delay','reconnect','slow','disk','mismatch',
            'ambiguous','start_client','startup','repeat','positive','crash_ask']
    def factory(work,n,j):
        i=design['regions'].index(n['region'])
        return origin.start(out,n,j,faults[i] if i<len(faults) and j['window']==1 else '')
    original=streams.coordinate
    def local(work,job,probes,key,place,g):
        need(key is None and job['meta']['source']=='simulation','no_live')
        original(work,job,probes,None,place,g,factory=factory,virtual=True)
        for x in probes:
            reg=x['region']
            w=job['window']
            p=out/f'host-{w}-{reg}/journal.jsonl'
            if p.exists():
                assert digest(p)==digest(out/f'{w}-{reg}.jsonl')
        clock.wait(job['rtt_end_ns'])
    try:
        with ExitStack() as stack:
            def pin(o,k,v):
                stack.enter_context(patch.object(o,k,v))
            pin(campaign,'time',cal)
            pin(co,'time',cal)
            pin(co,'public_sample',cal.public)
            pin(campaign,'snapshot',cal.inventory)
            pin(gate.stop,'wait',cal.wait)
            pin(co,'LocalTime',lambda:clock)
            pin(co,'QualificationPool',lambda *args:sim.FixturePool(clock))
            pin(streams,'coordinate',local)
            pin(infra,'pocket_rate',lambda:sim.PRICE)
            ledger,summary=campaign.execute(cloud.work,out,m,nodes,None,None,gate,verify)
    finally:
        gate.log.close()
    print('REPLAY',json.dumps(summary,sort_keys=True),flush=True)
    assert summary['qualification']==12 and summary['rounds']==6 and summary['source']=='simulation'
    assert len(ledger['records'])==8928 and len(ledger['rtt'])==28830
    assert len(list(ev.lines(out/'global.jsonl')))==summary['issued']<=8940
    assert any(not x['ok'] for x in ev.lines(out/'controller-status.jsonl'))
    assert summary['missing_suppliers']==[[],['QSpider'],[],[],[],[]]
    assert len(summary['interruptions'])==3 and summary['missing_tcp']==466
    for i,fault in enumerate(faults):
        a=ledger['records'][i*48:i*48+48]
        row=a[17]
        if fault in ('timeout','pipe','crash','crash_ask'): assert row['state']=='uncertain',fault
        if fault=='delay' or fault=='slow': assert all(x['state']=='reply' for x in a)
        if fault in ('stale','disk'):assert row['state']=='unused'
        if fault=='stale': assert a[21]['eligible']
        if fault=='timeout': assert a[21]['state']=='skipped' and a[18]['eligible']
        if fault in ('reconnect','ambiguous'):
            assert row['actual']==fault and not row['eligible'] and a[21]['eligible']
        if fault in ('mismatch','repeat','positive'):
            assert not any(x['eligible'] for x in a if x['supplier']==row['supplier'])
        if fault=='start_client':assert len([x for x in a if x['eligible']])==18
        if fault=='startup':assert all(x['state']=='skipped' for x in a)
    assert all(x['actual']=='warm' and x['phase']=='primary' and x['reused'] for x in ledger['records'] if x['eligible'])
    assert all(x['reason']=='absent' and not x['eligible'] for x in ledger['records'] if x['supplier']=='QSpider' and x['window']==2)
    assert all(x['eligible'] for x in ledger['records'] if x['phase']=='primary' and x['window']>2)
    partial=ev.reconcile(out,design)
    assert partial['totals']=={'reported_unverified':8406,'rejected_unverified':1,
           'uncertain':4,'unused_unverified':2,'no_reservation_record':527}
    assert not partial['damaged'] and not partial['can_retry'] and partial['grants']==summary['issued']
    test_replay(out,ledger,summary)
    return ledger,summary

def qualification(tmp):
    import warm
    # Neither a rehearsal nor a changed build can satisfy the operator gate.
    record = dict(release=warm.VERSION, manifest=warm.source(), build=warm.BUILD,
                  controller='passed', offline_only=True, signed_process='passed')
    assert warm.stamp_matches(record)
    assert not warm.stamp_matches(dict(record, build=dict(warm.BUILD, sha256='f'*64)))
    assert not warm.stamp_matches(dict(record, manifest='f'*64))
    with patch.object(warm, 'BUILD', dict(kind='simulation', sha256='0'*64)):
        reject(warm.verify)
        reject(warm.ready)
    with patch.object(warm, 'ROOT', tmp/'operator'), patch.object(warm, 'BUILD', dict(kind='local')):
        (tmp/'pocket-ap').write_bytes(b'changed')
        reject(warm.ready)
    print('PASS simulation, manifest and changed binary cannot qualify', flush=True)


def main(tmp):
    os.environ['HOME']=str(tmp)
    ci,diag,_=infra.materialize(tmp,ACCOUNT,True)
    cloud=Cloud(tmp/'cloud',ci,diag,'global')
    try:
        nodes=cloud.up()
        assert len(nodes)==62
        print('PASS 62 simulated hosts, ingress and pins',flush=True)
        mock_staging(cloud,nodes,diag)
        ledger,summary=full_run(tmp/'records',ci,cloud,nodes)
    finally:
        clean=cloud.down()
        assert clean['verified'] and len(clean['inventories'])==2
        print('PASS cleanup with two independent empty inventories',flush=True)
    return ledger,summary


def test_replay(out,ledger,summary):
    def damage(path,mutate,call):
        before=path.read_bytes()
        try:
            path.write_bytes(mutate(before))
            reject(call)
        finally:
            path.write_bytes(before)
    damage(out/'round-1.json',lambda b:b.replace(b'"warm":640',b'"warm":639'),lambda:campaign.audit(out,1,True))
    damage(out/'global.jsonl',lambda b:b+b.splitlines(True)[0],lambda:campaign.audit(out))
    damage(out/'selection.jsonl',lambda b:b.replace(b'selected',b'changed',1),lambda:campaign.audit(out))
    damage(out/'stream-1-af-south-1.json',lambda b:b.replace(b'done',b'fake'),lambda:campaign.audit(out))
    damage(out/'1-af-south-1.jsonl',lambda b:b[:-20],lambda:campaign.audit(out))
    damage(out/'anchor.json',lambda b:b.replace(b'0x234',b'0x235'),lambda:campaign.audit(out))
    p=out/'1-af-south-1.jsonl'
    j=ev.load(out/'window-1.json')
    events=list(ev.events(p))
    def replay(kind,key,value):
        stream=streams.Trace(j,'af-south-1')
        for a in events:
            stream.receive(dict(a,**{key:value}) if a['kind']==kind else a)
    reject(lambda:replay('reserved','permit','a'*64))
    reject(lambda:replay('outcome','actual','warm'))
    reject(lambda:replay('reserved','status',{'height':100}))
    reject(lambda:replay('outcome','dispatch_ns',j['end_ns']))
    reject(lambda:replay('ask','id',777))
    missing=campaign.authority(out)
    missing.pop(('rpc',1))
    reject(lambda:campaign.verified_round(out,j,missing))
    earlier=campaign.audit(out,1,partial=True)[1]
    assert earlier['warm']==640 and not earlier['complete_schedule']
    print('PASS duplicate, truncation, attribution, controls, timing, selection, partial replay and permit tampering')


def test_export(tmp,ledger,summary):
    import results
    import csv, io
    files=results.files(ledger,summary)
    results.write_tables(tmp,files)
    results.write_tables(tmp,files)
    with results.zipfile.ZipFile(tmp/'warm-results/Warm_Results.zip') as z:
        assert set(z.namelist())==set(files)|{'METHODS.md','checksums.json'} and z.testzip() is None
        assert not json.loads(z.read('summary.json'))['measured']
        assert not any(b'pokt1' in z.read(n) or b'pv2-' in z.read(n) for n in z.namelist())
    print('PASS restricted results ZIP and repeat export')
    def read(name):
        return list(csv.DictReader(io.StringIO(files[name+'.csv'].decode())))
    assert len(read('attempts'))==8928 and len(read('reference_attempts'))==28830
    assert len(read('warm'))==summary['warm'] and all(v['actual']=='warm' for v in read('warm'))
    assert len(read('coverage'))==744 and len(read('reference_paths'))==5766
    assert set(files)=={'attempts.csv','coverage.csv','reference_paths.csv','reference_attempts.csv','warm.csv','summary.json'}
    assert not any(b'pokt1' in v or b'pv2-' in v or b'client-source-path' in v for v in files.values())
    part=dict(ledger,rounds=1,records=ledger['records'][:1488],rtt=ledger['rtt'][:4805])
    partial=results.files(part,dict(summary,rounds=1,warm=640,complete_schedule=False))
    assert 'coverage.csv' in partial and not json.loads(partial['summary.json'])['measured']
    print('PASS coverage for complete and partial schedules')


def test_infra(tmp,ci,diag):
    from campaign_diagnostics import Fault
    import regional_transport as rt
    for fault in ('lost','partial','host_key','broad','ownership','residual','modified'):
        cloud=Cloud(tmp/fault,ci,diag,'global',fault)
        if fault=='modified':
            file=cloud.work/cloud.first/'base.tfplan'
            file.write_bytes(b'not a reviewed plan')
        def instant(*args,**kwargs):
            kwargs['pause']=0
            return rt.bounded(*args,**kwargs)
        try:
            with patch.object(ci,'bounded',instant):
                try:
                    cloud.up()
                    assert fault in ('lost','ownership','residual'),fault
                except (ValueError,Fault):
                    assert fault in ('partial','host_key','broad','modified'),fault
        finally:
            with patch.object(ci,'bounded',instant):
                clean=cloud.down()
        assert len(clean['inventories'])==2
        if fault in ('residual','ownership'):assert not clean['verified']
        if fault in ('lost','host_key','partial','broad'):assert clean['verified'],fault
        assert len([x for x in cloud.intents if x[1]=='base'])==len(set(x for x in cloud.intents if x[1]=='base'))
    print('PASS lost apply, partial state, key mismatch, excessive ingress, ownership, residue and changed plan')


def staging(tmp):
    import ast,shutil
    folder=tmp/'staged'
    for file in infra.REMOTE:
        dest=folder/file
        dest.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(ROOT/file,dest)
        if dest.suffix=='.py':
            ast.parse(dest.read_text(),feature_version=(3,9))
    source="""import sys
sys.path.insert(0,'collection/controller')
import agent,mainnet_worker,protocol
assert len(protocol.layout()['rows'])==8928
assert protocol.ROOT.resolve()==__import__('pathlib').Path.cwd()
"""
    subprocess.run([sys.executable,'-IB','-c',source],check=True,cwd=folder)
    from probe import check_stage
    save(folder/'files.json',infra.stage_manifest())
    (folder/'client').write_bytes(b'placeholder')
    reject(lambda:check_stage(folder,hash_obj(infra.stage_manifest())))
    print('PASS isolated remote imports, Python 3.9 syntax and substituted binary rejection')


def audit_hook(name,args):
    if name in ('socket.connect','socket.getaddrinfo','os.system','os.posix_spawn'):
        raise AssertionError('external action in simulation')
    if name=='subprocess.Popen':
        command=args[1]
        if command[:2]==[sys.executable,'-IB'] and command[2] in (
                '-c',str(HERE/'origin.py'),str(HERE/'helpers.py')):return
        raise AssertionError('unexpected process')

if __name__=='__main__':
    os.umask(0o077)
    assert sys.flags.isolated and not sys.flags.optimize
    for key in tuple(os.environ):
        if key not in ('LANG','PATH','LC_ALL','TMPDIR','TZ','OPENBLAS_NUM_THREADS','OMP_NUM_THREADS'):
            os.environ.pop(key)
    sys.addaudithook(audit_hook)
    with tempfile.TemporaryDirectory() as tmp:
        tmp=Path(tmp)
        qualification(tmp)
        staging(tmp)
        ledger,summary=main(tmp)
        test_export(tmp,ledger,summary)
        import campaign_infrastructure as ci, campaign_diagnostics as diag
        test_infra(tmp,ci,diag)
        import operator_test
        operator_test.run(tmp/'mock',ci,diag)
        if len(sys.argv)>1:save(Path(sys.argv[1]),summary)
        print('PASS offline run | zero cloud actions | zero paid calls')

