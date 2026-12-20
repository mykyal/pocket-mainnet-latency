"""All scores use observed medians, with an equal vote per held session."""
import csv
import numpy as np

from .inputs import NAMES, REGIONS, GROUPS, median, require
from .model import split, solve, sets, score, OBJECTIVES

N = len(REGIONS)
R = np.arange(N)
HK = REGIONS.index('ap-east-1')
SPAIN = REGIONS.index('eu-south-2')
MX = REGIONS.index('mx-central-1')
PACIFIC = [REGIONS.index(r) for r in ('us-west-1', 'ap-southeast-2', 'us-west-2')]


def ranks(x):
    # Average ranks for ties. Positions start at zero, irrelevant to correlation.
    return np.array([np.sum(x < a) + .5*(np.sum(x == a)-1) for a in x])


def summary(errors):
    e = np.asarray(errors)
    return dict(mae=e[:, 0].mean(), mape=e[:, 1].mean(), folds=e)


def describe(c, s):
    a = c.rpc[s]
    means = np.nansum(a, (0, 2)) / np.maximum(1, np.isfinite(a).sum((0, 2)))
    mid = median(a, (0, 2))
    good = a[np.isfinite(a)]
    slow = a > 1000
    x = dict(median=mid, mean=means, n=np.isfinite(a).sum((0, 2)),
             sessions=median(a, 2), raw=a, eligible=c.eligible[s], full=c.full[s],
             slow=slow.sum(), slow_regions=slow.any((0, 2)).sum(),
             by_session=slow.sum((1, 2)), total=len(good), p99=np.quantile(good, .99),
             peak=good.max(), time_share=100*a[slow].sum()/good.sum(),
             trimmed_shift=np.nanmax(abs(median(np.where(slow, np.nan, a), (0, 2))-mid)))
    if c.label == 'warm':
        controls = {ph: [] for ph in ('chain', 'known', 'repeat', 'block')}
        slow_details = []
        for r in c.attempts:
            if r['supplier'] != NAMES[s] or r['state'] != 'reply':
                continue
            t, acq = float(r['latency_ms']), float(r['acquire_ms'])
            if r['eligible'] == 'True' and t > 1000:
                slow_details.append([REGIONS.index(r['region']), int(r['window']),
                                     int(r['sample']), t, acq])
            if r['region'] == REGIONS[HK] and r['phase'] != 'primary':
                ph = r['phase'].split('_')[0]
                controls[ph].append(t-acq if ph == 'chain' else t)
        x.update(hk={ph: median(v) if v else None for ph, v in controls.items()},
                 hk_values=controls, events=slow_details)
    return x


def study(c, folder):
    """Fit from attempts. Read published fit tables only for subsequent checks."""
    name = c.label
    descriptive = [describe(c, s) for s in range(len(c.rpc))]
    medians = np.array([x['median'] for x in descriptive])
    result = dict(digest=c.digest, suppliers=descriptive, tcp_count=np.isfinite(c.tcp).sum(),
                  eligible=c.eligible.sum(), complete=(c.eligible & c.full).sum(),
                  tcp=median(c.tcp, (0, 3)), tcp_sessions=median(c.tcp, 3),
                  correlation=np.corrcoef([ranks(x) for x in medians]))
    with (folder/f'{name}_predictions.csv').open('w', newline='') as fp:
        log = csv.writer(fp, lineterminator='\n')
        log.writerow(['design','supplier','objective','k','session','group','origin',
                      'references','scale','intercept_ms','observed_ms','predicted_ms'])
        for s, x in enumerate(descriptive):
            print('Fitting', name, NAMES[s], flush=True)
            pooled = split(c, s)
            folds = [split(c, s, h) for h in range(6)]
            x['models'] = {}
            for objective in OBJECTIVES:
                models = []
                for k in (1, 2, 3):
                    fit = pooled.fit(k, objective)
                    regular = evaluate(folds, s, k, objective, log)
                    regular.update(sites=fit.sites, scale=fit.alpha, intercept=fit.beta,
                                   loss=fit.loss, pooled=fit.predict(pooled.paths))
                    if name == 'warm':
                        regular['blocked'] = evaluate(folds, s, k, objective, log, blocked=True)
                    models.append(regular)
                x['models'][objective] = models
            if name == 'warm':
                x['checks'] = contrasts(c, s, folds)
                x['weights'] = dict(mean=1/pooled.avg, median=1/pooled.y)
                x['training'] = pooled.y

    return result


def evaluate(folds, s, k, objective, log, blocked=False):
    cases = GROUPS if blocked else {'all': []}
    errors, fits, held = [], [], []
    for h, f in enumerate(folds):
        pred = np.full(N, np.nan)
        require(f.test.sum() >= 16, 'Insufficient held origins')
        for group, omitted in cases.items():
            test = f.test & np.isin(R, omitted) if blocked else f.test
            fit = f.fit(k, objective, omitted)
            pred[test] = fit.predict(f.test_paths)[test]
            fits.append(fit.sites)
            for i in R[test]:
                log.writerow(['group+session' if blocked else 'session', NAMES[s], objective,
                              k, h+1, group, REGIONS[i], ' '.join(REGIONS[j] for j in fit.sites),
                              fit.alpha, fit.beta, f.target[i], pred[i]])
        require(np.isfinite(pred[f.test]).all(), 'Prediction gap')
        errors.append(score(f.target[f.test], pred[f.test]))
        held.append(pred)
    out = summary(errors)
    out.update(predictions=held, selected=fits)
    return out


