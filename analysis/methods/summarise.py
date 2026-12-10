"""Generate compact, labelled research tables from the retained replicate records."""
import csv,json,collections,argparse
from pathlib import Path
import numpy as np
from uncertainty import R,N,KS

def main():
 p=argparse.ArgumentParser();p.add_argument('--results',type=Path,default=Path(__file__).parent/'results');a=p.parse_args();p=a.results
 def read(n):return json.loads((p/n).read_text())
 def write(n,rows):
  with (p/n).open('w',newline='') as f:
   w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
 b=read('bootstrap.json');g=read('spatial_bootstrap.json')['replicates'];rows=[];site=[]
 for typ,rs in [('temporal',b),('spatial',g)]:
  for s,n in enumerate(N):
   rr=[r['suppliers'][s] for r in rs];valid=[r for r in rr if r['oob_k'] is not None];ct=collections.Counter(r['oob_k'] for r in valid);scores=np.array([r['oob_mae'] for r in valid]);sitecounts=collections.Counter(R[r['fits'][0]['sites'][0]] for r in rr)
   rows.append(dict(resampling=typ,supplier=n,replicates=len(rr),eligible_oob=len(valid),k1=ct[1],k2=ct[2],k3=ct[3],mean_mae_k1=scores[:,0].mean(),mean_mae_k2=scores[:,1].mean(),mean_mae_k3=scores[:,2].mean(),median_delta_k2_minus_k1=np.median(scores[:,1]-scores[:,0]),median_delta_k3_minus_k1=np.median(scores[:,2]-scores[:,0])))
   for loc,c in sitecounts.most_common():site.append(dict(resampling=typ,supplier=n,site=loc,count=c,denominator=len(rr)))
 write('bootstrap_summary.csv',rows);write('conditional_k1_sites.csv',site)
 rows=[]
 for r in read('sensitivity.json'):
  for s,rr in enumerate(r['suppliers']):
   k=rr['session_k'];f=rr['fits'][k-1];rows.append(dict(variant=r['name'],supplier=N[s],k=k,mae_k1=rr['session_mae'][0],mae_k2=rr['session_mae'][1],mae_k3=rr['session_mae'][2],sites=';'.join(R[j] for j in f['sites']),alpha=f['alpha'],beta_ms=f['beta_ms']))
 write('sensitivity_summary.csv',rows)
 z=read('synthetic.json');rows=[]
 for sc in range(4):
  for k in KS:
   rr=[r for r in z if r['scenario']==sc and r['true_k']==k];ct=collections.Counter(r['selected_k'] for r in rr)
   rows.append(dict(scenario=['separated_noise_only','nearby_noise_only','separated_structured','nearby_structured'][sc],true_k=k,trials=len(rr),selected_k1=ct[1],selected_k2=ct[2],selected_k3=ct[3],exact_configuration=sum(r['exact_sites'] for r in rr),correct_k_and_match_within_20ms=sum(r['matched_max_rtt_ms'] is not None and r['matched_max_rtt_ms']<=20 for r in rr),clipped_draws=sum(r['clipped'] for r in rr)))
 write('synthetic_summary.csv',rows)
 z=read('mixture.json');rows=[]
 for v in sorted(set(r['hk_fraction_if_nearest'] for r in z)):
  rr=[r for r in z if r['hk_fraction_if_nearest']==v];ct=collections.Counter(r['selected_k'] for r in rr);rows.append(dict(hk_fraction_nearer_origins=v,mean_global_hk_fraction=np.mean([r['actual_hk_fraction'] for r in rr]),trials=len(rr),k1=ct[1],k2=ct[2],k3=ct[3],exact_two_site_recovery=sum(r['sites']==sorted([R.index('eu-west-2'),R.index('ap-east-1')]) for r in rr)))
 write('mixture_summary.csv',rows)
if __name__=='__main__':main()
