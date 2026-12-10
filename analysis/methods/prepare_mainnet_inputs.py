"""Offline input builder for the complete 2026-12-07 MainNet experiment.
This is not a site-inference algorithm or a substitute for the release exporter.
"""
from pathlib import Path
from zipfile import ZipFile
import argparse, hashlib, json, platform
import numpy as np
import pandas as pd

EXPECTED = '49033f7df27e32f08c5d65e2a0523bdb3f3831d395e915bd33b8f639551770d8'
PLAN = 'a21ccd51686a8e84ed35e5f8086b6d5764d3901c8c52d4a29eb4fec8d28cc500'
RELEASE = 'fb55f6e1a01051ae06c27a2ccdef51da7182d185d1c3398647327e445eceb5ad'
PHASES = {'chain':558,'warmup':558,'block_before':558,'block_after':558,'known_before':558,'known_after':558,'primary':4464,'repeat':1116}
METRICS = ['response_body_ns','attempt_ns','program_ns']

def require(test, message):
    if not test: raise ValueError(message)

def sha(data): return hashlib.sha256(data).hexdigest()

def exact_keys(actual, expected, keys):
    require(not actual.duplicated(keys).any(), f'duplicate observed keys: {keys}')
    require(not expected.duplicated(keys).any(), f'duplicate plan keys: {keys}')
    a = pd.MultiIndex.from_frame(actual[keys]); b = pd.MultiIndex.from_frame(expected[keys])
    require(len(a)==len(b) and a.difference(b).empty and b.difference(a).empty, f'plan key mismatch: {keys}')

def stats(a):
    a=np.asarray(a,dtype=float)
    return dict(zip(['min','p05','p25','median','p75','p95','p99','max'],map(float,np.quantile(a,[0,.05,.25,.5,.75,.95,.99,1]))))

