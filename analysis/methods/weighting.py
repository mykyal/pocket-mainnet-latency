"""Probe weighting for the nearest-site L1 model.

absolute: every probe counts equally; loss is the sum of absolute errors in ms (original study).
relative: each probe's absolute error is divided by its own observed latency, so the loss is a
          sum of relative errors. Weights depend only on the observed values being fitted or
          scored, never on residuals, so every K and every candidate set uses the same weights.

The mode is selected by the MAINNET_WEIGHTING environment variable, which the entry point sets
for every stage. Core solvers take explicit weights; None keeps the original unweighted code path.
"""
import os

import numpy as np

MODES = ('absolute', 'relative')
MODE = os.environ.get('MAINNET_WEIGHTING', 'absolute')
if MODE not in MODES:
    raise ValueError(f'MAINNET_WEIGHTING must be one of {MODES}')
RELATIVE = MODE == 'relative'


def weights_for(observed):
    """Weights for fitting the given observed latencies, or None for the unweighted model."""
    if not RELATIVE:
        return None
    t = np.asarray(observed, dtype=float)
    if not (np.isfinite(t).all() and (t > 0).all()):
        raise ValueError('Relative weighting requires positive finite observed latencies')
    return 1.0 / t


def score(observed, predicted):
    """Held-out score: mean absolute error (ms) or mean relative error (fraction)."""
    observed = np.asarray(observed, dtype=float)
    err = np.abs(observed - np.asarray(predicted, dtype=float))
    if RELATIVE:
        return float(np.mean(err * weights_for(observed)))
    return float(np.mean(err))


def weighted_median(z, w, axis=-1):
    """Lower weighted median along an axis: smallest z whose cumulative weight reaches half."""
    z = np.asarray(z, dtype=float)
    w = np.broadcast_to(np.asarray(w, dtype=float), z.shape)
    z = np.moveaxis(z, axis, -1)
    w = np.moveaxis(w, axis, -1)
    order = np.argsort(z, axis=-1, kind='stable')
    zs = np.take_along_axis(z, order, axis=-1)
    cw = np.cumsum(np.take_along_axis(w, order, axis=-1), axis=-1)
    half = cw[..., -1:] * 0.5
    idx = np.argmax(cw >= half * (1 - 1e-12), axis=-1)
    return np.take_along_axis(zs, idx[..., None], axis=-1)[..., 0]


def describe():
    if RELATIVE:
        return dict(weighting='relative', loss_units='sum of |error| / observed latency',
                    score_units='mean relative error (fraction)')
    return dict(weighting='absolute', loss_units='ms', score_units='mean absolute error (ms)')
