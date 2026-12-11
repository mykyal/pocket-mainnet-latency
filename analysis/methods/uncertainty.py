"""Reproducible offline sensitivity, joint hierarchical bootstrap and recovery simulations."""
import argparse, json, hashlib, itertools, time, sys
from pathlib import Path
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import numpy as np
from scipy.optimize import linear_sum_assignment
from fast_fit import fit,predict
from weighting import RELATIVE,describe,score,weights_for
P=Path(__file__).resolve().parent
Q=np.load(P/'model_inputs.npz',allow_pickle=False)
R=Q['regions'].tolist(); N=Q['suppliers'].tolist(); A=Q['primary_ms']; B=Q['rtt_ms']; T=Q['T_pooled_ms']; D=Q['D_pooled_ms']; DS=Q['D_session_ms']; TS=Q['T_session_ms']; KS=(1,2,3)
EU=[i for i,r in enumerate(R) if r.startswith('eu-')]
S0=[fit(t[:,0],D,1,w=weights_for(t[:,0])) for t in T]; RES=np.array([t[:,0]-predict(f,D) for t,f in zip(T,S0)])
SEED=2026120702

def fits(t,d,**kw):w=weights_for(t);return [fit(t,d,k,w=w,**kw) for k in KS]
def scores(fs,t,d):return [score(t,predict(f,d)) for f in fs]
def choose(e):return int(np.argmin(e))+1

def bootstrap(i):
    rng=np.random.default_rng(np.random.SeedSequence([SEED,0,i])); w=rng.integers(0,6,6); oob=sorted(set(range(6))-set(w));
    # resample sessions jointly; independent resampling of replicates per RPC cell and RTT path
    a=A[:,:,:,:,0][:,:,w,:]; ii=rng.integers(0,8,size=a.shape); aa=np.take_along_axis(a,ii,axis=3); t=np.median(aa,axis=(2,3))
    b=B[w]; jj=rng.integers(0,10,size=b.shape); bb=np.take_along_axis(b,jj,axis=3); d=np.median(bb,axis=(0,3))
    rows=[]
    for s in range(3):
        fs=fits(t[s],d); err=[f['mae'] for f in fs]; test=None
        if oob:test=np.mean([scores(fs,TS[s,:,j,0],DS[j]) for j in oob],axis=0).tolist()
        rows.append(dict(supplier=s,fits=fs,in_sample_k=choose(err),oob_k=choose(test) if test is not None else None,oob_mae=test))
    return dict(replicate=i,windows=w.tolist(),oob=oob,suppliers=rows)

VARIANTS=[('baseline',0,'directed',1,4,0,False,False),('alpha_0.5_6',0,'directed',.5,6,0,False,False),('alpha_1_3',0,'directed',1,3,0,False,False),('alpha_1_2',0,'directed',1,2,0,False,False),('beta_unrestricted',0,'directed',1,4,-1e9,False,False),('beta_zero',0,'directed',1,4,0,True,False),('symmetric',0,'symmetric',1,4,0,False,False),('reverse',0,'reverse',1,4,0,False,False),('zero_diagonal',0,'zero_diagonal',1,4,0,False,False),('attempt',1,'directed',1,4,0,False,False),('attempt_wide_alpha',1,'directed',.5,10,0,False,False),('program',2,'directed',1,4,0,False,False),('program_wide_alpha',2,'directed',.5,10,0,False,False),('exclude_hong_kong',0,'directed',1,4,0,False,True)]

def trans(d,mode):
    if mode=='symmetric':return (d+d.T)/2
    if mode=='reverse':return d.T.copy()
    if mode=='zero_diagonal':d=d.copy();np.fill_diagonal(d,0)
    return d

def variant(v):
    name,m,mode,lo,hi,bmin,zero,drop=v; keep=np.ones(31,bool)
    if drop:keep[R.index('ap-east-1')]=False
    kw=dict(lo=lo,hi=hi,bmin=bmin,zero=zero);rows=[]
    for s in range(3):
        fs=fits(T[s,keep,m],trans(D,mode)[keep],**kw); cv=[]
        for w in range(6):
            wkeep=np.arange(6)!=w;t=np.median(A[s,:,:, :,m][:,wkeep,:],axis=(1,2));d=np.median(B[wkeep],axis=(0,3));f=fits(t[keep],trans(d,mode)[keep],**kw)
            cv.append(scores(f,TS[s,keep,w,m],trans(DS[w],mode)[keep]))
        err=np.mean(cv,axis=0).tolist();rows.append(dict(supplier=s,fits=fs,session_mae=err,session_k=choose(err),fold_mae=cv))
    return dict(name=name,metric=str(Q['metrics'][m]),mode=mode,bounds=[lo,hi],beta_min=bmin,beta_zero=zero,drop_hong_kong=drop,suppliers=rows)

SYM=(D+D.T)/2
# Candidate patterns selected before simulating. Pairwise separation uses symmetric RTT as a descriptive criterion.
PATTERNS={}
for k in KS:
    allc=list(itertools.combinations(range(31),k));PATTERNS['separated',k]=[c for c in allc if all(SYM[i,j]>=70 for i,j in itertools.combinations(c,2))]
    PATTERNS['nearby',k]=[c for c in itertools.combinations(EU,k) if all(SYM[i,j]<=40 for i,j in itertools.combinations(c,2))]
