"""Controlled London–Virginia examples with explicitly defined routing."""
import argparse
from collections import Counter
import csv
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parent / "methods"))
from fast_fit import fit, predict
from weighting import score, weights_for

SEED=2026121003
SCENARIOS = {
    "london_only": (0, 0, False, 0),
    "nearest_london_virginia": (8, 0, False, 0),
    "virginia_minority": (2, 0, False, 0),
    "virginia_extra_overhead": (8, 130, False, 0),
    "shared_london_ingress": (8, 0, True, 0),
    "nearest_with_shared_path_error": (8, 0, False, 35),
}


def generate(matrix, seed, sites, scenario, shared_pattern):
    """Return synthetic (session, origin, call) latency and actual Virginia share."""
    count, overhead, ingress, error_scale = scenario
    rng=np.random.default_rng(seed)
    sample_count=8
    values=np.zeros((len(matrix),matrix.shape[1],sample_count))
    routed=0
    for w, D in enumerate(matrix):
        routes=np.zeros_like(values[w],dtype=int)
        for p in np.flatnonzero(D[:,sites[1]] < D[:,sites[0]]):
            routes[p,rng.choice(sample_count,size=count,replace=False)]=1
        routed+=int(routes.sum())
        if ingress:
            # Ingress controls the origin-dependence. Backend location adds a
            # processing/forwarding constant common to probes that use it.
            path = D[:,sites[0],None] + np.zeros_like(routes)
            site_delay=30*routes
        else:
            path=D[np.arange(len(D))[:,None],np.asarray(sites)[routes]]
            site_delay=overhead*routes
        trend = error_scale * shared_pattern[:,None]
        noise=rng.normal(0,8,routes.shape)
        values[w]=3.5*path+100+site_delay+trend+noise
    return values,routed/values.size


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs",type=Path,required=True)
    parser.add_argument("--results",type=Path,required=True)
    args=parser.parse_args()
    args.results.mkdir(parents=True,exist_ok=True)
    q=np.load(args.inputs,allow_pickle=False)
    labels=q["regions"].tolist()
    sites=[labels.index("eu-west-2"),labels.index("us-east-1")]
    pattern=q["D_pooled_ms"][:,sites[0]]-q["D_pooled_ms"].T[:,sites[0]]
    pattern=(pattern-np.mean(pattern))/np.std(pattern)
    true=sorted(sites)
    rows=[]
    for case,(name,scenario) in enumerate(SCENARIOS.items()):
        for trial in range(24):
            y,share=generate(q["D_session_ms"],np.random.SeedSequence([SEED,case,trial]),sites,scenario,pattern)
            held=trial%6
            train=np.arange(6)!=held
            D=np.median(q["rtt_ms"][train],axis=(0,3))
            for quantile in (.10,.50):
                observed=np.quantile(y[train].transpose(1,0,2).reshape(len(labels),-1),quantile,axis=1)
                test=np.quantile(y[held],quantile,axis=1)
                fits=[fit(observed,D,k,w=weights_for(observed)) for k in (1,2,3)]
                errors=[score(test,predict(model,q["D_session_ms"][held])) for model in fits]
                k=int(np.argmin(errors))+1
                selected=fits[k-1]["sites"]
                rows.append(dict(scenario=name,trial=trial,held_window=held+1,profile_quantile=quantile,virginia_share=share,
                                 selected_k=k,selected_sites=";".join(labels[i] for i in selected),
                                 exact_london_virginia=selected==true,contains_virginia=sites[1] in selected,
                                 mae_k1=errors[0],mae_k2=errors[1],mae_k3=errors[2]))
    with (args.results/"routing_stress.csv").open("w",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    summary=[]
    for name in SCENARIOS:
        for quantile in (.10,.50):
            cell=[r for r in rows if (r["scenario"],r["profile_quantile"])==(name,quantile)]
            ct=Counter(r["selected_k"] for r in cell)
            summary.append(dict(scenario=name,profile_quantile=quantile,n=len(cell),
                                mean_virginia_share=np.mean([r["virginia_share"] for r in cell]),
                                k1=ct[1],k2=ct[2],k3=ct[3],
                                exact_london_virginia=sum(r["exact_london_virginia"] for r in cell),
                                contains_virginia=sum(r["contains_virginia"] for r in cell)))
    with (args.results/"routing_stress_summary.csv").open("w",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=list(summary[0]))
        writer.writeheader()
        writer.writerows(summary)
    print(f"PASS: {len(rows)} scoring records for {len(SCENARIOS)*24} model stress trials")

if __name__=="__main__":
    main()
