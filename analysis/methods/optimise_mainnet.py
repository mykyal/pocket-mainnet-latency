"""Offline nearest-site L1 comparison; no cloud or network operations."""
import argparse,itertools,json,time,hashlib,platform
from pathlib import Path
import numpy as np
import scipy
from scipy.optimize import milp,Bounds,LinearConstraint,linprog
from scipy.sparse import coo_matrix
from weighting import RELATIVE,describe,weighted_median,weights_for
LO,HI=1.,4.
TOL=1e-7

def profile(z,w,axis):
    # Optimal nonnegative intercept and weighted L1 loss for each residual row (w=None: unweighted).
    if w is None:
        b=np.maximum(0,np.median(z,axis=axis)); return b,np.abs(z-np.expand_dims(b,axis)).sum(axis=axis)
    b=np.maximum(0,weighted_median(z,w,axis=axis)); return b,(np.abs(z-np.expand_dims(b,axis))*w).sum(axis=axis)

def fit(t,d,w=None):
    i,j=np.triu_indices(len(t),1); den=d[i]-d[j]; g=abs(den)>1e-12
    a=(t[i[g]]-t[j[g]])/den[g]; g=abs(d)>1e-12
    a=np.r_[LO,HI,a,t[g]/d[g]]; a=np.unique(a[np.isfinite(a)&(a>=LO)&(a<=HI)])
    z=t[None,:]-a[:,None]*d; b,loss=profile(z,w,1); k=int(np.argmin(loss))
    return float(loss[k]),float(a[k]),float(b[k])

def cf(t,D,s,w=None):return fit(t,D[:,s].min(axis=1),w)
def rec(t,D,s,f,w=None):
    loss,a,b=f; ss=np.asarray(s); catch=ss[np.argmin(D[:,ss],axis=1)]
    out=dict(sites=list(map(int,s)),loss=float(loss),mae=float(loss/len(t)),alpha=float(a),beta_ms=float(b),catchments={str(x):int((catch==x).sum()) for x in s})
    # Weighted runs also report the ordinary absolute error in ms for interpretation.
    if w is not None:out['mae_ms']=float(np.mean(np.abs(t-a*D[:,ss].min(axis=1)-b)))
    return out

def exact(t,D,k,w=None):
    i,j=np.triu_indices(len(t),1); combos=np.array(list(itertools.combinations(range(D.shape[1]),k))); fits=[]
    for ix in range(0,len(combos),64):
        ss=combos[ix:ix+64]; ds=D[:,ss].min(axis=2).T
        with np.errstate(divide='ignore',invalid='ignore'):
            slopes=(t[i]-t[j])/(ds[:,i]-ds[:,j]); zero=t/ds
        a=np.concatenate([np.full((len(ss),1),LO),np.full((len(ss),1),HI),slopes,zero],axis=1)
        a=np.where(np.isfinite(a),np.clip(a,LO,HI),LO); z=t[None,None,:]-a[:,:,None]*ds[:,None,:]
        b,loss=profile(z,w,2); q=np.argmin(loss,axis=1); r=np.arange(len(ss)); fits.extend(zip(loss[r,q],a[r,q],b[r,q]))
    ranked=sorted(zip(combos.tolist(),fits),key=lambda v:(v[1][0],v[0])); return rec(t,D,*ranked[0],w),[rec(t,D,s,f,w) for s,f in ranked[:10]]

