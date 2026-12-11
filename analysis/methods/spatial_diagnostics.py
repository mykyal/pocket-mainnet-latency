"""Additional fixed-design geographical sensitivity and residual/candidate diagnostics."""
import argparse,json, itertools
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
import numpy as np
from scipy.cluster.hierarchy import linkage,fcluster
from scipy.spatial.distance import squareform
from fast_fit import fit,predict
from weighting import weights_for
from uncertainty import Q,R,N,A,B,T,D,TS,DS,KS,RES,SEED,fits,scores,choose
MACRO={'US-EAST':['us-east-1','us-east-2','ca-central-1'],'US-WEST':['us-west-1','us-west-2','ca-west-1'],'MX':['mx-central-1'],'SA':['sa-east-1'],'EU-WEST':['eu-west-1','eu-west-2','eu-west-3','eu-south-2'],'EU-CENTRAL/NORTH':['eu-central-1','eu-central-2','eu-north-1','eu-south-1'],'ME':['il-central-1'],'AF':['af-south-1'],'AP-SOUTH':['ap-south-1','ap-south-2'],'AP-SOUTHEAST':['ap-southeast-1','ap-southeast-3','ap-southeast-5','ap-southeast-7'],'AP-EAST':['ap-east-1','ap-east-2'],'AP-NORTHEAST':['ap-northeast-1','ap-northeast-2','ap-northeast-3'],'OCEANIA':['ap-southeast-2','ap-southeast-4']}
GROUPS=[np.array([R.index(r) for r in rs]) for rs in MACRO.values()]
assert sorted(np.concatenate(GROUPS).tolist())==list(range(31))
def spatial(i):
    rng=np.random.default_rng(np.random.SeedSequence([SEED,3,i])); g=rng.integers(0,len(GROUPS),len(GROUPS));train=np.concatenate([GROUPS[j] for j in g]);test=np.array(sorted(set(range(31))-set(train)),int)
    rows=[]
    for s in range(3):
        fs=fits(T[s,train,0],D[train]); err=scores(fs,T[s,test,0],D[test]) if len(test) else None
        rows.append(dict(fits=fs,oob_mae=err,oob_k=choose(err) if err else None))
    return dict(replicate=i,macro_draw=g.tolist(),train=train.tolist(),oob=test.tolist(),suppliers=rows)

def candidate_scores(t,d):
    import optimise_mainnet as orig
    f=[]
    for j in range(31):
        loss,a,b=orig.fit(t,d[:,j],weights_for(t));f.append(dict(site=j,mae=loss/len(t),alpha=a,beta_ms=b))
    return sorted(f,key=lambda v:v['mae'])

def diagnostics():
    # candidate fingerprint distance: mean absolute difference after removing a constant offset;
    # this is descriptive, not a confidence set. Raw RTT shape difference also recorded.
    dis=np.zeros((31,31)); raw=np.zeros_like(dis)
    for i,j in itertools.combinations(range(31),2):
        z=D[:,i]-D[:,j]; raw[i,j]=raw[j,i]=np.mean(abs(z));dis[i,j]=dis[j,i]=np.mean(abs(z-np.median(z)))
    Z=linkage(squareform(dis),method='complete'); clusters={}
    for threshold in (5,10,20):
        labels=fcluster(Z,threshold,criterion='distance');clusters[str(threshold)]=[[R[i] for i in np.flatnonzero(labels==j)] for j in sorted(set(labels))]
    # held-out supplier residual correction uses two other suppliers, NOT independent spatial prediction.
    # Refit held-out supplier on 30 probes, derive the two other suppliers' one-site residuals
    # from their full profiles (including the held-out origin), then predict held-out supplier.
    cross=[]
    for s in range(3):
        base=[];corrected=[]
        other=[j for j in range(3) if j!=s];cor=np.median(RES[other],axis=0)
        for p in range(31):
            keep=np.arange(31)!=p;f=fit(T[s,keep,0],D[keep],1,w=weights_for(T[s,keep,0]));pr=predict(f,D)[p];base.append(float(T[s,p,0]-pr));corrected.append(float(T[s,p,0]-pr-cor[p]))
        cross.append(dict(supplier=s,baseline_mae=float(np.mean(abs(np.array(base)))),other_supplier_adjusted_mae=float(np.mean(abs(np.array(corrected)))),baseline_residual=base,adjusted_residual=corrected))
    session_res=[]
    for s in range(3):
        e=np.array([TS[s,:,w,0]-predict(fit(TS[s,:,w,0],DS[w],1,w=weights_for(TS[s,:,w,0])),DS[w]) for w in range(6)])
        session_res.append(dict(supplier=s,correlation=np.corrcoef(e).tolist(),residuals=e.tolist(),median_session_residual_sd=float(np.median(np.std(e,axis=0,ddof=1)))))
    return dict(candidate_profile_offset_adjusted_mae=dis.tolist(),candidate_profile_raw_mae=raw.tolist(),complete_linkage_clusters=clusters,threshold_units='ms RTT profile difference, descriptive',one_site_rankings=[candidate_scores(T[s,:,0],D) for s in range(3)],residual_correlation=np.corrcoef(RES).tolist(),pooled_residuals=RES.tolist(),session_residuals=session_res,other_supplier_calibration=cross)

def main():
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,default=Path(__file__).parent/'results');p.add_argument('--replicates',type=int,default=1000);p.add_argument('--workers',type=int,default=4);a=p.parse_args();a.output.mkdir(exist_ok=True,parents=True)
    with ProcessPoolExecutor(max_workers=a.workers) as pool:rows=list(pool.map(spatial,range(a.replicates),chunksize=5))
    (a.output/'spatial_bootstrap.json').write_text(json.dumps(dict(macro=MACRO,replicates=rows),separators=(',',':'))+'\n');(a.output/'diagnostics.json').write_text(json.dumps(diagnostics(),indent=2)+'\n');print('PASS spatial',len(rows),flush=True)
if __name__=='__main__':main()
