"""Independent numerical and archive checks for the uncertainty stage."""
import json, hashlib, itertools, argparse
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
import numpy as np
from scipy.optimize import linprog
from fast_fit import fit,predict,COMB
import optimise_mainnet as orig
from uncertainty import Q,T,D,TS,DS,A,B,R,KS,bootstrap,variant,synthetic,mixture,VARIANTS
from spatial_diagnostics import spatial,MACRO
from replay_checks import REPLAY_ABS_TOL, compare_replay
from weighting import weights_for
P=Path(__file__).resolve().parent

def check(job):
    t,d,k,w=job; f=fit(t,d,k,w=w); g,_=orig.exact(t,d,k,w); assert abs(f['loss']-g['loss'])<1e-5,(f,g); return abs(f['loss']-g['loss'])
def main():
    p=argparse.ArgumentParser();p.add_argument('--results',type=Path,default=P/'results');p.add_argument('--workers',type=int,default=4);a=p.parse_args();p=a.results
    rng=np.random.default_rng(98421); jobs=[]
    # Real pooled and individual sessions, synthetic and duplicated/resampled origins, plus even n.
    for s in range(3):
        for k in KS:jobs.append((T[s,:,0],D,k,weights_for(T[s,:,0])))
    for i in range(12):
        s=i%3;w=i%6;idx=rng.integers(0,31,31+i%2) if i%2 else np.arange(31);t=TS[s,idx,w,0]+rng.normal(0,15,len(idx));d=DS[w][idx]
        # Perturbed values can approach zero; relative mode reuses the unperturbed weights.
        for k in KS:jobs.append((t,d,k,weights_for(TS[s,idx,w,0])))
    with ProcessPoolExecutor(max_workers=a.workers) as pool: diffs=list(pool.map(check,jobs))
    # Independent LP for the chosen configuration, no alternative bounds assumptions in old solver.
    lp_count=0;max_lp=0
    for v in json.loads((p/'sensitivity.json').read_text()):
        from uncertainty import trans
        keep=np.ones(31,bool)
        if v['drop_hong_kong']:keep[R.index('ap-east-1')]=False
        metric=Q['metrics'].tolist().index(v['metric']);dd=trans(D,v['mode'])[keep]
        for s,row in enumerate(v['suppliers']):
            t=T[s,keep,metric];n=len(t);wt=weights_for(t)
            for k,f in zip(KS,row['fits']):
                d=dd[:,f['sites']].min(axis=1); mat=np.r_[np.c_[d,np.ones(n),-np.eye(n)],np.c_[-d,-np.ones(n),-np.eye(n)]];bmin=v['beta_min'];bounds=[tuple(v['bounds']),(0,0) if v['beta_zero'] else (bmin,None)]+[(0,None)]*n
                lp=linprog(np.r_[0,0,np.ones(n) if wt is None else wt],A_ub=mat,b_ub=np.r_[t,-t],bounds=bounds,method='highs');assert lp.success and abs(lp.fun-f['loss'])<1e-5,(v['name'],lp.fun,f);max_lp=max(max_lp,abs(lp.fun-f['loss']));lp_count+=1
    # Compare screening with full (no pruning) search for random synthetic/real cases and alternative bounds.
    screen=0
    for i in range(10):
        v=VARIANTS[i+1];name,m,mode,lo,hi,bmin,zero,drop=v; from uncertainty import trans
        t=T[i%3,:,m]+rng.normal(0,40,31);d=trans(D,mode);kw=dict(lo=lo,hi=hi,bmin=bmin,zero=zero)
        for k in KS:
            wt=weights_for(T[i%3,:,m]);f=fit(t,d,k,w=wt,**kw);g=fit(t,d,k,screen=False,w=wt,**kw);assert abs(f['loss']-g['loss'])<1e-5;screen+=1
    meta=json.loads((p/'run_metadata.json').read_text());assert meta['input_sha256']==hashlib.sha256((P/'model_inputs.npz').read_bytes()).hexdigest()
    boot=json.loads((p/'bootstrap.json').read_text());syn=json.loads((p/'synthetic.json').read_text());mix=json.loads((p/'mixture.json').read_text());sp=json.loads((p/'spatial_bootstrap.json').read_text())['replicates']
    assert len(boot)==meta['bootstrap'] and len(syn)==12*meta['synthetic_per_cell'] and len(mix)==6*meta['synthetic_per_cell'];assert len({r['replicate'] for r in boot})==len(boot)
    replay_comparisons = []
    for name, records, recompute in (
        ("bootstrap", boot, bootstrap),
        ("spatial_bootstrap", sp, spatial),
        ("synthetic", syn, synthetic),
        ("mixture", mix, mixture),
    ):
        for i in (0, len(records)//2, len(records)-1):
            saved = records[i]
            argument = (saved["scenario"], saved["true_k"], saved["replicate"]) if name == "synthetic" else i
            replay_comparisons.append(compare_replay(recompute(argument), saved, f"{name}[{i}]"))
    out = dict(
        independent_full_enumerations=len(jobs), max_enumeration_loss_difference=max(diffs),
        independent_lp_fits=lp_count, max_lp_loss_difference=max_lp, screened_vs_unscreened=screen,
        deterministic_replays=len(replay_comparisons), replay_numeric_abs_tolerance=REPLAY_ABS_TOL,
        max_replay_numeric_difference=max(delta for delta, _ in replay_comparisons),
        equivalent_replay_oob_ties=sum(ties for _, ties in replay_comparisons),
        bootstrap=len(boot), spatial=len(sp), synthetic=len(syn), mixture=len(mix), status="PASS",
    )
    (p/'verification.json').write_text(json.dumps(out,indent=2)+'\n');print(out,flush=True)
if __name__=='__main__':main()
