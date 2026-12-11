"""Exact holdout validation for the fixed model and directed calibration diagnostic."""
import argparse,json,time,hashlib
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
import numpy as np
from optimise_mainnet import exact
from weighting import RELATIVE,describe,score,weights_for

def task(job):
    name,kind,label,k,t,D,test,Dtest,indices=job
    fit,_=exact(t,D,k,weights_for(t))
    pred=fit['alpha']*Dtest[:,fit['sites']].min(axis=1)+fit['beta_ms']
    return dict(supplier=name,kind=kind,fold=label,k=k,train_fit=fit,test_indices=indices,observed=test.tolist(),predicted=pred.tolist(),absolute_errors=abs(test-pred).tolist())

def main():
    p=argparse.ArgumentParser();p.add_argument('--inputs',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--workers',type=int,default=1);args=p.parse_args();q=np.load(args.inputs,allow_pickle=False)
    D=q['D_pooled_ms'];T=q['T_pooled_ms'][:,:,0];regions=q['regions'].tolist();names=q['suppliers'].tolist();jobs=[]; n=len(regions)
    macro={'US-EAST':['us-east-1','us-east-2','ca-central-1'],'US-WEST':['us-west-1','us-west-2','ca-west-1'],'MX':['mx-central-1'],'SA':['sa-east-1'],'EU-WEST':['eu-west-1','eu-west-2','eu-west-3','eu-south-2'],'EU-CENTRAL/NORTH':['eu-central-1','eu-central-2','eu-north-1','eu-south-1'],'ME':['il-central-1'],'AF':['af-south-1'],'AP-SOUTH':['ap-south-1','ap-south-2'],'AP-SOUTHEAST':['ap-southeast-1','ap-southeast-3','ap-southeast-5','ap-southeast-7'],'AP-EAST':['ap-east-1','ap-east-2'],'AP-NORTHEAST':['ap-northeast-1','ap-northeast-2','ap-northeast-3'],'OCEANIA':['ap-southeast-2','ap-southeast-4']}
    assert sorted(sum(macro.values(),[]))==sorted(regions)
    for name,t,raw in zip(names,T,q['primary_ms'][:,:,:,:,0]):
        for k in (1,2,3):
            for label,inds in [(r,[i]) for i,r in enumerate(regions)]:
                keep=np.ones(n,bool);keep[inds]=False;jobs.append((name,'probe',label,k,t[keep],D[keep],t[inds],D[inds],inds))
            for label,rs in macro.items():
                inds=[regions.index(r) for r in rs];keep=np.ones(n,bool);keep[inds]=False;jobs.append((name,'macro',label,k,t[keep],D[keep],t[inds],D[inds],inds))
            for w in range(6):
                keep=np.arange(6)!=w;trainT=np.median(raw[:,keep,:].reshape(n,-1),axis=1);trainD=np.median(q['rtt_ms'][keep].transpose(1,2,0,3).reshape(n,n,-1),axis=2)
                test=np.median(raw[:,w,:],axis=1);testD=q['D_session_ms'][w];jobs.append((name,'session',str(w+1),k,trainT,trainD,test,testD,list(range(n))))
    st=time.perf_counter();results=[]
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for res in pool.map(task,jobs,chunksize=1):
            results.append(res)
            if len(results)%25==0:print(f'{len(results)}/{len(jobs)} folds',flush=True)
    summary=[]
    for name in names:
        for kind in ('probe','macro','session'):
            for k in (1,2,3):
                rows=[r for r in results if (r['supplier'],r['kind'],r['k'])==(name,kind,k)];e=np.concatenate([r['absolute_errors'] for r in rows])
                # Relative mode scores every held-out probe by its error divided by its observed latency.
                mae=score(np.concatenate([r['observed'] for r in rows]),np.concatenate([r['predicted'] for r in rows])) if RELATIVE else float(e.mean())
                summary.append(dict(supplier=name,kind=kind,k=k,mae=mae,n=len(e),folds=len(rows)))
    out=dict(inputs_sha256=hashlib.sha256(args.inputs.read_bytes()).hexdigest(),elapsed_seconds=time.perf_counter()-st,regions=regions,macro_regions=macro,summary=summary,folds=results,**(describe() if RELATIVE else {}))
    args.output.write_text(json.dumps(out,indent=2)+'\n');print('PASS:',len(results),'exact validation folds',flush=True)
if __name__=='__main__':main()
