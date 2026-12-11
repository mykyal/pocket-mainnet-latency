"""Build a self-contained browser explorer exclusively from computed MainNet outputs."""
import argparse,csv,json,hashlib
from pathlib import Path
import numpy as np
P=Path(__file__).resolve().parent

def build(r,out):
 def read(p):return json.loads((r/p).read_text())
 def table(p):
  with (r/p).open() as f:return list(csv.DictReader(f))
 q=np.load(r/'inputs/model_inputs.npz',allow_pickle=False);s=q['suppliers'].tolist();regions=q['regions'].tolist();geo=json.loads((P/'map_geometry.json').read_text());by={x['id']:x for x in geo['regions']};geo['regions']=[by[i] for i in regions]
 fit=read('optimisation/results.json');val=read('optimisation/validation.json');unc=read('uncertainty/run_metadata.json');h=hashlib.sha256((r/'inputs/model_inputs.npz').read_bytes()).hexdigest()
 if not h==fit['inputs_sha256']==val['inputs_sha256']==unc['input_sha256']:raise ValueError('Result/input provenance mismatch')
 # Strip per-request IDs, operators, application and infrastructure identities: the explorer uses only numerical aggregates and region labels.
 data=dict(campaign=read('inputs/summary.json')['campaign'],archive=read('inputs/summary.json')['archive_sha256'],geometry=geo,suppliers=s,regions=regions,windows=q['windows'].tolist(),raw=q['primary_ms'][...,0].tolist(),T=q['T_pooled_ms'][...,0].tolist(),TS=q['T_session_ms'][...,0].tolist(),D=q['D_pooled_ms'].tolist(),DS=q['D_session_ms'].tolist(),rtt=q['rtt_ms'].tolist(),summary=read('inputs/summary.json'),fits=[dict(supplier=x['supplier'],k=x['k'],exact=x['exact'],top=x['top10'],A={k:v for k,v in x['algorithms']['A'].items() if k!='runs'},B={k:v for k,v in x['algorithms']['B'].items() if k!='runs'},C=x['C'],seconds=x['enumeration_seconds']) for x in fit['results']],starts=fit['starts'],validation=val['summary'],bootstrap=table('uncertainty/bootstrap_summary.csv'),sites=table('uncertainty/conditional_k1_sites.csv'),sensitivity=table('uncertainty/sensitivity_summary.csv'),synthetic=table('uncertainty/synthetic_summary.csv'),mixture=table('uncertainty/mixture_summary.csv'),diagnostics=read('uncertainty/diagnostics.json'),calibration=read('optimisation/calibration.json'),grid=read('optimisation/milp_grid.json')['summary'],uncertainty_counts=unc,weighting=fit.get('weighting','absolute'))
 # All data serialized as inert JSON, no executable data from an archive.
 text=(P/'explorer_template.html').read_text(); payload=json.dumps(data,separators=(',',':'),allow_nan=False).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
 out.write_text(text.replace('__MAINNET_DATA__',payload),encoding='utf-8');print('PASS: generated',out,'from',h)
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--results',required=True,type=Path);p.add_argument('--output',required=True,type=Path);a=p.parse_args();build(a.results,a.output)
