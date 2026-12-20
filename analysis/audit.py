"""Reference tables are read after estimation and never used as inputs to the models."""
from collections import defaultdict
import csv
import gzip
import numpy as np

from .inputs import ROOT, NAMES, REGIONS, GROUPS, require, rows, sha
from .model import split, score

SPAIN = REGIONS.index('eu-south-2')


def audit_warm(c, result):
    """The archive holds many derived numbers. None enters the estimator."""
    count = 0
    for r in rows(c.files, 'held_predictions'):
        s, i, h = NAMES.index(r['supplier']), REGIONS.index(r['origin']), int(r['held'])-1
        x = result['suppliers'][s]
        est = x['models'][r['objective']][int(r['k'])-1]
        require(abs(est['predictions'][h][i] - float(r['predicted_ms'])) < 1e-7 and
                abs(x['sessions'][h, i] - float(r['observed_ms'])) < 1e-7, 'Held prediction drift')
        count += 1
    require(count == 6660, 'Held coverage changed')
    reference = rows(c.files, 'pooled') + rows(c.files, 'scores')
    for r in reference:
        s, h, k = NAMES.index(r['supplier']), int(r['held']), int(r['k'])
        variant = r['variant']
        f = split(c, s, h-1 if h else None, complete=variant == 'complete_controls')
        omit = [SPAIN] if variant == 'omit_spain' else []
        fit = f.fit(k, r['objective'], omit)
        require(' '.join(REGIONS[j] for j in fit.sites) == r['sites'] and
                abs(fit.loss-float(r['training_objective'])) < 1e-7 and
                abs(fit.alpha-float(r['alpha'])) < 1e-7 and
                abs(fit.beta-float(r['beta_ms'])) < 1e-7, 'Archived fit drift')
        if h:
            mask = f.test & ~np.isin(np.arange(len(REGIONS)), omit)
            metrics = score(f.target[mask], fit.predict(f.test_paths)[mask])
            require(np.allclose(metrics, [float(r['mae_ms']), float(r['mape_pct'])],
                                rtol=0, atol=1e-7), 'Archived score drift')
    require(len(reference) == 756, 'Fit count changed')
    print('Verified 756 archived warm fits and 6,660 individual predictions.')


def audit_original(c):
    """Legacy absolute and inverse-median tests. Spatial splits here pool sessions."""
    raw = (ROOT/'tests/original_predictions.csv.gz').read_bytes()
    require(sha(raw) == '5e4c0154faecad04593ae630a8f0c522b614db6a202508a5f2831b7ff7d8d353',
            'Original prediction fixture changed')
    tests = defaultdict(list)
    for r in csv.DictReader(gzip.decompress(raw).decode('utf8').splitlines()):
        tests[(NAMES.index(r['supplier']), r['fit'], r['design'], r['fold'], int(r['k']))].append(r)
    require(len(tests)==900 and sum(map(len,tests.values()))==4464, 'Original fit count changed')
    base = [split(c,s) for s in range(3)]
    for (s, kind, design, fold, k), group in tests.items():
        origin = [REGIONS.index(r['origin']) for r in group]
        temporal = design == 'session'
        part = split(c,s,int(fold)-1) if temporal else base[s]
        test = list(range(31)) if temporal else GROUPS[fold] if design=='macro' else [REGIONS.index(fold)]
        require(sorted(origin)==sorted(test), 'Original held set changed')
        fit = part.fit(k, 'absolute_ms' if kind=='absolute' else 'inverse_median', [] if temporal else test)
        refs = ' + '.join(REGIONS[j] for j in fit.sites)
        pred = fit.predict(part.test_paths)
        for i, r in zip(origin, group):
            require(refs==r['reference'] and abs(part.target[i]-float(r['observed_ms']))<1e-7 and
                    abs(pred[i]-float(r['predicted_ms']))<1e-7, 'Original prediction drift')
    print('Verified 900 archived original fits and 4,464 individual predictions.')