def heuristic(t,D,start,method,w=None):
    s=tuple(sorted(start)); f=cf(t,D,s,w); seen={s}; evaluations=1; steps=0; reason='iteration_cap'
    for _ in range(100):
        if method=='A':
            groups=np.argmin(D[:,s],axis=1); a,b=f[1:]; new=list(s)
            for j in range(len(s)):
                mask=groups==j
                if not mask.any():continue
                cost=np.abs(t[mask,None]-a*D[mask,:]-b);cost=(cost if w is None else cost*w[mask,None]).sum(axis=0);cost[list(set(new)-{new[j]})]=np.inf;new[j]=int(np.argmin(cost))
            ns=tuple(sorted(new));nf=cf(t,D,ns,w);evaluations+=1
            if ns==s:reason='fixed_point';break
            if ns in seen:reason='cycle_guard';break
            if nf[0]>f[0]+TOL:reason='nonimproving_relocation';break
        else:
            ns,nf=s,f
            for i in s:
                for j in range(D.shape[1]):
                    if j in s:continue
                    cand=tuple(sorted((set(s)-{i})|{j}));g=cf(t,D,cand,w);evaluations+=1
                    if g[0]<nf[0]-TOL:ns,nf=cand,g
            if ns==s:reason='swap_local_optimum';break
        s,f=ns,nf;seen.add(s);steps+=1
    return rec(t,D,s,f,w)|dict(evaluations=evaluations,iterations=steps,stop=reason)

def fixed_alpha_milp(t,D,k,a,limit,w=None):
    # Continuous z is exact for integral x: prefix inequalities force the nearest open site.
    n,m=D.shape;z0=m;u0=m+n*m;bidx=u0+n;nv=bidx+1
    rr=[];cc=[];vv=[];lb=[];ub=[]
    def row(cols,vals,l=-np.inf,u=np.inf):
        r=len(lb);rr.extend([r]*len(cols));cc.extend(cols);vv.extend(vals);lb.append(l);ub.append(u)
    row(list(range(m)),[1]*m,k,k)
    for p in range(n):
        zz=list(range(z0+p*m,z0+(p+1)*m));row(zz,[1]*m,1,1);order=np.argsort(D[p],kind='stable')
        for j,r in enumerate(order):
            row([zz[r],int(r)],[1,-1],u=0);row([zz[q] for q in order[:j+1]]+[int(r)],[1]*(j+1)+[-1],l=0)
        row(zz+[bidx,u0+p],list(a*D[p])+[1,-1],u=t[p]);row(zz+[bidx,u0+p],list(-a*D[p])+[-1,-1],u=-t[p])
    c=np.zeros(nv);c[u0:bidx]=1 if w is None else w;hi=np.r_[np.ones(u0),np.full(n+1,np.inf)];integrality=np.r_[np.ones(m),np.zeros(nv-m)]
    st=time.perf_counter();sol=milp(c,integrality=integrality,bounds=Bounds(np.zeros(nv),hi),constraints=LinearConstraint(coo_matrix((vv,(rr,cc)),shape=(len(lb),nv)).tocsc(),lb,ub),options={'time_limit':limit,'mip_rel_gap':1e-9});elapsed=time.perf_counter()-st
    out=dict(alpha=a,status=int(sol.status),message=sol.message,seconds=elapsed,lower_bound=getattr(sol,'mip_dual_bound',None),mip_gap=getattr(sol,'mip_gap',None),loss=None)
    for key in ('lower_bound','mip_gap'):
        if out[key] is not None and not np.isfinite(out[key]):out[key]=None
    if sol.x is not None:
        s=tuple(np.flatnonzero(sol.x[:m]>.5));b=float(sol.x[bidx]);e=np.abs(t-a*D[:,s].min(axis=1)-b);f=(float((e if w is None else e*w).sum()),a,b);out.update(rec(t,D,s,f,w))
        if abs(sol.fun-f[0])>1e-4:raise RuntimeError('MILP nearest-site mismatch')
    return out

def lp_check(t,d,f,w=None):
    n=len(t);A=np.r_[np.c_[d,np.ones(n),-np.eye(n)],np.c_[-d,-np.ones(n),-np.eye(n)]]
    lp=linprog(np.r_[0,0,np.ones(n) if w is None else w],A_ub=A,b_ub=np.r_[t,-t],bounds=[(LO,HI),(0,None)]+[(0,None)]*n,method='highs')
    assert lp.success and abs(lp.fun-f)<1e-5,(lp.message,lp.fun,f)

