#!/usr/bin/env python3
"""Create the allowlisted publication derivative from the verified original campaign.
Private archive never copied into output. Offline only. Requires the documented environment.
"""
import argparse, hashlib, json, tempfile
from pathlib import Path
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED
import pandas as pd
from methods.prepare_mainnet_inputs import prepare, EXPECTED, PLAN, RELEASE, require

RPC_KEYS = ['window','region','hostname','slot','phase','pair']
RPC_FIELDS = RPC_KEYS + ['accepted','analysis_eligible','session_label','operator_label','cache_status','backend_contact','clock_bound_s','launch_lateness_ms','response_body_ns','attempt_ns','program_ns']
RTT_FIELDS = ['window','region','destination','sample','accepted','analysis_eligible','rtt_ms']

def sha(b): return hashlib.sha256(b).hexdigest()
def jbytes(x): return (json.dumps(x,indent=2,allow_nan=False)+'\n').encode()

def derive(archive, output):
    require(not output.exists(),'Output already exists')
    with tempfile.TemporaryDirectory() as t:
        tmp=Path(t)/'verified'; summary=prepare(archive,tmp)
        input_hash=sha((tmp/'model_inputs.npz').read_bytes())
    with ZipFile(archive) as z:
        r=pd.read_csv(z.open('analysis/rpc.csv')); d=pd.read_csv(z.open('analysis/rtt.csv')); p=json.loads(z.read('plan.json'))
    r['pair']=r.pair.fillna(-1).astype(int)
    r['session_label']=r.window.map(lambda w:f'W{w:02d}')
    # Stable equality labels across suppliers/windows; no identity mapping published.
    labels={x:f'OP{i+1:02d}' for i,x in enumerate(sorted(r.operator.unique()))}
    r['operator_label']=r.operator.map(labels)
    r['launch_lateness_ms']=(r.launch_epoch-r.scheduled_epoch)*1000
    schedule=[{k:(-1 if k=='pair' and x[k] is None else x[k]) for k in RPC_KEYS} for x in p['request_schedule']]
    design={'suppliers':p['selected_domains'],'regions':p['regions'],'windows':list(range(1,7)),'primary_pairs':list(range(1,9)),'rtt_samples':list(range(1,11)), 'rpc_schedule':schedule}
    provenance={'schema':'mainnet-public-v1','campaign':summary['campaign'],'original_archive_sha256':EXPECTED,'original_source_sha256':summary['source_sha256'],'original_plan_sha256':PLAN,'original_release_manifest_sha256':RELEASE,'model_inputs_sha256_reference':input_hash,'original_coverage':{'rpc':8928,'primary':4464,'rtt':57660,'repeat_pairs':1116},'original_validation':'Private input builder verified exact archive, lifecycle, original request IDs, scheduled keys, matched requests and repeat responses before projection. The derivative cannot independently verify omitted raw fields or cleanup.','transformations':['RPC allowlist excludes request IDs and JSON, results, endpoints, exact epoch times, chain heights, block age and actual session/operator identities. Pair sentinel -1 denotes no pair.','Relative launch lateness in ms is derived from original float-parsed timestamps. Session and operator labels preserve equality without publishing the mapping.','RTT allowlist excludes destination IP and absolute timestamps.','All original numerical timing values retained after identical source parser; CSV written at round-trip precision.','Schedule is an allowlisted projection of the frozen plan, without addresses or request templates.','No raw logs, AWS account/resource IDs, credentials, private keys or Terraform state are included.']}
    members={'rpc.csv':r[RPC_FIELDS].to_csv(index=False).encode(),'rtt.csv':d[RTT_FIELDS].to_csv(index=False).encode(),'design.json':jbytes(design),'provenance.json':jbytes(provenance)}
    members['manifest.json']=jbytes({k:sha(v) for k,v in members.items()})
    output.parent.mkdir(parents=True,exist_ok=True)
    with ZipFile(output,'x') as z:
        for n,b in members.items():
            info=ZipInfo(n,date_time=(2026,12,7,0,0,0));info.compress_type=ZIP_DEFLATED;info.external_attr=0o644<<16;z.writestr(info,b)
    print('Public derivative SHA-256:',sha(output.read_bytes()))

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--campaign',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args();derive(a.campaign,a.output)