def prepare(archive, output):
    digest=sha(archive.read_bytes()); require(digest==EXPECTED,'Archive differs from frozen successful campaign; this input builder is campaign-specific')
    require(not output.exists(), 'Output directory exists; choose a new directory')
    with ZipFile(archive) as z:
        require(z.testzip() is None,'ZIP CRC failure'); require(len(z.namelist())==len(set(z.namelist())),'duplicate ZIP members')
        read=lambda n: json.loads(z.read(n))
        plan=read('plan.json'); life=read('lifecycle.json'); approval=read('approval.json'); quality=read('analysis/quality.json')
        require(sha(z.read('plan.json'))==PLAN,'plan hash mismatch'); require(approval['release_sha256']==RELEASE,'release mismatch')
        require(life['mode']=='production' and all(life[k] is True for k in ['schedule_complete','quality_passed','cleanup_verified']),'incomplete lifecycle')
        r=pd.read_csv(z.open('analysis/rpc.csv')); d=pd.read_csv(z.open('analysis/rtt.csv'))
        source_hashes={n:sha(z.read(n)) for n in ['plan.json','analysis/rpc.csv','analysis/rtt.csv','analysis/quality.json']}
    s=plan['selected_domains']; regions=plan['regions']; w=list(range(1,plan['windows']+1)); pairs=list(range(1,9)); samples=list(range(1,11))
    require((len(s),len(regions),len(w))==(3,31,6),'unexpected geometry')
    rp=pd.DataFrame(plan['request_schedule']); dp=pd.DataFrame(plan['rtt_schedule'])
    rp['request_id']=rp.request_template.map(lambda x:x['id'])
    # Null pairs are part of the plan for controls; use sentinel only for identity check.
    r['pair']=r['pair'].fillna(-1).astype(int); rp['pair']=rp['pair'].fillna(-1).astype(int)
    exact_keys(r,rp,['window','region','hostname','slot','phase','pair','request_id'])
    exact_keys(d,dp,['window','region','destination','sample'])
    require(r.groupby('phase').size().to_dict()==PHASES,'phase counts differ')
    require(r.accepted.eq(True).all() and d.accepted.eq(True).all(),'nonaccepted observation')
    require(r.analysis_eligible.eq(r.phase.eq('primary')).all() and d.analysis_eligible.eq(True).all(),'eligibility differs')
    require(quality['eligible_primary']==4464 and quality['valid_rtt']==57660 and quality['passes_coverage_screen'] is True,'coverage differs')
    require(r.groupby('window').session_id.nunique().eq(1).all() and r.session_id.nunique()==6,'session mismatch')
    require(r.groupby(['window','hostname']).operator.nunique().eq(1).all(),'operator mismatch')
    require(np.isfinite(r[METRICS]).all().all() and (r[METRICS]>0).all().all(),'invalid latency')
    require(np.isfinite(d.rtt_ms).all() and d.rtt_ms.gt(0).all(),'invalid RTT')
    require(r.clock_bound_s.between(0,.05).all(),'clock guard failed')
    late=(r.launch_epoch-r.scheduled_epoch)*1000
    require(late.between(-.001,100.001).all(),'launch timing guard failed')
    p=r[r.phase.eq('primary') & r.analysis_eligible].copy()
    # Explicit index order: supplier, origin, window, primary pair, metric.
    ix=pd.MultiIndex.from_product([s,regions,w,pairs],names=['hostname','region','window','pair'])
    primary=p.set_index(list(ix.names)).reindex(ix)
    require(not primary[METRICS].isna().any().any(),'missing primary cell')
    primary_ms=primary[METRICS].to_numpy(dtype=float).reshape(3,31,6,8,3)/1e6
    dx=pd.MultiIndex.from_product([w,regions,regions,samples],names=['window','region','destination','sample'])
    rtt=d.set_index(list(dx.names)).reindex(dx).rtt_ms.to_numpy().reshape(6,31,31,10)
    require(np.isfinite(rtt).all(),'missing RTT cell')
    repeat=r[r.phase.eq('repeat')].merge(p,on=['hostname','region','window','pair'],suffixes=('_repeat','_primary'),validate='one_to_one')
    require(len(repeat)==1116 and repeat.groupby(['hostname','region','window']).size().eq(2).all(),'repeat pairing mismatch')
    require(repeat.rpc_result_repeat.eq(repeat.rpc_result_primary).all(),'repeat result mismatch')
    for a,b in zip(repeat.request_json_repeat,repeat.request_json_primary):
        aa,bb=json.loads(a),json.loads(b); require((aa['method'],aa['params'])==(bb['method'],bb['params']),'repeat request mismatch')
    # Primary and repeated requests are distinct by request ID, not by pair number.
    repeat['delta_ms']=(repeat.response_body_ns_repeat-repeat.response_body_ns_primary)/1e6
    t=np.median(primary_ms,axis=3); pooled=np.median(primary_ms,axis=(2,3)); D=np.median(rtt,axis=3); Dpool=np.median(rtt,axis=(0,3))
    within_mad=np.median(np.abs(primary_ms[...,0]-t[...,0,None]),axis=3)
    summary={'campaign':life['campaign'],'archive_sha256':digest,'source_sha256':source_hashes,'release_manifest_sha256':RELEASE,'scientific_validity':'unassessed','counts':{'rpc':len(r),'primary':len(p),'rtt':len(d),'repeat_pairs':len(repeat)},'primary_response_ms':{h:stats(primary_ms[i,...,0]) for i,h in enumerate(s)},'repeat_delta_ms':{h:stats(repeat.loc[repeat.hostname.eq(h),'delta_ms']) for h in s},'median_within_session_primary_MAD_ms':float(np.median(within_mad)),'regional_profile_correlation':np.corrcoef(pooled[...,0]).tolist(),'rtt_ms':stats(rtt),'within_region_rtt_median_ms':float(np.median(rtt[:,np.arange(31),np.arange(31),:])),'clock_bound_ms':stats(r.clock_bound_s*1000),'launch_lateness_ms':stats(late),'versions':{'python':platform.python_version(),'numpy':np.__version__,'pandas':pd.__version__},'notes':['Primary timing is response_body_ns converted to ms. Other timing fields retained for sensitivity.','RTT is directed TCP-connect time; diagonals are measured cross-zone paths, not zero.','Pooled medians use original samples, not medians of session medians.','Coverage is not scientific validity. Backend contact unverified; cache status unknown.','This campaign-specific loader verifies exact archive bytes. It is not a generic partial-campaign loader.']}
    output.mkdir(parents=True)
    np.savez_compressed(output/'model_inputs.npz', suppliers=np.array(s), regions=np.array(regions), windows=np.array(w), pairs=np.array(pairs), samples=np.array(samples), metrics=np.array([m.replace('_ns','_ms') for m in METRICS]), primary_ms=primary_ms, T_session_ms=t, T_pooled_ms=pooled, rtt_ms=rtt, D_session_ms=D, D_pooled_ms=Dpool)
    rows=[]
    for i,h in enumerate(s):
      for j,region in enumerate(regions):
       for k,window in enumerate(w):
        rows.append({'hostname':h,'region':region,'window':window,'session_id':p.loc[p.window.eq(window),'session_id'].iloc[0],'operator':p.loc[p.window.eq(window)&p.hostname.eq(h),'operator'].iloc[0],'n':8,'median_response_ms':t[i,j,k,0],'median_attempt_ms':t[i,j,k,1],'median_program_ms':t[i,j,k,2],'mad_response_ms':within_mad[i,j,k]})
    pd.DataFrame(rows).to_csv(output/'session_latency.csv',index=False)
    pd.DataFrame(Dpool,index=regions,columns=regions).to_csv(output/'directed_rtt_pooled_ms.csv',index_label='origin')
    repeat[['hostname','region','window','pair','request_id_primary','request_id_repeat','response_body_ns_primary','response_body_ns_repeat','delta_ms']].to_csv(output/'paired_repeats.csv',index=False)
    (output/'summary.json').write_text(json.dumps(summary,indent=2,allow_nan=False)+'\n')
    print(f"PASS: {len(p)} primary, {len(d)} RTT, {len(repeat)} repeat pairs; output {output}")
    return summary

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('--campaign',type=Path,required=True); parser.add_argument('--output',type=Path,required=True); a=parser.parse_args(); prepare(a.campaign,a.output)