def main():
    p=argparse.ArgumentParser();p.add_argument('--inputs',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--starts',type=int,default=20);p.add_argument('--milp-seconds',type=float,default=10);args=p.parse_args()
    args.output.mkdir(parents=True,exist_ok=False);q=np.load(args.inputs,allow_pickle=False);D=q['D_pooled_ms'];T=q['T_pooled_ms'][:,:,0];regions=q['regions'].tolist();suppliers=q['suppliers'].tolist()
    assert D.shape==(31,31) and T.shape==(3,31) and np.isfinite(D).all() and np.isfinite(T).all()
    rng=np.random.default_rng(20261207);starts={k:[tuple(sorted(rng.choice(31,k,replace=False))) for _ in range(args.starts)] for k in (1,2,3)}
    for t in T:
        w=weights_for(t)
        for k in starts:
            for s in starts[k][:5]:
                d=D[:,s].min(axis=1);lp_check(t,d,fit(t,d,w)[0],w)
    for d,t in [(np.ones(5),np.arange(5.)),(np.arange(5.),np.zeros(5)),(np.arange(5.),10+2*np.arange(5.))]:
        lp_check(t,d,fit(t,d)[0])
        # Weighted solver path with fixed positive weights, including the boundary cases above.
        if RELATIVE:w=np.linspace(.5,2,5);lp_check(t,d,fit(t,d,w)[0],w)
    results=[]
    for name,t in zip(suppliers,T):
        w=weights_for(t)
        for k in (1,2,3):
            st=time.perf_counter();best,top=exact(t,D,k,w);elapsed=time.perf_counter()-st;lp_check(t,D[:,best['sites']].min(axis=1),best['loss'],w)
            entry=dict(supplier=name,k=k,exact=best,top10=top,enumeration_seconds=elapsed,algorithms={});ar=[];br=[]
            for s in starts[k]:
                st=time.perf_counter();a=heuristic(t,D,s,'A',w);a['seconds']=time.perf_counter()-st;a['start']=list(map(int,s));ar.append(a)
                st=time.perf_counter();b=heuristic(t,D,a['sites'],'B',w);b['seconds']=time.perf_counter()-st;b['start']=a['sites'];br.append(b)
            for label,runs in [('A',ar),('B',br)]:
                gaps=[100*(r['loss']-best['loss'])/max(best['loss'],1e-12) for r in runs];assert min(gaps)>-1e-6
                entry['algorithms'][label]=dict(best=min(runs,key=lambda r:r['loss']),median_gap_pct=float(np.median(gaps)),worst_gap_pct=max(gaps),optimal_runs=sum(abs(r['loss']-best['loss'])<1e-5 for r in runs),median_seconds=float(np.median([r['seconds'] for r in runs])),runs=runs)
            entry['C']=fixed_alpha_milp(t,D,k,best['alpha'],args.milp_seconds,w)
            if entry['C']['status']==0:assert abs(entry['C']['loss']-best['loss'])<1e-4
            results.append(entry);print(name,k,round(best['mae'],3),[regions[x] for x in best['sites']], 'A/B hits',entry['algorithms']['A']['optimal_runs'],entry['algorithms']['B']['optimal_runs'],'C',entry['C']['status'],flush=True)
            (args.output/'results.json').write_text(json.dumps(dict(regions=regions,results=results,starts=args.starts,seed=20261207,alpha_bounds=[LO,HI],beta_min=0,inputs_sha256=hashlib.sha256(args.inputs.read_bytes()).hexdigest(),numpy=np.__version__,scipy=scipy.__version__,python=platform.python_version(),milp_seconds=args.milp_seconds,**(describe() if RELATIVE else {})),indent=2)+'\n')
    print('PASS: LAD/LP cross-checks and all comparison rows complete',flush=True)
if __name__=='__main__':main()
