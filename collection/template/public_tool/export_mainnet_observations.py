#!/usr/bin/env python3
"""Export audited MainNet rows without imputing missing values or fitting a model."""
import argparse, csv, hashlib, json, os, tempfile, zipfile
import campaign_evidence as evidence
from pathlib import Path
from global_mainnet_resilience import audit_stream, quality_report
from global_mainnet_controller import check_design


def export(archive, output, *, legacy=False):
    output=Path(output)
    if output.exists():raise ValueError('Choose a new export directory')
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        target=Path(tmp)/'rows'
        target.mkdir()
        result=_export(archive,target,legacy)
        target.rename(output)
        return result


def _export(archive,output,legacy):
    with zipfile.ZipFile(archive) as z:
        names=set(z.namelist())
        if len(names)!=len(z.namelist()):raise ValueError('Duplicate archive member')
        read=lambda n:json.loads(z.read(n))
        if hashlib.sha256(z.read('plan.json')).hexdigest()!=evidence.PLAN_SHA:raise ValueError('Frozen plan checksum mismatch')
        plan=read('plan.json');check_design(plan);rpc=[];rtt=[];used=set();prev_end=0
        campaign=read('lifecycle.json')['campaign']
        anchor=None;prior=None;refs=None
        if 'qualification.json' in names and read('qualification.json').get('complete'):
            anchor=evidence.qualification(read('qualification.json'),plan);prior=anchor[2]
        if 'verified-nodes.json' in names:
            nodes=read('verified-nodes.json')
            refs={n['region']:n['public_ip'] for n in nodes if n['role']=='reference'}
            if set(refs)!=set(plan['regions']) and any(n.startswith('window-') for n in names):raise ValueError('Reference inventory mismatch')
        if legacy and ('approval.json' in names or 'approved-cost.json' in names):
            raise ValueError('Legacy mode is reserved for strict historical workers')
        for window in range(1,7):
            name=f'window-{window}-jobs.json'
            if name not in names:continue
            jobs=read(name)
            if anchor is None:raise ValueError('Window assignment lacks completed qualification')
            session,prior=evidence.verify_jobs(plan,jobs,read(f'window-{window}-snapshot.json'),anchor,campaign,window,prior,used,prev_end,refs)
            used.add(session['session_id']);prev_end=session['session_end']
            if [j['region'] for j in jobs]!=plan['regions']:raise ValueError('Wrong regional job inventory')
            for mode,allrows in [('rpc',rpc),('rtt',rtt)]:
                batch=[]
                for j in jobs:
                    expected=[x for x in plan['request_schedule' if mode=='rpc' else 'rtt_schedule'] if x['window']==window and x['region']==j['region']]
                    if j['window']!=window or j['rows' if mode=='rpc' else 'rtt_rows']!=expected:raise ValueError('Job differs from frozen design')
                    log=f'{mode}-{window}-{j["region"]}.jsonl'
                    rows,_,_=audit_stream(z.read(log) if log in names else b'',j,mode,legacy=legacy)
                    batch.extend(rows)
                normalized=f'eligible-{mode}-{window}.json'
                if normalized in names and read(normalized)!=batch:raise ValueError('Archived eligibility differs from independent audit')
                allrows.extend(batch)
        q=quality_report(plan,rpc,rtt)
        # Include undispatched rows as missing. No fabricated timings, RPC values or session IDs.
        ids={r['request']['id'] for r in rpc};paths={(r['window'],r['region'],r['destination'],r['sample']) for r in rtt}
        for row in plan['request_schedule']:
            if row['request_template']['id'] not in ids:rpc.append({**row,'request':row['request_template'],'accepted':False,'analysis_eligible':False,'observation_status':'missing','failure_reason':'window_not_dispatched'})
        for row in plan['rtt_schedule']:
            if (row['window'],row['region'],row['destination'],row['sample']) not in paths:rtt.append({**row,'accepted':False,'analysis_eligible':False,'observation_status':'missing','failure_reason':'window_not_dispatched'})
        if len(rpc)!=8928 or len(rtt)!=57660:raise ValueError('Unexpected coverage')
        def write(name,rows,fields):
            with (output/name).open('x',newline='') as f:
                w=csv.DictWriter(f,fields,extrasaction='ignore');w.writeheader();w.writerows(rows)
        for row in rpc:
            row['request_id']=row['request']['id']
            if isinstance(row.get('rpc_result'),dict):row['rpc_result']=json.dumps(row['rpc_result'],sort_keys=True)
            row['request_json']=json.dumps(row['request'],sort_keys=True)
        write('rpc.csv',rpc,['request_id','request_json','window','region','hostname','phase','pair','slot','accepted','analysis_eligible','observation_status','failure_reason','analysis_exclusion','session_id','operator','endpoint','pre_call_height','scheduled_epoch','actual_block_age_s','cache_status','backend_contact','clock_bound_s','launch_epoch','response_body_ns','attempt_ns','program_ns','rpc_result'])
        write('rtt.csv',rtt,['window','region','destination','sample','accepted','analysis_eligible','observation_status','failure_reason','started_epoch','ended_epoch','destination_ip','rtt_ms'])
        (output/'quality.json').write_text(json.dumps(q,indent=2)+'\n')
        print('Eligible primary:',q['eligible_primary'],'/',q['planned_primary'],'; valid RTT:',q['valid_rtt'],'/',q['planned_rtt'],'; coverage:',q['passes_coverage_screen'])
    return q

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('archive',type=Path);p.add_argument('--output',type=Path,required=True);p.add_argument('--legacy',action='store_true',help='Explicit historical strict-worker archive replay only');a=p.parse_args();export(a.archive,a.output,legacy=a.legacy)
