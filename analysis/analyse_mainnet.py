"""Single offline entry point for the verified December 7 MainNet campaign."""
import argparse, hashlib, json, os, pathlib, shutil, subprocess, sys, tempfile, platform, time
P=pathlib.Path(__file__).resolve().parent

def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def need(test,msg):
    if not test: raise ValueError(msg)
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    inputs=parser.add_mutually_exclusive_group()
    inputs.add_argument('--dataset',type=pathlib.Path,help='Frozen sanitised public dataset ZIP')
    inputs.add_argument('--campaign',type=pathlib.Path,help='Exact private original archive (researcher only)')
    parser.add_argument('--output',type=pathlib.Path,required=True)
    parser.add_argument('--max-k',type=int,choices=[3],default=3,help='Frozen study enumerates K=1,2,3')
    parser.add_argument('--bootstrap',type=int,default=1000)
    parser.add_argument('--synthetic',type=int,default=60,help='Trials per scenario and K (and per mixture share)')
    parser.add_argument('--workers',type=int,default=min(4,os.cpu_count() or 1))
    parser.add_argument('--milp-seconds',type=float,default=8)
    parser.add_argument('--grid-seconds',type=float,default=10)
    parser.add_argument('--replay-reference',action='store_true',help='Rebuild inputs, verify bundled previous results, and render; does not recompute every fit')
    parser.add_argument('--weighting',choices=['absolute','relative'],default='absolute',
                        help='absolute: sum of |error| in ms (original study). relative: each probe error divided by its observed latency')
    parser.add_argument('--audit', action='store_true',
                        help='Add independent LPs, fingerprint plots, and routing stress tests')
    a=parser.parse_args()
    if a.dataset is None and a.campaign is None:
        a.dataset=P.parent/'data/mainnet_public_v1.zip'
    need(not sys.flags.optimize,'Run Python without -O: research assertions are required')
    need(a.workers>=1 and a.bootstrap>=10 and a.synthetic>=1 and a.milp_seconds>0 and a.grid_seconds>0,'Invalid run parameters')
    if a.replay_reference:need(a.bootstrap==1000 and a.synthetic==60,'Reference results have fixed 1000/60 settings')
    need(not (a.replay_reference and a.weighting!='absolute'),'Retained reference results use absolute weighting; run a full recompute for relative weighting')
    campaign=(a.dataset or a.campaign).resolve(strict=True); out=a.output.resolve();need(not out.exists(),'Output directory already exists; use a new path')
    import numpy,pandas,scipy
    need(shutil.which('g++') is not None,'C++17 g++ compiler required')
    out.mkdir(parents=True); stages=[]; status=out/'run_status.json'; start=time.time()
    env=dict(os.environ,OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',MKL_NUM_THREADS='1',PYTHONHASHSEED='0',MAINNET_WEIGHTING=a.weighting); env.pop('PYTHONOPTIMIZE',None)
    def record(state,**kw):status.write_text(json.dumps(dict(status=state,mode='reference_replay' if a.replay_reference else 'full_recompute',stages=stages,input_sha256=sha(campaign),input_kind='public_derivative' if a.dataset else 'private_original',python=platform.python_version(),numpy=numpy.__version__,pandas=pandas.__version__,scipy=scipy.__version__,max_k=3,bootstrap=a.bootstrap,synthetic_per_cell=a.synthetic,weighting=a.weighting,workers=a.workers,milp_seconds=a.milp_seconds,grid_seconds=a.grid_seconds,elapsed_seconds=time.time()-start,**kw),indent=2)+'\n')
    def run(stage,script,*args):
        print(f'=== {stage} ===',flush=True); t=time.monotonic()
        log=out/(stage+'.log'); cmd=[sys.executable,'-u',str(script),*map(str,args)]
        with log.open('w') as f:
            proc=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,env=env)
            try:
                for line in proc.stdout: print(line,end='',flush=True);f.write(line);f.flush()
                rc=proc.wait()
            except BaseException:
                proc.terminate();proc.wait();raise
        stages.append(dict(stage=stage,exit_code=rc,seconds=time.monotonic()-t,log=log.name));record('running');need(rc==0,f'{stage} failed; see {log}')
    record('running')
    try:
        with tempfile.TemporaryDirectory(prefix='mainnet-analysis-') as tmp:
            work=pathlib.Path(tmp);shutil.copytree(P/'methods',work/'methods');m=work/'methods'
            inp=out/'inputs';op=out/'optimisation';u=out/'uncertainty'
            run('inputs',m/('prepare_public_inputs.py' if a.dataset else 'prepare_mainnet_inputs.py'),'--dataset' if a.dataset else '--campaign',campaign,'--output',inp)
            q=inp/'model_inputs.npz';shutil.copyfile(q,m/'model_inputs.npz')
            if a.replay_reference:
                ref=P/'reference';manifest=json.loads((ref/'manifest.json').read_text())
                need(all((ref/n).is_file() and sha(ref/n)==h for n,h in manifest.items()),'Reference output hash mismatch')
                shutil.copytree(ref/'optimisation',op);shutil.copytree(ref/'uncertainty',u)
                need(json.loads((op/'results.json').read_text())['inputs_sha256']==sha(q),'Reference fits bound to different inputs')
                need(json.loads((u/'run_metadata.json').read_text())['input_sha256']==sha(q),'Reference uncertainty bound to different inputs')
                stages.append(dict(stage='reference_copy',status='verified hashes; no full refit'));record('running')
            else:
                run('optimise',m/'optimise_mainnet.py','--inputs',q,'--output',op,'--starts',20,'--milp-seconds',a.milp_seconds)
                run('cross_validation',m/'validate_models.py','--inputs',q,'--output',op/'validation.json','--workers',a.workers)
                run('calibration',m/'calibration_diagnostics.py','--inputs',q,'--output',op/'calibration.json')
                run('milp_grid',m/'scan_milp.py','--inputs',q,'--output',op/'milp_grid.json','--workers',a.workers,'--step',.5,'--seconds',a.grid_seconds)
                run('uncertainty',m/'uncertainty.py','--output',u,'--bootstrap',a.bootstrap,'--synthetic',a.synthetic,'--workers',a.workers)
                run('spatial',m/'spatial_diagnostics.py','--output',u,'--replicates',a.bootstrap,'--workers',a.workers)
            run('verify_optimisation',m/'verify_results.py','--inputs',q,'--results',op)
            run('summarise',m/'summarise.py','--results',u)
            run('verify_uncertainty',m/'verify_uncertainty.py','--results',u,'--workers',a.workers)
            run('tables',P/'build_tables.py','--output',out)
            run('html',P/'build_html.py','--results',out,'--output',out/'Pocket_MainNet_Geolocation.html')
            if a.audit:
                audit_dir=out/'audit'
                run('audit_diagnostics',P/'audit_diagnostics.py','--results',out,'--output',audit_dir)
                run('routing_stress',P/'routing_stress.py','--inputs',q,'--results',audit_dir)
        record('complete',scientific_validity='model-dependent; physical site truth unverified')
        files={str(f.relative_to(out)):sha(f) for f in sorted(out.rglob('*')) if f.is_file()};(out/'SHA256SUMS').write_text(''.join(f'{h}  {n}\n' for n,h in files.items()))
        print('COMPLETE:',out,flush=True)
    except BaseException as e:
        record('failed',error=type(e).__name__+': '+str(e));raise
if __name__=='__main__':main()
