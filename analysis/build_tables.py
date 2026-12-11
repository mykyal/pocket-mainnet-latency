"""Materialize comparison tables from actual solver outputs, including timeout status."""
import argparse,csv,json
from pathlib import Path

def main():
 p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);a=p.parse_args();o=a.output/'optimisation'
 r=json.loads((o/'results.json').read_text());rel=r.get('weighting')=='relative'
 # Relative runs: fit and grid scores are mean relative errors; mean_abs_error_ms is reported alongside.
 score='mean_relative_error' if rel else 'mae_ms';grid_score='independent_grid_mean_relative_error' if rel else 'independent_grid_MAE_ms';v=json.loads((o/'validation.json').read_text());g=json.loads((o/'milp_grid.json').read_text());regions=r['regions'];rows=[]
 for x in r['results']:
  e=x['exact'];A=x['algorithms']['A'];B=x['algorithms']['B'];grid=[z for z in g['solves'] if z['supplier']==x['supplier'] and z['k']==x['k']];feasible=[z['loss']/len(regions) for z in grid if z['loss'] is not None]
  rows.append(dict(supplier=x['supplier'],k=x['k'],sites=';'.join(regions[i] for i in e['sites']),**{score:e['mae']},**({'mean_abs_error_ms':e['mae_ms']} if rel else {}),alpha=e['alpha'],beta_ms=e['beta_ms'],A_exact_runs=A['optimal_runs'],B_exact_runs=B['optimal_runs'],A_median_seconds=A['median_seconds'],B_median_seconds=B['median_seconds'],fixed_alpha_MILP_seconds=x['C']['seconds'],enumeration_seconds=x['enumeration_seconds'],**{grid_score:min(feasible) if feasible else ''},independent_grid_certified=all(z['status']==0 for z in grid)))
 for name,data in [('comparison.csv',rows),('validation_summary.csv',v['summary'])]:
  with (o/name).open('w',newline='') as f:
   w=csv.DictWriter(f,fieldnames=list(data[0]));w.writeheader();w.writerows(data)
 print('PASS: regenerated comparison and validation tables')
if __name__=='__main__':main()
