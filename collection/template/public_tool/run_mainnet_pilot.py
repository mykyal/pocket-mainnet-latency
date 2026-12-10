#!/usr/bin/env python3
"""Execute one reviewed MainNet pilot; bounded qualification, collection and cleanup."""
import argparse, datetime as dt, getpass, hashlib, ipaddress, json, os, re, resource, signal, subprocess, sys, tempfile, time, warnings, zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import discover, launch, measurement_contract as mc, pilot_bridge as bridge, mainnet_worker as worker
from pilot_bridge import need
import mainnet_aws_lifecycle as aws
HERE=Path(__file__).resolve().parent
BIN=aws.ROOT/'.tools/pocket-ap-mainnet'
FILES=['discover.py','launch.py','measurement_contract.py','pilot_bridge.py','mainnet_worker.py']

def digest(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def load(p): return json.loads(p.read_text())
def save(p,obj):
    from global_mainnet_infrastructure import write_json
    write_json(p,obj)

def utc(): return dt.datetime.now(dt.timezone.utc).isoformat()
def fresh(plan,previous=None,prior_sid=None,min_blocks=18,deadline=None):
    while True:
        if deadline is not None: need(time.monotonic()+100<deadline,'Insufficient time for another complete window')
        try:
            snap=discover.discover(plan['application_address']); inv=next(i for i in snap['inventories'] if i['service_id']=='eth')
            targets=launch.eligible_targets(snap,'eth',plan['selected_domains'],{x['hostname']:x for x in (previous or plan['candidate_targets'])})
            rem=inv['session_end']-snap['final_observed_height']
            if rem>=min_blocks and inv['session_id']!=prior_sid: return snap,targets
            aws.say('Waiting for suitable session:',inv['session_start'],inv['session_end'],'remaining',rem)
        except (ValueError,KeyError,StopIteration,subprocess.SubprocessError,OSError): aws.say('Read-only session unavailable; waiting for a compatible session')
        if deadline is None: raise ValueError('No suitable session in current snapshot')
        time.sleep(8)

def rate(plan):
    s=discover.query(['pocketd','query','service','show-service','eth','--network=main','--output','json'])['service']
    p=discover.query(['pocketd','query','shared','params','--network=main','--output','json'])['params']
    need(s['id']=='eth' and int(p['num_blocks_per_session'])==20,'Unexpected service or session length')
    cu=int(s['compute_units_per_relay']); mult=int(p['compute_units_to_tokens_multiplier']); gran=int(p['compute_unit_cost_granularity']); need(min(cu,mult,gran)>0,'Invalid pricing')
    unit=cu*mult/gran/1e6
    total=plan['budget']['rpc_attempts']+3*len(plan['selected_domains'])
    # Pilot-only nominal estimate ceiling: 0.1 POKT including qualification.
    # Exact integer comparison avoids floating-point rounding at the boundary.
    need(total==297,'Unexpected pilot relay budget; review before spending')
    need(cu*mult*total<=100000*gran,'Nominal pilot estimate exceeds 0.1 POKT; review budget before spending')
    return dict(compute_units=cu,multiplier=mult,granularity=gran,nominal_pokt_per_relay=unit,total_logical_attempts=total,nominal_total_pokt=unit*total,nominal_budget_ceiling_pokt=0.1)

def qualify(plan,snap,targets,age,send,now=time.time):
    # Exactly three calls per domain: finalized head, common historical block, known balance.
    heads=[send(t,'eth_getBlockByNumber',['finalized',False],None) for t in targets]
    head=min(heads,key=lambda b:int(b['number'],16)); ts=int(head['timestamp'],16); ref=now()
    num=hex(int(head['number'],16)-round((ts-(ref-age*3600))/12)); need(0<int(num,16)<=min(int(h['number'],16) for h in heads),'Historical height not finalized')
    blocks=[send(t,'eth_getBlockByNumber',[num,False],None) for t in targets]
    b=mc.block_metadata(blocks[0]); need(all(mc.block_metadata(v)==b for v in blocks),'Cross-supplier block disagreement')
    need(b['number']==num and age-1<=(now()-int(b['timestamp'],16))/3600<=age+1,'Actual starting block age outside one-hour tolerance')
    vals=[send(t,'eth_getBalance',[launch.CONTROL,num],b) for t in targets]
    need(len(set(vals))==1 and mc.QUANTITY.fullmatch(vals[0]) and int(vals[0],16)>0,'Known-account balance disagreement or zero')
    return b,vals[0]

def qualify_live(plan,key,out,deadline,age):
    snap,targets=fresh(plan,min_blocks=10,deadline=deadline); inv=next(i for i in snap['inventories'] if i['service_id']=='eth'); session={k:inv[k] for k in ('session_id','session_start','session_end')}
    report={'session':session,'targets':targets,'budget':3*len(targets),'cases':[],'complete':False}; save(out/'qualification.json',report)
    def send(t,method,params,block):
        need(time.monotonic()+12<deadline,'Qualification deadline')
        h=discover.chain_status(discover.query); need(session['session_start']<=h<=session['session_end']-5,'Qualification session cutoff')
        need(time.monotonic()+12<deadline,'Qualification deadline')
        rid=len(report['cases'])+1; need(rid<=report['budget'],'Qualification budget'); req=dict(jsonrpc='2.0',id=rid,method=method,params=params)
        row=dict(request=req,target=t,pre_call_height=h,accepted=False,status='reserved',started_utc=utc()); report['cases'].append(row); save(out/'qualification.json',report)
        config={'network':'main','app':{'private_key_hex':'','service_id':'eth','suppliers':{'allow':[t['operator']],'allow_hosts':[t['hostname']]}},'listeners':[{'addr':'127.0.0.1:8545','service_id':'eth','rpc_type':'json_rpc'}]}
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'config.yaml'; p.write_text(json.dumps(config)); env=discover.public_env(); env.update(POCKET_APP_PRIVATE_KEY=key,POCKET_AP_RESEARCH_TIMING='1'); start=time.perf_counter_ns()
            try:
                q=subprocess.run([str(BIN),'call','--config',str(p),'--network','main','--service','eth','--rpc-type','json_rpc','--timeout','8s','-v','-d','-'],input=json.dumps(req).encode(),capture_output=True,env=env,timeout=10)
            except (subprocess.SubprocessError,OSError) as exc:
                row.update(status='execution_uncertain',ended_utc=utc(),error_type=type(exc).__name__,
                           elapsed_ns=time.perf_counter_ns()-start,exit_code=None)
                save(out/'qualification.json',report)
                raise ValueError('Qualification execution uncertain') from None
            finally: env.clear()
            ns=time.perf_counter_ns()-start
        if method=='eth_getBlockByNumber':
            try:
                b=mc.block_metadata(json.loads(q.stdout)['result'])
                need(params[0]=='finalized' or params[0]==b['number'],'Wrong block height')
            except (KeyError,TypeError,ValueError,UnicodeError):
                row.update(status='rejected',accepted=False,failure_reason='qualification_block_invalid',
                           exit_code=q.returncode,elapsed_ns=ns,ended_utc=utc(),
                           observed_attempts=len(mc.ATTEMPT.findall(q.stderr.decode(errors='replace'))))
                save(out/'qualification.json',report)
                raise ValueError('Qualification block response invalid') from None
            normalized={**req,'params':[b['number'],False]}
        else: b=block; normalized=req
        row.update(mc.validate(q.stdout,q.stderr,q.returncode,normalized,t,session,plan['application_address'],b,ns)); row['status']='accepted' if row['accepted'] else 'rejected'; row['ended_utc']=utc(); save(out/'qualification.json',report)
        need(row['accepted'],'Qualification relay rejected; no retry'); aws.say('Qualification',rid,'/',report['budget'],t['hostname'],method); return row['rpc_result']
    block,balance=qualify(plan,snap,targets,age,send); report.update(complete=True,block=block,known_balance=balance,preferred_age=age); save(out/'qualification.json',report); return block,balance,targets

def check(plan,snapshot,work,campaign):
    audit=bridge.audit(plan,snapshot); need(plan['regions']==aws.REGIONS,'Pilot regions differ from infrastructure')
    need(re.fullmatch(r'mainnetpilot-\d{8}-\d{6}-[a-f0-9]{6}',campaign),'Invalid campaign')
    need(not (work/'terraform.tfstate').exists(),'Existing state; use cleanup, never reapply')
    need(0<=time.time()-(work/'pilot.tfplan').stat().st_mtime<=7200,'Terraform plan older than two hours; regenerate')
    need(digest(BIN)==launch.CLIENT_SHA and os.access(BIN,os.X_OK),'Wrong guarded binary')
    aws.check_config(work,campaign)
    review=load(work/'plan_review.json'); need(review==load(aws.PILOT/'mainnet_pilot_plan_review.json'),'Review mismatch')
    need(review['client_sha256']==launch.CLIENT_SHA and review['plan_sha256']==digest(work/'pilot.tfplan') and review['config_sha256']==digest(work/'main.tf.json'),'Plan or config checksum mismatch')
    need(review['original_preflight_sha256']==digest(aws.PILOT.parent/'03_aws_preflight/mainnet_aws_preflight.json'),'Preflight checksum mismatch')
    shown=aws.summary(json.loads(aws.tf(work,'show','-json','pilot.tfplan',capture=True)),campaign)
    need(all(review[k]==v for k,v in shown.items()),'Reviewed Terraform resource changes differ')
    need(aws.empty(aws.inventory(campaign)),'Existing campaign resources; stop')
    return {'plan_audit':audit,'campaign':campaign,'account':aws.ACCOUNT,'rate':rate(plan),'mode':'checked-not-deployed'}

def stage(work,node):
    host=node['public_ip']; aws.ssh(work,host,'umask 077; mkdir -p ~/mainnetpilot; chmod 700 ~/mainnetpilot')
    files=[HERE/n for n in FILES]+[BIN]; aws.call(['scp',*aws.ssh_base(work),*files,'ec2-user@'+host+':mainnetpilot/'],timeout=180,capture_output=True)
    text=aws.ssh(work,host,'cd ~/mainnetpilot && chmod 700 pocket-ap-mainnet && sha256sum '+ ' '.join(p.name for p in files))
    need({line.split()[1]:line.split()[0] for line in text.splitlines()}=={p.name:digest(p) for p in files},'Remote code/binary checksum mismatch')
    report=json.loads(aws.ssh(work,host,"cd ~/mainnetpilot && python3 -c 'import json; from mainnet_worker import readiness_probe; print(json.dumps(readiness_probe()))'"))
    return {'region':node['region'],**report}

def audit_batch(rows,j,mode):
    expected=j['rows'] if mode=='rpc' else j['rtt_rows']; end=[r for r in rows if r['kind']=='end']; need(len(end)==1 and rows[-1]==end[0] and end[0]=={'kind':'end','mode':mode,'count':len(expected),'complete':True,'window':j['window'],'region':j['region']},'Missing or invalid worker completion')
    got=[r for r in rows if r['kind']==mode]; need(len(got)==len(expected) and all(r['accepted'] is True for r in got),'Incomplete or rejected observations')
    if mode=='rpc':
        ids=[r['request_template']['id'] for r in expected]; need([r['request_id'] for r in rows if r['kind']=='reserved']==ids and len(rows)==2*len(ids)+1,'Reservation mismatch'); targets={t['hostname']:t for t in j['targets']}
        for r,e in zip(got,expected):
            need(all(r[k]==v for k,v in e.items()) and r['request']==mc.bind_request(e['request_template'],j['block']) and r['session_id']==j['session']['session_id'] and r['operator']==targets[e['hostname']]['operator'] and r['endpoint']==targets[e['hostname']]['url'] and r['observed_attempts']==1 and r['timing_markers']==1 and 0<r['response_body_ns']<=r['attempt_ns']<=r['program_ns'],'RPC result attribution mismatch')
    else:
        need(len(rows)==len(expected)+1 and all(all(r[k]==v for k,v in e.items()) and r['rtt_ms']>0 for r,e in zip(got,expected)),'RTT result mismatch')
    return got

# Start all SSH processes before transferring any large job packet.
RPC_LEAD_SECONDS=60
RTT_LEAD_SECONDS=45

def batch(work,out,probes,refs,jobs,mode,key=None):
    ps=[]; by={j['region']:j for j in jobs}
    end=jobs[0]['deadline'] if mode=='rtt' else jobs[0]['start']+12*len(jobs[0]['rows'])+5
    rtt_start=time.time()+RTT_LEAD_SECONDS if mode=='rtt' else None
    ex=ThreadPoolExecutor(max_workers=len(probes))
    try:
        # Popen itself does not wait for SSH authentication. File descriptors
        # remain open until the subprocess and its stdin transfer have ended.
        for node in probes:
            j=by[node['region']]; f=out/f"{mode}-{j['window']}-{j['region']}.jsonl"; stream=f.open('x')
            try:
                p=subprocess.Popen(['ssh',*aws.ssh_base(work),'ec2-user@'+node['public_ip'],'python3 -u ~/mainnetpilot/mainnet_worker.py'],env=aws.BASE_ENV,stdin=subprocess.PIPE,stdout=stream,stderr=subprocess.DEVNULL,text=True)
            except BaseException:
                stream.close(); raise
            ps.append((p,stream,f,j))
        futures=[]
        for p,_,_,j in ps:
            packet={'mode':mode,'job':j}
            if mode=='rpc': packet['key']=key
            else: packet.update(references=refs,rtt_start=rtt_start,rtt_deadline=j['deadline'])
            # communicate handles pipe backpressure independently per probe.
            futures.append(ex.submit(p.communicate,input=json.dumps(packet)+'\n'))
            packet.pop('key',None)
        while True:
            need(time.time()<=end+5,'Remote batch deadline exceeded')
            for future in futures:
                if future.done(): future.result()
            need(all(p.poll() in (None,0) for p,_,_,_ in ps),'Worker stopped; no retry')
            if all(f.done() for f in futures): break
            time.sleep(.25)
        result=[]
        for p,s,f,j in ps:
            s.flush(); need(p.returncode==0,'Worker failed; preserve partial data'); result+=audit_batch([json.loads(x) for x in f.read_text().splitlines()],j,mode)
        return result
    finally:
        for p,_,_,_ in ps:
            if p.poll() is None:p.terminate()
        for p,_,_,_ in ps:
            try:p.wait(timeout=5)
            except subprocess.TimeoutExpired:p.kill();p.wait()
        ex.shutdown(wait=True,cancel_futures=True)
        for p,s,_,_ in ps:
            if p.stdin is not None and not p.stdin.closed:p.stdin.close()
            s.close()

def archive(out):
    dest=out.parent/(out.name+'.zip')
    with zipfile.ZipFile(dest,'w',zipfile.ZIP_DEFLATED) as z:
        for p in sorted(out.iterdir()):
            if p.suffix in ('.json','.jsonl') and p.name!='nodes.json':z.write(p,p.name)
    return dest

def main():
    need(not sys.flags.optimize,'Do not use Python -O'); signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt())); os.umask(0o077); resource.setrlimit(resource.RLIMIT_CORE,(0,0)); warnings.simplefilter('error',getpass.GetPassWarning)
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('action',choices=['check','run','cleanup']); p.add_argument('--plan',default='pilot_launch_plan.json'); p.add_argument('--snapshot',default='discovery_public.json'); p.add_argument('--campaign'); p.add_argument('--block-age',type=int,choices=[24,48],default=24); a=p.parse_args()
    campaign=a.campaign or load(aws.PILOT/'mainnet_pilot_plan_review.json')['campaign']; need(re.fullmatch(r'mainnetpilot-\d{8}-\d{6}-[a-f0-9]{6}',campaign),'Invalid campaign'); work=aws.PILOT/'infrastructure'/campaign; out=aws.PILOT/'results'/campaign
    if a.action=='cleanup':
        out.mkdir(parents=True,exist_ok=True); ok=aws.cleanup(work,out,campaign); print('Results:',archive(out)); return 0 if ok else 1
    plan=load(Path(a.plan)); snapshot=load(Path(a.snapshot)); review=check(plan,snapshot,work,campaign); print(json.dumps(review,indent=2)); print('PASS: plan and current price checks; no resources created')
    if a.action=='check':return 0
    need(not out.exists(),'Existing campaign checkpoint; cleanup and create a new plan before another run')
    if input('Approve six EC2 instances, temporary probe key exposure and at most '+str(review['rate']['total_logical_attempts'])+' logical paid relay attempts (estimated '+format(review['rate']['nominal_total_pokt'],'.9f')+' POKT; nominal estimate ceiling 0.1 POKT, not an on-chain cap). Type RUN PILOT: ')!='RUN PILOT':return 1
    need(not os.environ.pop('POCKET_APP_PRIVATE_KEYS',None),'Multiple keys not supported'); key=os.environ.pop('POCKET_APP_PRIVATE_KEY',None) or getpass.getpass('Disposable MainNet private key (hidden): '); need(discover.address_from_key(key)==plan['application_address'],'Key does not match plan application'); key=key.strip().removeprefix('0x').removeprefix('0X')
    out.mkdir(parents=True,mode=0o700); life={'campaign':campaign,'started_utc':utc(),'collection_complete':False,'credit_baseline_usd':plan['budget']['aws_credit_baseline_usd'],'rate':review['rate'],'script_sha256':{n:digest(HERE/n) for n in FILES+['run_mainnet_pilot.py','mainnet_aws_lifecycle.py']},'windows':[]}; save(out/'lifecycle.json',life); save(out/'plan.json',plan); save(out/'discovery_snapshot.json',snapshot)
    deadline=time.monotonic()+95*60; applied=False; clean=False
    try:
        block,balance,prior=qualify_live(plan,key,out,deadline,a.block_age)
        # Recheck after qualification in case IP or saved plan changed.
        life['rate_after_qualification']=check(plan,snapshot,work,campaign)['rate']; save(out/'lifecycle.json',life); applied=True; life['apply_started_utc']=utc(); save(out/'lifecycle.json',life); aws.tf(work,'apply','-input=false','-no-color','pilot.tfplan',timeout=720)
        nodes=[x['value'] for x in json.loads(aws.tf(work,'output','-json',capture=True)).values()]; need(len(nodes)==6 and {(n['region'],n['role']) for n in nodes}=={(r,t) for r in aws.REGIONS for t in ('probe','reference')},'Unexpected EC2 inventory'); need(len({n['public_ip'] for n in nodes})==6 and all(ipaddress.IPv4Address(n['public_ip']).is_global for n in nodes),'Invalid node IP'); save(out/'nodes.json',nodes); life['apply_completed_utc']=utc(); save(out/'lifecycle.json',life)
        lines=aws.parallel(lambda n:aws.authenticate_host(n,min(deadline,time.monotonic()+360)),nodes); (work/'known_hosts').write_text('\n'.join(lines)+'\n'); readiness=aws.parallel(lambda n:aws.ready(work,n,min(deadline,time.monotonic()+300)),nodes); save(out/'readiness.json',readiness); need(all(r['ready'] for r in readiness),'Instance readiness failed; see readiness.json'); probes=[n for n in nodes if n['role']=='probe']; refs={n['region']:n['public_ip'] for n in nodes if n['role']=='reference'}; staging=aws.parallel(lambda n:stage(work,n),probes); save(out/'staging.json',staging); need(all(r.get('ready') is True for r in staging),'Pre-relay smoke check failed; see staging.json')
        sid=None; rpc=[]; rtt=[]
        for w in (1,2):
            snap,_=fresh(plan,prior,sid,18,deadline); start=time.time()+RPC_LEAD_SECONDS; end=start+plan['max_rpc_window_seconds']+180; need(time.monotonic()+end-time.time()+10<deadline,'Campaign deadline'); jobs=bridge.jobs(plan,snap,block,balance,w,campaign,start,end,previous=prior,previous_session=sid,preferred_age=a.block_age); sid=jobs[0]['session']['session_id']; prior=jobs[0]['targets']; save(out/f'window-{w}-jobs.json',jobs); save(out/f'window-{w}-snapshot.json',snap)
            aws.say('Window',w,'session',sid,'starting in',RPC_LEAD_SECONDS,'seconds'); rpc+=batch(work,out,probes,refs,jobs,'rpc',key); worker.sleep_until(start+plan['max_rpc_window_seconds']); rtt+=batch(work,out,probes,refs,jobs,'rtt'); life['windows'].append({'window':w,'session_id':sid,'targets':prior,'completed_utc':utc()}); save(out/'lifecycle.json',life)
        need(len(rpc)==plan['budget']['rpc_attempts'] and len(rtt)==plan['budget']['rtt_attempts'],'Total observations mismatch'); life['collection_complete']=True
        save(out/'measurement_summary.json',{'accepted_rpc':len(rpc),'accepted_primary':sum(x['phase']=='primary' for x in rpc),'accepted_rtt':len(rtt),'block':block,'minimum_age_hours':min(x['actual_block_age_s'] for x in rpc)/3600,'maximum_age_hours':max(x['actual_block_age_s'] for x in rpc)/3600,'windows':life['windows']})
    except BaseException as e:
        life['failure_type']=type(e).__name__; life['failure_code']={
            'Worker stopped; no retry':'worker_stopped',
            'Remote batch deadline exceeded':'remote_batch_deadline',
            'Worker failed; preserve partial data':'worker_failed',
            'Missing or invalid worker completion':'missing_worker_completion',
            'Incomplete or rejected observations':'incomplete_observations',
            'Pre-relay smoke check failed; see staging.json':'pre_relay_smoke_failed',
        }.get(str(e),'unspecified') if type(e) is ValueError else 'unspecified'; aws.say('Collection stopped:',type(e).__name__,life['failure_code']); # Do not print raw exceptions containing remote output or secrets.
    finally:
        key=None; life['finished_utc']=utc(); save(out/'lifecycle.json',life)
        if applied:
            life['cleanup_started_utc']=utc(); save(out/'lifecycle.json',life); clean=aws.cleanup(work,out,campaign)
        else:
            # No apply was attempted, but independently check for campaign resources.
            try:
                inv=aws.inventory(campaign); clean=aws.empty(inv); save(out/'cleanup.json',{'verified':clean,'campaign':campaign,'apply_not_attempted':True,'inventory':inv})
            except Exception:
                clean=False; save(out/'cleanup.json',{'verified':False,'campaign':campaign,'apply_not_attempted':True,'inventory_failed':True})
        life['cleanup_finished_utc']=utc(); life['cleanup_verified']=clean; save(out/'lifecycle.json',life)
        dest=archive(out); aws.say('Data complete:',life['collection_complete'],'Cleanup verified:',clean,'Results:',dest)
        if not clean: aws.say('RECOVERY: python run_mainnet_pilot.py cleanup --campaign '+campaign)
    return 0 if clean and life['collection_complete'] else 1
if __name__=='__main__':
    try: sys.exit(main())
    except (ValueError,KeyError,OSError,subprocess.SubprocessError) as e: print('STOP:',str(e) if type(e) is ValueError else type(e).__name__,file=sys.stderr); sys.exit(1)
