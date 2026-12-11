"""Compare a full run with retained science, and verify split and score accounting."""
import argparse
from collections import Counter
from itertools import product
import json
from pathlib import Path

import numpy as np

from independent_lad import affine_fit
from methods.replay_checks import REPLAY_ABS_TOL, compare_replay, is_best_oob_choice

REFERENCE = Path(__file__).resolve().parent / "reference"


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def load(path):
    return json.loads(path.read_text())


def numeric_match(a, b, atol=REPLAY_ABS_TOL):
    return np.allclose(a,b,rtol=0,atol=atol)


def fold_data(q, groups, row, si):
    """Select masks independently using explicit origin and raw session axes."""
    origin=list(q["regions"])
    n=len(origin)
    kind,label=row["kind"],row["fold"]
    if kind=="session":
        held=int(label)-1
        selected=[i for i in range(6) if i!=held]
        rtt=q["rtt_ms"][selected].transpose(1,2,0,3).reshape(n,n,-1)
        rpc=q["primary_ms"][si,...,0][:,selected,:].reshape(n,-1)
        return (np.median(rpc,axis=1),np.median(rtt,axis=2),
                q["T_session_ms"][si,:,held,0],q["D_session_ms"][held],list(range(n)))
    excluded=[label] if kind=="probe" else groups[label]
    train=np.array([x not in excluded for x in origin])
    indices=[origin.index(x) for x in excluded]
    return (q["T_pooled_ms"][si,train,0],q["D_pooled_ms"][train],
            q["T_pooled_ms"][si,indices,0],q["D_pooled_ms"][indices],indices)


def prediction(f, d):
    return f["alpha"] * d[:,f["sites"]].min(axis=1) + f["beta_ms"]


def validate_folds(q, validation, retained):
    names=q["suppliers"].tolist()
    labels=q["regions"].tolist()
    groups=validation["macro_regions"]
    require(sorted(sum(groups.values(),[]))==sorted(labels),"Macro regions fail partition check")
    expected=set((n,kind,label,k) for n,k in product(names,(1,2,3))
                 for kind,labs in (("probe",labels),("macro",groups),("session",list("123456")))
                 for label in labs)
    fresh={(r["supplier"],r["kind"],r["fold"],r["k"]):r for r in validation["folds"]}
    old={(r["supplier"],r["kind"],r["fold"],r["k"]):r for r in retained["folds"]}
    require(set(fresh)==set(old)==expected and len(expected)==450==len(validation["folds"]),"Fold inventory differs")
    max_err=0
    for key,r in fresh.items():
        t,d,test,cal,indices=fold_data(q,groups,r,names.index(key[0]))
        fit=r["train_fit"]
        require(r["test_indices"]==indices,"Wrong holdout indices")
        err=float(np.max(abs(np.array(r["predicted"])-np.array(old[key]["predicted"]))))
        max_err=max(max_err,err)
        require(err<=REPLAY_ABS_TOL,"Retained fold predictions differ")
        require(numeric_match(r["observed"],test) and numeric_match(r["predicted"],prediction(fit,cal)),
                "Wrong holdout response or calibration")
        train_loss=float(np.abs(t-prediction(fit,d)).sum())
        lp=affine_fit(t,d[:,fit["sites"]].min(axis=1))
        require(abs(train_loss-fit["loss"])<1e-5 and abs(lp[0]-fit["loss"])<1e-5,"Training split or fit differs")
        require(numeric_match(r["absolute_errors"],abs(test-prediction(fit,cal))),"Fold scores differ")
    for sm in validation["summary"]:
        data=[r["absolute_errors"] for r in fresh.values()
              if (r["supplier"],r["kind"],r["k"])==(sm["supplier"],sm["kind"],sm["k"])]
        require(sm["folds"]==len(data) and sm["n"]==sum(map(len,data)) and
                abs(sm["mae"]-np.mean(np.concatenate(data)))<1e-10,"Summary denominator or MAE differs")
    return max_err


