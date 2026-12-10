"""Check directed triangles and a necessary pair condition for every nearest-site fit."""
import argparse,json,itertools
from pathlib import Path
import numpy as np

def clique(edges,n):
    adj=[set() for _ in range(n)]
    for a,b in edges:adj[a].add(b);adj[b].add(a)
    best=[]
    def go(current,candidates):
        nonlocal best
        if len(current)>len(best):best=current[:]
        while candidates and len(current)+len(candidates)>len(best):
            v=min(candidates);candidates.remove(v);go(current+[v],candidates&adj[v])
    go([],set(range(n)));return best

def pair_envelope(matrix):
    """Maximum row difference, bounding the difference of minima over any common set."""
    return np.max(np.abs(matrix[:, None, :] - matrix[None, :, :]), axis=2)


def main():
    p=argparse.ArgumentParser();p.add_argument('--inputs',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args();q=np.load(a.inputs,allow_pickle=False);D=q['D_pooled_ms'];T=q['T_pooled_ms'][:,:,0];raw=q['primary_ms'][:,:,:,:,0];n=len(D);regions=q['regions'].tolist();rng=np.random.default_rng(20261207)
    pidx,qidx,ridx=np.indices((n,n,n));mask=(pidx!=qidx)&(pidx!=ridx)&(qidx!=ridx);g=D[:,None,:]-D[:,:,None]-D[None,:,:];v=g[mask]
    # The measured row envelope applies without symmetry or the triangle inequality.
    M=pair_envelope(D);upper=np.triu_indices(n,1)
    # Shared session resampling + independently resampled within-session observations.
    boots=[]
    for _ in range(1000):
        windows=rng.integers(0,6,6);x=raw[:,:,windows,:];idx=rng.integers(0,8,x.shape);boots.append(np.median(np.take_along_axis(x,idx,axis=3).reshape(3,n,48),axis=2))
    se=np.std(boots,axis=0,ddof=1);out=[]
    for i,(name,t) in enumerate(zip(q['suppliers'],T)):
        delta=abs(t[:,None]-t[None,:]);tau=2*(se[i,:,None]+se[i,None,:]);sc=[]
        for allowance in (0,25,50,100):
            viol=delta-4*M-tau-allowance;edges=[(int(a),int(b)) for a,b in zip(*upper) if viol[a,b]>1e-9];c=clique(edges,n)
            sc.append(dict(extra_pair_residual_allowance_ms=allowance,edges=len(edges),max_clique=len(c),clique_regions=[regions[x] for x in c],violations=[dict(probes=[regions[a],regions[b]],excess_ms=float(viol[a,b])) for a,b in edges]))
        out.append(dict(supplier=str(name),median_bootstrap_se_ms=float(np.median(se[i])),conditional_bounds=sc))
    a.output.write_text(json.dumps(dict(triangle_distinct_ordered_triplets=len(v),violations=int((v>1e-9).sum()),max_violation_ms=float(v.max()),bootstrap_replicates=1000,conflict_graph='Nearest-RTT adequacy check for every K under the stated pair residual allowance and alpha<=4. An edge signals model mismatch under that allowance.',suppliers=out),indent=2)+'\n')
if __name__=='__main__':main()