def contrasts(c, s, folds):
    checks = {}
    # Training-only changes. Omitted origins are removed from scoring as well.
    cases = {'controls': [split(c, s, h, complete=True) for h in range(6)],
             'trim': [split(c, s, h, trim=True) for h in range(6)],
             'forward': [split(c, s, h, forward=True) for h in range(3, 6)],
             'free': folds, 'fixed': folds, 'noMexico': folds, 'dropThree': folds}
    for case, parts in cases.items():
        results = []
        for k in (1, 2):
            params = {}
            if case == 'noMexico':
                params['allowed'] = sets(N, k)[(sets(N, k) != MX).all(1)]
            if case == 'free':
                params['lo'] = 0.
            if case == 'fixed':
                params['hi'] = 1.
            omit = PACIFIC if case == 'dropThree' else []
            errors, refs, scales = [], [], []
            for f in parts:
                test = f.test & ~np.isin(R, omit)
                require(test.sum() >= 16, 'Insufficient test origins for '+case)
                fit = f.fit(k, omit=omit, **params)
                errors.append(score(f.target[test], fit.predict(f.test_paths)[test]))
                refs.append(fit.sites)
                scales.append(fit.alpha)
            results.append(dict(**summary(errors), sites=refs, scales=scales))
        checks[case] = results
    for case, parts in [('lookup', folds), ('past', cases['forward'])]:
        checks[case] = summary([score(f.target[f.test], f.y[f.test]) for f in parts])
    checks['fastest'] = [int(np.nanargmin(np.where(f.train, f.y, np.nan))) for f in folds]
    omissions, spain, predictions, fast_errors = [], [], [], []
    for h, f in enumerate(folds):
        rest = []
        held = np.full((2, N), np.nan)
        for j in R:
            test = f.test & (R != j)
            pair = []
            for k in (1, 2):
                fit = f.fit(k, omit=[j])
                pred = fit.predict(f.test_paths)
                pair.append(score(f.target[test], pred[test]))
                if f.test[j]:
                    held[k-1, j] = pred[j]
            rest.append(pair)
        omissions.append(rest)
        predictions.append([score(f.target[f.test], p[f.test]) for p in held])
        spain.append(100*abs(held[:, SPAIN]-f.target[SPAIN])/f.target[SPAIN])
        fast_pred = np.full(N, np.nan)
        for group in GROUPS.values():
            train = f.train & ~np.isin(R, group)
            site = int(np.argmin(np.where(train, f.y, np.inf)))
            fit = f.fit(1, omit=group, allowed=[[site]])
            fast_pred[group] = fit.predict(f.test_paths)[group]
        fast_errors.append(score(f.target[f.test], fast_pred[f.test]))
    checks.update(omitted=np.mean(omissions, 0), spain=np.nanmean(spain, 0),
                  held_origin=np.mean(predictions, 0), fast_block=summary(fast_errors))
    return checks


def calibration(target, reference):
    """Fixed out-of-campaign calibration matrix against known TCP destinations."""
    d = median(reference.tcp, (0, 3))
    results = []
    for j in R:
        pairs, sites = [], []
        for h in range(6):
            raw = target.tcp[np.arange(6) != h, :, j, :]
            y = median(raw, (0, 2))
            avg = np.nansum(raw, (0, 2)) / np.maximum(1, np.isfinite(raw).sum((0,2)))
            actual = median(target.tcp[h, :, j, :], 1)
            train = np.isfinite(y) & (R != j)
            test = train & np.isfinite(actual)
            require(test.sum() >= 16, "Insufficient TCP targets for calibration")
            scores = []
            for k in (1, 2):
                fit = solve(y[train], d[train], 1/avg[train], k)
                if k == 1:
                    sites.append(fit.sites[0])
                scores.append(score(actual[test], fit.predict(d)[test]))
            pairs.append(scores)
        results.append(dict(selected=sites, correct=sites.count(j), scores=np.mean(pairs, 0)))
    return results


def worked_example(c, result):
    """Trace one held prediction and reconcile all 31 contributions to QSpider's gain."""
    index = NAMES.index('QSpider')
    x = result['suppliers'][index]
    first, second = x['models']['inverse_mean'][:2]
    p, q = np.array(first['predictions']), np.array(second['predictions'])
    actual = x['sessions']
    count = np.isfinite(p).sum(1, keepdims=True)
    gain = np.nansum((abs(p-actual)-abs(q-actual))/actual * 100/count, axis=0)/len(p)
    require(abs(gain.sum() - (first['mape']-second['mape'])) < 1e-9, 'Contribution mismatch')

    # Hold out session 1 for every origin before looking at the Mexico row.
    part = split(c, index, 0)
    details = []
    for k, model in enumerate((first,second), 1):
        fit = part.fit(k)
        value = float(fit.predict(part.test_paths)[MX])
        require(abs(value-model['predictions'][0][MX]) < 1e-9, 'Worked example drift')
        details.append(dict(sites=fit.sites, scale=fit.alpha, intercept=fit.beta,
                            tcp=min(part.test_paths[MX, list(fit.sites)]), prediction=value))
    return dict(gain_pp=gain, training_median=part.y[MX], training_mean=part.avg[MX],
                mexico=details, virginia_samples=c.tcp[0, MX, first['selected'][0][0]])


def compare(original, warm):
    a = np.array([x['median'] for x in original['suppliers']])
    b = np.array([x['median'] for x in warm['suppliers']])
    i, j = REGIONS.index('ap-southeast-1'), REGIONS.index('ap-southeast-5')
    d = warm['tcp']
    changes = 100*(1-b[:3]/a)
    return dict(changes=changes, reduction=median(changes), lower=int((changes > 0).sum()),
                rank=[np.corrcoef(ranks(u), ranks(v))[0, 1] for u, v in zip(a, b)],
                maxdiff=np.nanmax(abs(d[i]-d[j])), gap=b[:, j]-b[:, i])