def bootstrap_scores(q, roots):
    temporal=load(roots/"bootstrap.json")
    spatial=load(roots/"spatial_bootstrap.json")
    groups=[[q["regions"].tolist().index(x) for x in ls] for ls in spatial["macro"].values()]
    spatial=spatial["replicates"]
    counts={}
    for name,records in (("temporal",temporal),("spatial",spatial)):
        require(len(records)==len({r["replicate"] for r in records})==1000,"Expected 1,000 unique trials")
        hits=[Counter() for _ in range(3)]
        sites=[Counter() for _ in range(3)]
        eligible=0
        for r in records:
            if name=="temporal":
                omitted=sorted(set(range(6))-set(r["windows"]))
                require(len(r["windows"])==6,"Wrong temporal resample size")
            else:
                origins=[p for g in r["macro_draw"] for p in groups[g]]
                require(r["train"]==origins and len(r["macro_draw"])==len(groups),"Wrong spatial block expansion")
                omitted=sorted(set(range(len(q["regions"])))-set(origins))
            require(omitted==r["oob"],"Out-of-bag indices differ")
            eligible+=bool(omitted)
            for si,rec in enumerate(r["suppliers"]):
                sites[si][str(q["regions"][rec["fits"][0]["sites"][0]])]+=1
                if not omitted:
                    require(rec["oob_mae"] is None and rec["oob_k"] is None,"Empty holdout was scored")
                    continue
                if name=="temporal":
                    errs=[np.mean([np.mean(abs(q["T_session_ms"][si,:,j,0]-prediction(f,q["D_session_ms"][j]))) for j in omitted])
                          for f in rec["fits"]]
                else:
                    errs=[np.mean(abs(q["T_pooled_ms"][si,omitted,0]-prediction(f,q["D_pooled_ms"][omitted])))
                          for f in rec["fits"]]
                k=rec["oob_k"]
                require(numeric_match(errs,rec["oob_mae"]) and is_best_oob_choice(k,errs),
                        "Out-of-bag MAE or K differs")
                hits[si][k]+=1
        counts[name]={"draws":len(records),"eligible":eligible,"winners":hits,"conditional_k1_sites":sites}
    return counts


def reference_comparison(results):
    filenames=("bootstrap.json","spatial_bootstrap.json","sensitivity.json",
               "diagnostics.json","synthetic.json","mixture.json")
    equal = []
    uncertainty_checks = {}
    for name in filenames:
        expected = (REFERENCE/"uncertainty"/name).read_bytes()
        actual = (results/"uncertainty"/name).read_bytes()
        if actual == expected:
            equal.append(name)
            delta, ties = 0.0, 0
        else:
            delta, ties = compare_replay(json.loads(actual), json.loads(expected), name)
        uncertainty_checks[name] = dict(max_abs_numeric_difference=delta, equivalent_oob_ties=ties)
    old_res=load(REFERENCE/"optimisation/results.json")["results"]
    new_res=load(results/"optimisation/results.json")["results"]
    require(len(new_res)==len(old_res)==9,"Missing pooled fits")
    for old,new in zip(old_res,new_res):
        require((old["supplier"],old["k"])==(new["supplier"],new["k"]),"Wrong pooled fit key")
        label = f"optimisation {old['supplier']} K={old['k']}"
        compare_replay(new["exact"], old["exact"], f"{label}.exact")
        compare_replay(new["top10"], old["top10"], f"{label}.top10")
        for method in ("A", "B"):
            old_runs = old["algorithms"][method]["runs"]
            new_runs = new["algorithms"][method]["runs"]
            for i, (previous, fresh) in enumerate(zip(old_runs, new_runs, strict=True)):
                compare_replay(
                    {k: v for k, v in fresh.items() if k != "seconds"},
                    {k: v for k, v in previous.items() if k != "seconds"},
                    f"{label}.{method}[{i}]",
                )
        if new["C"]["status"]==old["C"]["status"]==0:
            require(abs(new["C"]["loss"]-old["C"]["loss"])<1e-5,"Fixed-alpha certified objective differs")
    return {
        "byte_equal_uncertainty_records":equal,
        "replay_numeric_abs_tolerance":REPLAY_ABS_TOL,
        "uncertainty_checks":uncertainty_checks,
        "algorithm_matches":{k:sum(r["algorithms"][k]["optimal_runs"] for r in new_res) for k in ("A","B")},
        "certified_fixed_alpha":sum(r["C"]["status"]==0 for r in new_res),
        "certified_grid":sum(r["status"]==0 for r in load(results/"optimisation/milp_grid.json")["solves"]),
    }


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--results",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    a=p.parse_args()
    state=load(a.results/"run_status.json")
    require(state["mode"]=="full_recompute" and state["status"]=="complete","Choose a completed fresh full run")
    require(state.get("weighting","absolute")=="absolute","The retained reference uses absolute weighting; relative runs cannot be compared to it")
    reference=REFERENCE/"optimisation/validation.json"
    fit_path=a.results/"optimisation/validation.json"
    report=reference_comparison(a.results)
    with np.load(a.results/"inputs/model_inputs.npz",allow_pickle=False) as archive:
        q={name:archive[name] for name in archive.files}
    report["max_retained_fold_pred_gap_ms"]=validate_folds(q,load(fit_path),load(reference))
    report["bootstrap_counts"]=bootstrap_scores(q,a.results/"uncertainty")
    a.output.write_text(json.dumps(report,indent=2,allow_nan=False)+"\n")
    print("PASS: retained science, 450 independently checked split objectives, and all bootstrap scores")

if __name__=="__main__":
    main()
