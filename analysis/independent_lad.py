"""Independent LP reference for the affine nearest-site model."""
from itertools import combinations

import numpy as np
from scipy.optimize import linprog

LOSS_TOL_MS = 1e-5


def affine_fit(observed, distance, *, weights=None, alpha=(1, 4),
               beta=(0, None), quantile=0.5):
    """Fit by splitting residuals into nonnegative positive and negative parts."""
    observed = np.asarray(observed, dtype=float)
    n = len(observed)
    weights = np.ones(n) if weights is None else np.asarray(weights, dtype=float)
    if not np.isfinite(weights).all() or (weights <= 0).any():
        raise ValueError("Each probe weight must be positive and finite")
    eye = np.eye(n)
    design = np.column_stack((distance, np.ones(n), eye, -eye))
    loss_weights = np.r_[0, 0, 2 * quantile * weights, 2 * (1 - quantile) * weights]
    solved = linprog(loss_weights, A_eq=design, b_eq=observed,
                     bounds=[alpha, beta] + [(0, None)] * (2 * n), method="highs")
    if not solved.success:
        raise RuntimeError(f"Affine LP failed: {solved.message}")
    return float(solved.fun), float(solved.x[0]), float(solved.x[1])


def exhaustive(observed, matrix, k, **kwargs):
    """Check all K-subsets. Keep tied winners at the stated LP tolerance."""
    best = float("inf")
    winners = []
    for sites in combinations(range(matrix.shape[1]), k):
        result = affine_fit(observed, np.min(matrix[:, sites], axis=1), **kwargs)
        loss = result[0]
        if loss < best:
            best = loss
            winners = [x for x in winners if x[1][0] - best <= LOSS_TOL_MS]
        if loss - best <= LOSS_TOL_MS:
            winners.append((sites, result))
    return best, winners
