"""Offline audit of fingerprint similarity, London site preference and American tails."""
import argparse
from collections import Counter
import csv
from itertools import combinations
import json
from pathlib import Path
import sys

import numpy as np
from scipy.optimize import minimize
from scipy.stats import spearmanr

from independent_lad import LOSS_TOL_MS, affine_fit, exhaustive

sys.path.insert(0, str(Path(__file__).resolve().parent / "methods"))
from weighting import RELATIVE, weights_for

SUPPLIERS = ("Easy2Stake", "Kalorius", "NodeFleet")



def write_csv(path, rows):
    with path.open("w", newline="") as dest:
        writer = csv.DictWriter(dest, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def huber_fit(y, d, weights, *, delta=50):
    """Huber loss in ms² with constrained affine coefficients."""
    # Scale alpha in the optimiser so its coordinate is similar to beta.
    x = d / 100
    def evaluate(parameters):
        e = y - parameters[0] * x - parameters[1]
        clipped = np.clip(e, -delta, delta)
        cost = weights @ (0.5 * clipped**2 + delta * (np.abs(e) - np.abs(clipped)))
        gradient = -np.array([weights @ (clipped * x), weights @ clipped])
        return cost, gradient
    fit = minimize(evaluate, [300, 40], jac=True,
                   bounds=[(100, 400), (0, None)], method="L-BFGS-B",
                   options={"ftol": 1e-13, "gtol": 1e-7})
    if not fit.success:
        raise RuntimeError(f"Huber fit failed: {fit.message}")
    return float(fit.fun), float(fit.x[0] / 100), float(fit.x[1])


def one_site(y, matrix, labels, weights, *, objective="LAD", alpha=(1, 4), beta=(0, None)):
    """Score every column. Report objective and ordinary MAE regardless of weights."""
    rankings = []
    for i, label in enumerate(labels):
        d = matrix[:, i]
        if objective == "LAD":
            loss, a, b = affine_fit(y, d, weights=weights, alpha=alpha, beta=beta)
        elif objective == "Huber50":
            loss, a, b = huber_fit(y, d, weights)
        else:
            raise ValueError(f"Unknown objective {objective}")
        pred = a * d + b
        rankings.append(dict(site=label, alpha=a, beta_ms=b, loss_per_weight=loss/sum(weights),
                             mae_ms=float(np.mean(abs(y-pred))), predictions=pred))
    return sorted(rankings, key=lambda x: (x["loss_per_weight"], x["site"]))


def sensitivity(T, D, labels, groups, macro):
    n = len(labels)
    full = np.ones(n, bool)
    group_sizes = Counter(groups)
    macro_weights = np.array([1 / group_sizes[g] for g in groups])
    exclusions = {f"drop_{x}": [x] for x in labels}
    exclusions.update({f"drop_group_{g}": rs for g, rs in macro.items()})
    exclusions["drop_Europe"] = [x for x in labels if x.startswith("eu-")]
    exclusions["drop_Asia-Pacific"] = [x for x in labels if x.startswith("ap-")]
    # "relative" weights are resolved per supplier as 1 / observed latency.
    base = "relative" if RELATIVE else np.ones(n)
    variants = [
        ("baseline", full, D, base, {}),
        ("absolute_error", full, D, np.ones(n), {}),
        ("relative_error", full, D, "relative", {}),
        ("equal_macro_weight", full, D, macro_weights, {}),
        ("Huber50", full, D, np.ones(n), {"objective":"Huber50"}),
        ("alpha_0.5_6", full, D, np.ones(n), {"alpha":(0.5, 6)}),
        ("alpha_1_3", full, D, np.ones(n), {"alpha":(1, 3)}),
        ("alpha_1_2", full, D, np.ones(n), {"alpha":(1, 2)}),
        ("beta_free", full, D, np.ones(n), {"beta":(None, None)}),
        ("beta_zero", full, D, np.ones(n), {"beta":(0, 0)}),
        ("symmetric", full, (D+D.T)/2, np.ones(n), {}),
        ("reverse", full, D.T, np.ones(n), {}),
    ]
    variants.extend((key, ~np.isin(labels, drop), D, base, {})
                    for key, drop in exclusions.items())
    rows, details, rank_rows = [], [], []
    for s, y in enumerate(T):
        for name, keep, matrix, weights, kwargs in variants:
            if isinstance(weights, str):
                weights = 1 / y
            result = one_site(y[keep], matrix[keep], labels, weights[keep], **kwargs)
            by = {r["site"]:r for r in result}
            ln, fr = (by[r] for r in ("eu-west-2", "eu-central-1"))
            rows.append(dict(supplier=SUPPLIERS[s], variant=name, n=int(keep.sum()),
                             objective=kwargs.get("objective","LAD"),
                             winner=result[0]["site"], runner_up=result[1]["site"],
                             winner_loss=result[0]["loss_per_weight"],
                             runner_up_loss=result[1]["loss_per_weight"],
                             london_loss=ln["loss_per_weight"], frankfurt_loss=fr["loss_per_weight"],
                             frankfurt_minus_london=fr["loss_per_weight"]-ln["loss_per_weight"]))
            if name != "baseline":
                continue
            for i, r in enumerate(result, 1):
                rank_rows.append({"supplier":SUPPLIERS[s], "rank":i, **{k:v for k,v in r.items() if k != "predictions"}})
            # Check stability of candidate labels, using an unrelated index order.
            permutation = np.random.default_rng(20261210).permutation(n)
            perm_labels = np.array(labels)[permutation].tolist()
            perm_ranks = one_site(y, matrix[:,permutation], perm_labels, weights)
            for a, b in zip(result, perm_ranks):
                if abs(a["loss_per_weight"]-b["loss_per_weight"]) > 1e-8:
                    raise AssertionError("Candidate permutation changed the objective")
                if abs(a["loss_per_weight"]-result[0]["loss_per_weight"]) > 1e-8:
                    continue
                if a["site"] != b["site"]:
                    raise AssertionError("Candidate permutation changed the winner")
            for i, label in enumerate(labels):
                le, fe = abs(y[i]-ln["predictions"][i]), abs(y[i]-fr["predictions"][i])
                details.append(dict(supplier=SUPPLIERS[s], region=label, macro=groups[i],
                                    observed_ms=y[i], london_pred_ms=ln["predictions"][i],
                                    frankfurt_pred_ms=fr["predictions"][i], london_error_ms=le,
                                    frankfurt_error_ms=fe, frankfurt_minus_london_ms=fe-le))
    return rows, details, rank_rows


def fingerprint(T, D, session, raw, labels, details):
    pairs = list(combinations(range(3),2))
    residuals = T - np.array([[r["london_pred_ms"] for r in details if r["supplier"]==s] for s in SUPPLIERS])
    # The same reference column serves as a common London trend covariate.
    london = labels.index("eu-west-2")
    trend = np.c_[np.ones(len(labels)), D[:,london]]
    remainder = T - (trend @ np.linalg.lstsq(trend,T.T,rcond=None)[0]).T
    common = residuals.mean(axis=0)
    pooled_diff = T - T[0]
    r = np.corrcoef(T)
    by_session = [np.corrcoef(session[:,:,w]).tolist() for w in range(6)]
    ranks = spearmanr(T.T,axis=0).statistic
    ranks_per_session = [spearmanr(session[:,:,w].T,axis=0).statistic.tolist() for w in range(6)]
    centred = raw - np.median(raw,axis=3)[:,:,:,None]
    return {
        "pairs": [[SUPPLIERS[a],SUPPLIERS[b]] for a,b in pairs],
        "pearson":r.tolist(),"spearman":ranks.tolist(),
        "pearson_by_session":by_session,"spearman_by_session":ranks_per_session,
        "london_column_ols_residual_pearson":np.corrcoef(remainder).tolist(),
        "separate_london_lad_residual_pearson":np.corrcoef(residuals).tolist(),
        "within_cell_centered_by_pair_pearson":np.corrcoef(centred.reshape(3,-1)).tolist(),
        "common_residual_rms_ms":float(np.sqrt(np.mean(common**2))),
        "supplier_specific_residual_rms_ms":np.sqrt(np.mean((residuals-common)**2,axis=1)).tolist(),
        "pair_difference_median_ms":[float(np.median(T[b]-T[a])) for a,b in pairs],
        "pair_difference_range_ms":[[float(np.min(T[b]-T[a])),float(np.max(T[b]-T[a]))] for a,b in pairs],
        "regions":labels,
        "london_lad_residuals_ms":residuals.tolist(),
        "common_residual_ms":common.tolist(),
        "supplier_specific_residual_ms":(residuals-common).tolist(),
        "difference_vs_easy2stake_ms":pooled_diff.tolist(),
    }


def american_tails(raw, D, labels):
    y = raw.reshape(3,len(labels),-1)
    america = [i for i,l in enumerate(labels) if l.startswith(("us-","ca-","mx-","sa-"))]
    london, virginia = (labels.index(x) for x in ("eu-west-2","us-east-1"))
    america_rows, session_rows, lower = [], [], []
    for s, obs in enumerate(y):
        for p in america:
            values = np.sort(obs[p])
            gap = int(np.argmax(np.diff(values)))
            q = dict(zip(("p10","p25","median","p75","p90"),np.quantile(values,[.1,.25,.5,.75,.9])))
            america_rows.append(dict(supplier=SUPPLIERS[s],region=labels[p],n=len(values),
                                     min_ms=values.min(),max_ms=values.max(),**q,
                                     biggest_gap_ms=values[gap+1]-values[gap],gap_lower_n=gap+1,
                                     gap_first_ms=values[gap],gap_second_ms=values[gap+1],
                                     n_under_150ms=int(np.sum(values<150)),
                                     tcp_london_ms=D[p,london],tcp_virginia_ms=D[p,virginia]))
            for w, vals in enumerate(raw[s,p],1):
                session_rows.append(dict(supplier=SUPPLIERS[s],region=labels[p],session=w,n=len(vals),
                                         min_ms=vals.min(),median_ms=float(np.median(vals)),max_ms=vals.max(),
                                         n_under_150ms=int(np.sum(vals<150))))
        for quantile in (.1,.25,.5):
            profile = np.quantile(obs,quantile,axis=1)
            for k in (1,2):
                loss, winners = exhaustive(profile,D,k)
                best = winners[0][0]
                lower.append(dict(supplier=SUPPLIERS[s],profile_quantile=quantile,k=k,
                                  sites=";".join(sorted(labels[i] for i in best)),mae_ms=loss/len(labels),
                                  tied_models=len(winners)))
    return america_rows, session_rows, lower


def independent_benchmark(T, D, labels, legacy):
    rows = []
    rng = np.random.default_rng(76017)
    permutation = rng.permutation(len(labels))
    for name, t, legacy_name in zip(SUPPLIERS,T,dict.fromkeys(x["supplier"] for x in legacy)):
        for k in (1,2,3):
            # Audit all K simultaneously for candidate ordering by enumerating permuted columns.
            old = next(row for row in legacy if (row["supplier"],row["k"])==(legacy_name,k))
            loss, fits = exhaustive(t,D[:,permutation],k,weights=weights_for(t))
            sites = sorted([tuple(sorted(labels[permutation[i]] for i in ix)) for ix,_ in fits])
            advertised = tuple(sorted(labels[i] for i in old["exact"]["sites"]))
            error = abs(loss-old["exact"]["loss"])
            if error > LOSS_TOL_MS or advertised not in sites:
                raise AssertionError((name,k,loss,old["exact"],sites))
            match = next(f for ix,f in fits if tuple(sorted(labels[permutation[i]] for i in ix))==advertised)
            rows.append(dict(supplier=name,k=k,subsets=len(list(combinations(labels,k))),
                             independent_loss_ms=loss,retained_loss_ms=old["exact"]["loss"],
                             absolute_error_ms=error,alpha=match[1],beta_ms=match[2],
                             optimal_sets=[list(x) for x in sites]))
    return rows


def figures(output, labels, T, session, raw, fp, decomp):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.size": 10, "axes.spines.top":False, "axes.spines.right":False,
                         "figure.dpi":145,"font.family":"DejaVu Sans"})
    colors = ("#176153","#436aa2","#b35b39")
    order = np.argsort(T[0])
    sites = np.array(labels)[order]
    fig, axes=plt.subplots(2,1,figsize=(11,6.8),sharex=True,layout="constrained")
    for i,(name,c) in enumerate(zip(SUPPLIERS,colors)):
        axes[0].plot(T[i,order],marker="o",ms=3,lw=1.6,label=name,color=c)
        if i:
            axes[1].plot(T[i,order]-T[0,order],marker="o",ms=3,lw=1.6,label=f"{name} − Easy2Stake",color=c)
    axes[0].set(ylabel="Pooled median (ms)",title="Three global latency fingerprints")
    axes[0].legend(frameon=False,ncols=3)
    axes[1].set(ylabel="Median difference (ms)",xticks=range(len(sites)),xticklabels=sites)
    axes[1].tick_params(axis="x",rotation=66)
    axes[1].axhline(0,color="#a7a8a5",lw=.8)
    axes[1].legend(frameon=False)
    fig.savefig(output/"fingerprints.png")
    plt.close(fig)

    fig, axes=plt.subplots(2,2,figsize=(11.8,8),layout="constrained")
    for i in (1,2):
        values=session[i]-session[0]
        ax=axes[0,i-1]
        image=ax.imshow(values[order],aspect="auto",vmin=-28,vmax=28,cmap="RdBu_r")
        ax.set(title=f"{SUPPLIERS[i]} − Easy2Stake (ms)",xticks=range(6),xticklabels=range(1,7),
               xlabel="Session",yticks=range(0,31,3),yticklabels=sites[::3])
        fig.colorbar(image,ax=ax,shrink=.75,label="Colour limits ±28 ms")
    ax=axes[1,0]
    xx=np.arange(3)
    for i,(a,b) in enumerate(combinations(range(3),2)):
        vals=[fp[key][a][b] for key in ("pearson","london_column_ols_residual_pearson","separate_london_lad_residual_pearson")]
        ax.bar(xx+(i-1)*.24,vals,width=.23,color=colors[i],label=f"{SUPPLIERS[a]} / {SUPPLIERS[b]}")
    ax.set(ylim=(0,1.06),xticks=xx,xticklabels=("Raw","London trend\nremoved (OLS)","London fit\nresidual (LAD)"),ylabel="Pearson r",title="Similarity after geographical adjustment")
    ax.legend(frameon=False,fontsize=7)
    ax=axes[1,1]
    ax.plot(np.array(fp["common_residual_ms"])[order],label="Common mean residual",lw=2,color="#282b2a")
    for x,c,name in zip(fp["supplier_specific_residual_ms"],colors,SUPPLIERS):
        ax.plot(np.array(x)[order],label=name,color=c,lw=1.1)
    ax.axhline(0,color="#a7a8a5",lw=.8)
    ax.set(ylabel="Residual component (ms)",title="Common and supplier-specific deviations",
           xticks=range(0,31,5),xticklabels=sites[::5])
    ax.tick_params(axis="x",rotation=35)
    ax.legend(frameon=False,fontsize=7,ncols=2)
    fig.savefig(output/"shared-patterns.png")
    plt.close(fig)

    fig,axes=plt.subplots(3,1,figsize=(11.5,7.7),sharex=True,layout="constrained")
    for ax,name in zip(axes,SUPPLIERS):
        vals=np.array([r["frankfurt_minus_london_ms"] for r in decomp if r["supplier"]==name])[order]
        ax.bar(sites,vals,color=np.where(vals>=0,"#176153","#b35b39"),width=.77)
        ax.axhline(0,color="#646461",lw=.8)
        ax.set(ylabel="Error gap (ms)",title=f"{name} · sum {vals.sum():.1f} ms")
    axes[-1].tick_params(axis="x",rotation=66)
    fig.suptitle("Frankfurt minus London absolute error · positive bars favour London")
    fig.savefig(output/"london-frankfurt.png")
    plt.close(fig)

    america = [i for i,l in enumerate(labels) if l.startswith(("us-","ca-","mx-","sa-"))]
    fig,axes=plt.subplots(2,1,figsize=(11.2,7.6),layout="constrained")
    rng = np.random.default_rng(410)
    for idx,(x,c,name) in enumerate(zip(raw,colors,SUPPLIERS)):
        for j,p in enumerate(america):
            axes[0].scatter(j+(idx-1)*.23+rng.uniform(-.06,.06,size=48),x[p].ravel(),
                            s=7,alpha=.42,color=c,label=name if j==0 else None)
        vi=labels.index("us-east-1")
        axes[1].plot(range(1,7),np.median(x[vi],axis=1),marker="o",color=c,label=name)
    axes[0].set(xticks=range(len(america)),xticklabels=[labels[p] for p in america],ylabel="Primary RPC (ms)",
                title="All primary observations from the eight American probes")
    axes[0].axhline(150,lw=.8,ls="--",color="#aaa",label="150 ms descriptive threshold")
    axes[0].legend(ncols=4,frameon=False,fontsize=8)
    axes[1].set(xticks=range(1,7),xlabel="Session",ylabel="Cell median (ms)",title="Northern Virginia · session medians")
    axes[1].legend(ncols=3,frameon=False,fontsize=8)
    fig.savefig(output/"american-latencies.png")
    plt.close(fig)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=False)
    with np.load(args.results/"inputs/model_inputs.npz",allow_pickle=False) as q:
        labels=q["regions"].tolist()
        T=q["T_pooled_ms"][:,:,0]
        D=q["D_pooled_ms"]
        session=q["T_session_ms"][:,:,:,0]
        raw=q["primary_ms"][:,:,:,:,0]
    ref=json.loads((args.results/"optimisation/results.json").read_text())
    val=json.loads((args.results/"optimisation/validation.json").read_text())
    macro=val["macro_regions"]
    if sorted(sum(macro.values(),[]))!=sorted(labels):
        raise ValueError("Macro-regions must partition the study origins")
    group=[next(g for g,members in macro.items() if r in members) for r in labels]
    variants, decomp, rank_rows=sensitivity(T,D,labels,group,macro)
    for name,rows in (("london_sensitivity",variants),("london_frankfurt",decomp),("one_site_rankings",rank_rows)):
        write_csv(args.output/f"{name}.csv",rows)
    fp=fingerprint(T,D,session,raw,labels,decomp)
    (args.output/"fingerprints.json").write_text(json.dumps(fp,indent=2)+"\n")
    series=[dict(supplier=name,region=r,session=w+1,pooled_ms=T[i,p],session_median_ms=session[i,p,w])
            for i,name in enumerate(SUPPLIERS) for p,r in enumerate(labels) for w in range(6)]
    write_csv(args.output/"session_fingerprints.csv",series)
    figures(args.output,labels,T,session,raw,fp,decomp)
    for name,rows in zip(("america_latency","america_session_latency","lower_tail_sites"),american_tails(raw,D,labels)):
        write_csv(args.output/f"{name}.csv",rows)
    benchmark=independent_benchmark(T,D,labels,ref["results"])
    (args.output/"independent_benchmark.json").write_text(json.dumps(benchmark,indent=2)+"\n")
    print(f"PASS: {sum(x['subsets'] for x in benchmark)} independent LP fits, labelled permutation, one-site perturbations and fingerprint diagnostics")

if __name__=="__main__":
    main()
