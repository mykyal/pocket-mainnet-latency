"""Validate and reconstruct the frozen public MainNet analysis derivative, offline."""
import argparse, json, hashlib, platform, re
from pathlib import Path
from zipfile import ZipFile
import numpy as np
import pandas as pd
from prepare_mainnet_inputs import require, exact_keys, stats, PHASES, METRICS, EXPECTED, PLAN, RELEASE

PUBLIC_SHA='b8cb89b44c89f89feb607aa79b1b41e7eb27615b2ad013eabfe95d9940382ecd'
NPZ_SHA='e54d15008092c41a26d50044ea0cfc1ac83e845f679fc75678630efa2ecc972a'
RPC_KEYS=['window','region','hostname','slot','phase','pair']
RPC_FIELDS=RPC_KEYS+['accepted','analysis_eligible','session_label','operator_label','cache_status','backend_contact','clock_bound_s','launch_lateness_ms',*METRICS]
RTT_FIELDS=['window','region','destination','sample','accepted','analysis_eligible','rtt_ms']

def sha(b):return hashlib.sha256(b).hexdigest()

def prepare(archive,output):
    digest=sha(archive.read_bytes()); require(digest==PUBLIC_SHA,'Public dataset checksum mismatch; only the frozen derivative is supported')
    require(not output.exists(),'Output directory exists')
    with ZipFile(archive) as z:
        require(z.testzip() is None,'ZIP CRC failure')
        require(len(z.namelist())==5 and set(z.namelist())=={'rpc.csv','rtt.csv','design.json','provenance.json','manifest.json'},'Public dataset members differ')
        read=lambda n:json.loads(z.read(n)); manifest=read('manifest.json')
        require(set(manifest)==set(z.namelist())-{'manifest.json'} and all(sha(z.read(n))==h for n,h in manifest.items()),'Member checksum mismatch')
        design=read('design.json'); prov=read('provenance.json')
        require(prov['schema']=='mainnet-public-v1' and prov['original_archive_sha256']==EXPECTED and prov['original_plan_sha256']==PLAN and prov['original_release_manifest_sha256']==RELEASE and prov['model_inputs_sha256_reference']==NPZ_SHA,'Public provenance mismatch')
        r=pd.read_csv(z.open('rpc.csv'),float_precision='round_trip');d=pd.read_csv(z.open('rtt.csv'),float_precision='round_trip')
    require(list(r.columns)==RPC_FIELDS and list(d.columns)==RTT_FIELDS,'Unexpected public schema')
    s=design['suppliers'];regions=design['regions'];w=design['windows'];pairs=design['primary_pairs'];samples=design['rtt_samples']
    require((len(s),len(regions),len(w))==(3,31,6) and len(set(s))==3 and len(set(regions))==31 and w==list(range(1,7)) and pairs==list(range(1,9)) and samples==list(range(1,11)),'Unexpected geometry')
    exact_keys(r,pd.DataFrame(design['rpc_schedule']),RPC_KEYS)
    dx=pd.MultiIndex.from_product([w,regions,regions,samples],names=['window','region','destination','sample'])
    exact_keys(d,dx.to_frame(index=False),list(dx.names))
    require(r.groupby('phase').size().to_dict()==PHASES,'Wrong phase counts')
    require(r.accepted.eq(True).all() and d.accepted.eq(True).all() and r.analysis_eligible.eq(r.phase.eq('primary')).all() and d.analysis_eligible.eq(True).all(),'Acceptance or eligibility differs')
    require(r.session_label.eq(r.window.map(lambda x:f'W{x:02d}')).all() and r.operator_label.str.fullmatch(r'OP[0-9]{2}').all() and r.groupby(['window','hostname']).operator_label.nunique().eq(1).all(),'Session/operator labels differ')
    require(np.isfinite(r[METRICS]).all().all() and (r[METRICS]>0).all().all() and np.isfinite(d.rtt_ms).all() and d.rtt_ms.gt(0).all(),'Invalid latency')
    require((r.response_body_ns.le(r.attempt_ns) & r.attempt_ns.le(r.program_ns)).all(),'Timing fields out of order')
    require(r.clock_bound_s.between(0,.05).all() and r.launch_lateness_ms.between(-.001,100.001).all(),'Timing guard failed')
    require(r.cache_status.eq('unknown').all() and r.backend_contact.eq('unverified').all(),'Interpretation labels differ')
    p=r[r.phase.eq('primary') & r.analysis_eligible].copy(); ix=pd.MultiIndex.from_product([s,regions,w,pairs],names=['hostname','region','window','pair'])
    primary=p.set_index(list(ix.names)).reindex(ix);require(not primary[METRICS].isna().any().any(),'Missing primary cell')
    primary_ms=primary[METRICS].to_numpy(dtype=float).reshape(3,31,6,8,3)/1e6
    rtt=d.set_index(list(dx.names)).reindex(dx).rtt_ms.to_numpy().reshape(6,31,31,10);require(np.isfinite(rtt).all(),'Missing RTT cell')
    repeat=r[r.phase.eq('repeat')].merge(p,on=['hostname','region','window','pair'],suffixes=('_repeat','_primary'),validate='one_to_one')
    require(len(repeat)==1116 and repeat.groupby(['hostname','region','window']).size().eq(2).all() and (repeat.slot_repeat>repeat.slot_primary).all(),'Repeat pairing mismatch')
    # Raw request/result matching was done before sanitisation; cannot be repeated here.
    repeat['delta_ms']=(repeat.response_body_ns_repeat-repeat.response_body_ns_primary)/1e6
    t=np.median(primary_ms,axis=3);pooled=np.median(primary_ms,axis=(2,3));D=np.median(rtt,axis=3);Dpool=np.median(rtt,axis=(0,3));within_mad=np.median(np.abs(primary_ms[...,0]-t[...,0,None]),axis=3)
    summary={'campaign':prov['campaign'],'archive_sha256':EXPECTED,'public_dataset_sha256':digest,'source_sha256':prov['original_source_sha256'],'release_manifest_sha256':RELEASE,'scientific_validity':'unassessed','counts':{'rpc':len(r),'primary':len(p),'rtt':len(d),'repeat_pairs':len(repeat)},'primary_response_ms':{h:stats(primary_ms[i,...,0]) for i,h in enumerate(s)},'repeat_delta_ms':{h:stats(repeat.loc[repeat.hostname.eq(h),'delta_ms']) for h in s},'median_within_session_primary_MAD_ms':float(np.median(within_mad)),'regional_profile_correlation':np.corrcoef(pooled[...,0]).tolist(),'rtt_ms':stats(rtt),'within_region_rtt_median_ms':float(np.median(rtt[:,np.arange(31),np.arange(31),:])),'clock_bound_ms':stats(r.clock_bound_s*1000),'launch_lateness_ms':stats(r.launch_lateness_ms),'versions':{'python':platform.python_version(),'numpy':np.__version__,'pandas':pd.__version__},'notes':['Public derivative: request payloads, results, absolute timestamps, identities, raw logs and cleanup evidence are omitted. Original archive was independently validated before projection.','Response-body timing in ms; directed TCP-connect RTT with measured cross-zone diagonals. Pooled medians use raw samples.','Public row and schedule checks are not an independent raw-log audit. Cache and backend contact unverified.']}
    output.mkdir(parents=True)
    np.savez_compressed(output/'model_inputs.npz',suppliers=np.array(s),regions=np.array(regions),windows=np.array(w),pairs=np.array(pairs),samples=np.array(samples),metrics=np.array([m.replace('_ns','_ms') for m in METRICS]),primary_ms=primary_ms,T_session_ms=t,T_pooled_ms=pooled,rtt_ms=rtt,D_session_ms=D,D_pooled_ms=Dpool)
    actual=sha((output/'model_inputs.npz').read_bytes());require(actual==NPZ_SHA,'Model-input bytes differ from reference; use the qualified numerical environment')
    rows=[]
    for i,h in enumerate(s):
      for j,g in enumerate(regions):
       for k,window in enumerate(w):
        row=p.loc[p.window.eq(window)&p.hostname.eq(h)].iloc[0]
        rows.append(dict(hostname=h,region=g,window=window,session_label=row.session_label,operator_label=row.operator_label,n=8,median_response_ms=t[i,j,k,0],median_attempt_ms=t[i,j,k,1],median_program_ms=t[i,j,k,2],mad_response_ms=within_mad[i,j,k]))
    pd.DataFrame(rows).to_csv(output/'session_latency.csv',index=False)
    pd.DataFrame(Dpool,index=regions,columns=regions).to_csv(output/'directed_rtt_pooled_ms.csv',index_label='origin')
    repeat[['hostname','region','window','pair','slot_primary','slot_repeat','response_body_ns_primary','response_body_ns_repeat','delta_ms']].to_csv(output/'paired_repeats.csv',index=False)
    (output/'summary.json').write_text(json.dumps(summary,indent=2,allow_nan=False)+'\n')
    print(f'PASS: public input arrays exactly match reference {actual}; {len(p)} primary, {len(d)} RTT, {len(repeat)} repeats')
    return summary

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--dataset',required=True,type=Path);p.add_argument('--output',required=True,type=Path);a=p.parse_args();prepare(a.dataset,a.output)
