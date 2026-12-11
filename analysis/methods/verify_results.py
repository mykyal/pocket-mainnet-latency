"""Independently check the reported objectives, fold predictions and solver status."""
import argparse,json,hashlib,itertools
from pathlib import Path
import numpy as np
from optimise_mainnet import exact,fit,lp_check,fixed_alpha_milp,profile
from weighting import RELATIVE,weights_for

def wloss(t,pred,w):
    e=np.abs(t-pred);return float((e if w is None else e*w).sum())

def main():
    p=argparse.ArgumentParser();p.add_argument('--inputs',type=Path,required=True);p.add_argument('--results',type=Path,required=True);a=p.parse_args();q=np.load(a.inputs,allow_pickle=False);D=q['D_pooled_ms'];T=q['T_pooled_ms'][:,:,0];names=q['suppliers'].tolist();h=hashlib.sha256(a.inputs.read_bytes()).hexdigest()
    r=json.loads((a.results/'results.json').read_text());v=json.loads((a.results/'validation.json').read_text());g=json.loads((a.results/'milp_grid.json').read_text());assert r['inputs_sha256']==v['inputs_sha256']==h
    assert len(r['results'])==9 and len(v['folds'])==450
    for row in r['results']:
        t=T[names.index(row['supplier'])];w=weights_for(t);e=row['exact'];d=D[:,e['sites']].min(axis=1);lp_check(t,d,e['loss'],w);assert abs(wloss(t,e['alpha']*d+e['beta_ms'],w)-e['loss'])<1e-6
        c=row['C'];assert c['status'] in (0,1),c
        if c['lower_bound'] is not None:assert c['lower_bound']<=e['loss']+1e-5
        if c['loss'] is not None:
            assert len(set(c['sites']))==row['k'] and c['beta_ms']>=-1e-7 and c['loss']>=e['loss']-1e-5
            assert abs(c['loss']-wloss(t,c['alpha']*D[:,c['sites']].min(axis=1)+c['beta_ms'],w))<1e-5
        if c['status']==0:assert c['loss'] is not None and abs(c['loss']-e['loss'])<1e-5
        for m in ('A','B'):
            for x in row['algorithms'][m]['runs']:
                assert x['loss']>=e['loss']-1e-6 and abs(x['loss']-wloss(t,x['alpha']*D[:,x['sites']].min(axis=1)+x['beta_ms'],w))<1e-6
    for row in v['folds']:
        ix=names.index(row['supplier']);s=row['train_fit'];inds=row['test_indices'];w=int(row['fold'])-1 if row['kind']=='session' else None;d=D[inds] if w is None else q['D_session_ms'][w,inds];t=T[ix,inds] if w is None else q['T_session_ms'][ix,inds,w,0];pred=s['alpha']*d[:,s['sites']].min(axis=1)+s['beta_ms'];assert np.allclose(row['observed'],t) and np.allclose(row['predicted'],pred) and np.allclose(row['absolute_errors'],abs(t-pred))
    for row in g['solves']:
        assert row['status'] in (0,1),row
        if row['status']==0:assert row['loss'] is not None
        t=T[names.index(row['supplier'])];w=weights_for(t);k=row['k'];alpha=row['alpha'];combos=np.array(list(itertools.combinations(range(D.shape[1]),k)));ds=D[:,combos].min(axis=2).T;z=t[None,:]-alpha*ds;true=profile(z,w,1)[1].min()
        if row['lower_bound'] is not None:assert row['lower_bound']<=true+1e-5
        if row['loss'] is not None:
            assert row['loss']>=true-1e-5
            assert len(set(row['sites']))==k and row['beta_ms']>=-1e-7
            assert abs(row['loss']-wloss(t,alpha*D[:,row['sites']].min(axis=1)+row['beta_ms'],w))<1e-5
        if row['status']==0:assert abs(row['loss']-true)<1e-5
    # Small synthetic fixture with ties and nonnegative intercept boundary.
    d=np.array([[1,8,8],[8,1,2],[8,2,1]],float);t=2*d[:,[0,2]].min(axis=1)+3
    e,_=exact(t,d,2);assert e['loss']<1e-8;lp_check(t,d[:,e['sites']].min(axis=1),e['loss']);c=fixed_alpha_milp(t,d,2,2,10);assert c['status']==0 and c['loss']<1e-7
    if RELATIVE:
        w=weights_for(t);e,_=exact(t,d,2,w);assert e['loss']<1e-8;c=fixed_alpha_milp(t,d,2,2,10,w);assert c['status']==0 and c['loss']<1e-7
    print('PASS: 9 continuous optima/LP checks, 360 heuristic objectives, 450 held-out predictions, fixed-alpha/grid certificates or explicitly time-limited solves, and small synthetic fixture')
    print('Certified fixed-optimal-alpha:',sum(row['C']['status']==0 for row in r['results']),'/ 9; certified grid:',sum(row['status']==0 for row in g['solves']),'/',len(g['solves']))
if __name__=='__main__':main()