# Actual per-cell centred sample deviations; preserve region-specific variability.
NOISE=A[:,:,:,:,0]-TS[:,:,:,0,None]

def synthetic(job):
    scenario,k,i=job;rng=np.random.default_rng(np.random.SeedSequence([SEED,1,scenario,k,i]));typ=['separated','nearby'][scenario%2];structured=scenario>=2
    options=PATTERNS[typ,k]; true=list(options[rng.integers(len(options))]);s=int(rng.integers(3));alpha=3.5;beta=100.
    # actual reference paths, stable injected systematic residual; no causal claim that actual residual is noise
    deviation=.5*RES[s] if structured else np.zeros(31);dev=deviation-np.median(deviation)
    # fresh resampled within-cell deviations for each session; five training sessions, sixth held out, randomly chosen
    obs=np.empty((31,6,8));wtest=int(rng.integers(6));mask=np.arange(6)!=wtest
    for w in range(6):
        mu=alpha*DS[w][:,true].min(axis=1)+beta+dev
        ix=rng.integers(0,8,(31,8));eps=np.take_along_axis(NOISE[s,:,w,:],ix,axis=1);obs[:,w]=mu[:,None]+eps
    # Rare extreme negative synthetic durations excluded by enforcing a positive physical floor; count affected draws.
    clipped=int((obs<.01).sum());obs=np.maximum(obs,.01)
    train=np.median(obs[:,mask,:],axis=(1,2));d=np.median(B[mask],axis=(0,3));fs=fits(train,d);err=scores(fs,np.median(obs[:,wtest,:],axis=1),DS[wtest]);sel=choose(err);chosen=fs[sel-1]['sites']; exactsites=chosen==true
    dist=None
    if sel==k:
        rr,cc=linear_sum_assignment(SYM[np.ix_(true,chosen)]);dist=float(np.max(SYM[np.array(true)[rr],np.array(chosen)[cc]])) if not exactsites else 0.
    return dict(scenario=scenario,true_k=k,replicate=i,true_sites=true,noise_supplier=s,holdout=wtest,clipped=clipped,fits=fs,heldout_mae=err,selected_k=sel,exact_sites=exactsites,matched_max_rtt_ms=dist)

def mixture(i):
    rng=np.random.default_rng(np.random.SeedSequence([SEED,2,i]));true=[R.index('eu-west-2'),R.index('ap-east-1')];s=int(rng.integers(3)); frac=[0.,.125,.25,.5,.75,1.][i%6];wtest=int(rng.integers(6));mask=np.arange(6)!=wtest;obs=np.empty((31,6,8));serving=0
    for w in range(6):
        eligible=DS[w][:,true[1]]<DS[w][:,true[0]]; chosen=np.zeros((31,8),int)
        # Asia-nearest probes route specified fraction of requests to Hong Kong, rest London.
        for p in np.flatnonzero(eligible):chosen[p,rng.choice(8,int(frac*8),replace=False)]=1
        serving+=int(chosen.sum());mu=3.5*DS[w][np.arange(31)[:,None],np.array(true)[chosen]]+100
        ix=rng.integers(0,8,(31,8));obs[:,w]=mu+np.take_along_axis(NOISE[s,:,w,:],ix,axis=1)
    fs=fits(np.median(obs[:,mask,:],axis=(1,2)),np.median(B[mask],axis=(0,3)));err=scores(fs,np.median(obs[:,wtest,:],axis=1),DS[wtest]);return dict(replicate=i,hk_fraction_if_nearest=frac,actual_hk_fraction=serving/(31*6*8),selected_k=choose(err),sites=fs[choose(err)-1]['sites'],heldout_mae=err)

def main():
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,default=P/'results');p.add_argument('--bootstrap',type=int,default=1000);p.add_argument('--synthetic',type=int,default=60);p.add_argument('--workers',type=int,default=4);args=p.parse_args();args.output.mkdir(exist_ok=True,parents=True)
    def run(pool,fn,jobs,file):
        st=time.monotonic();rows=[]
        for row in pool.map(fn,jobs,chunksize=5):
            rows.append(row)
            if len(rows)%100==0:print(file,len(rows),flush=True)
        (args.output/file).write_text(json.dumps(rows,separators=(',',':'))+'\n');print('DONE',file,len(rows),round(time.monotonic()-st,2),flush=True)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        run(pool,bootstrap,range(args.bootstrap),'bootstrap.json')
        run(pool,variant,VARIANTS,'sensitivity.json')
        run(pool,synthetic,list(itertools.product(range(4),KS,range(args.synthetic))),'synthetic.json')
        run(pool,mixture,range(args.synthetic*6),'mixture.json')
    (args.output/'run_metadata.json').write_text(json.dumps(dict(seed=SEED,bootstrap=args.bootstrap,synthetic_per_cell=args.synthetic,regions=R,suppliers=N,input_sha256=hashlib.sha256((P/'model_inputs.npz').read_bytes()).hexdigest(),patterns={str(k):len(v) for k,v in PATTERNS.items()},numpy=np.__version__,**(describe() if RELATIVE else {})),indent=2)+'\n')
if __name__=='__main__':main()
