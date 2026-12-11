"""Independent fixed-alpha MILP sweep (Algorithm C), no enumeration input."""
import argparse,json,time
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
import numpy as np
from optimise_mainnet import fixed_alpha_milp
from weighting import weights_for

def solve(job):
    name,k,a,t,D,limit=job
    return dict(supplier=name,k=k)|fixed_alpha_milp(t,D,k,a,limit,weights_for(t))

def main():
    p=argparse.ArgumentParser();p.add_argument('--inputs',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--step',type=float,default=.5);p.add_argument('--seconds',type=float,default=12);p.add_argument('--workers',type=int,default=1);a=p.parse_args()
    if not 0<a.step<=3:raise ValueError('step must be in (0,3]')
    grid=np.unique(np.r_[np.arange(1.,4.,a.step),4.]);q=np.load(a.inputs,allow_pickle=False);D=q['D_pooled_ms'];T=q['T_pooled_ms'][:,:,0];names=q['suppliers'].tolist()
    jobs=[(name,k,float(alpha),t,D,a.seconds) for name,t in zip(names,T) for k in (1,2,3) for alpha in grid];st=time.perf_counter();rows=[]
    with ProcessPoolExecutor(max_workers=a.workers) as pool:
        for row in pool.map(solve,jobs):
            rows.append(row); print(f'{len(rows)}/{len(jobs)} {row["supplier"].split(".")[0]} K={row["k"]} alpha={row["alpha"]} status={row["status"]}',flush=True)
    summary=[]
    for name in names:
        for k in (1,2,3):
            rr=[r for r in rows if (r['supplier'],r['k'])==(name,k)];valid=[r for r in rr if r['loss'] is not None];best=min(valid,key=lambda r:r['loss']) if valid else None
            bounds=[r['lower_bound'] for r in rr];bound=min(bounds) if all(v is not None and np.isfinite(v) for v in bounds) else None
            summary.append(dict(supplier=name,k=k,best=best,certified_grid=all(r['status']==0 for r in rr),grid_lower_bound=bound,sum_solver_seconds=sum(r['seconds'] for r in rr),solved=sum(r['status']==0 for r in rr),total=len(rr)))
    a.output.write_text(json.dumps(dict(alpha_grid=grid.tolist(),elapsed_seconds=time.perf_counter()-st,summary=summary,solves=rows),indent=2)+'\n');print('MILP sweep finished',flush=True)
if __name__=='__main__':main()
