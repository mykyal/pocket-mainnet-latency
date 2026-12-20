"""Exact subset search in NumPy. The search never sees held outcomes."""
from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations

import numpy as np

from .inputs import median, require

OBJECTIVES = ('inverse_mean', 'inverse_median', 'absolute_ms')


@lru_cache(None)
def sets(n, k):
    return np.array(list(combinations(range(n), k)), dtype=int)


@dataclass(frozen=True)
class Fit:
    sites: tuple
    alpha: float
    beta: float
    loss: float

    def predict(self, paths):
        return paths[:, self.sites].min(axis=1) * self.alpha + self.beta


def screen(x, y, w, lo, hi):
    """A feasible upper bound and a linear dual lower bound for each subset.

    The dual vector has sum zero and |u_i| <= w_i. Thus u·(y-a*x) is
    a lower bound even with a free intercept. Minimise it over both endpoints.
    The trial scale only affects efficiency, never the feasible set.
    """
    a = np.clip(1.07 if np.median(y) < 350 else 3.4, lo, hi)
    z = y - a*x
    order = z.argsort(axis=1)
    cum = w[order].cumsum(axis=1)
    half = w.sum()/2
    pivot = (cum >= half).argmax(axis=1)
    row = np.arange(len(x))
    b = np.maximum(0, z[row, order[row, pivot]])
    upper = (abs(z - b[:, None])*w).sum(1).min()
    u = np.where(cum < half, -w[order], w[order])
    u[row, pivot] = 0
    u[row, pivot] = -u.sum(1)
    slope = (u * np.take_along_axis(x, order, 1)).sum(1)
    lower = (u*y[order]).sum(1) - np.maximum(lo*slope, hi*slope)
    return lower <= upper + 1e-7


def solve(y, paths, weights, k=1, lo=1., hi=4., allowed=None, prune=True):
    """Minimise weighted L1 with b >= 0 by searching all residual boundaries.

    A minimum lies on b=0 or b=y_i-a*x_i. On each such line the optimal
    a is a weighted median of slopes with weights w_j*|x_j-x_i|, clipped
    to [lo, min(hi,y_i/x_i)]. The artificial anchor (0,0) gives b=0.
    """
    y, paths, w = map(lambda a: np.asarray(a, dtype=float), (y, paths, weights))
    require(0 <= lo <= hi and 1 <= k <= 3 and y.ndim == 1 and
            paths.shape[0] == len(y) and w.shape == y.shape and len(y) > 0 and
            all(np.isfinite(v).all() and (v > 0).all() for v in (y, w, paths)), 'Invalid fit input')
    choices = sets(paths.shape[1], k) if allowed is None else np.asarray(allowed, dtype=int)
    x = paths.T[choices].min(1)
    if prune and len(x) > 1:
        keep = screen(x, y, w, lo, hi)
        choices, x = choices[keep], x[keep]
    best = np.full((len(x), 3), np.inf)
    # Limit memory when the optional unscreened test visits all 4,495 triples.
    for left in range(0, len(x), 256):
        d = x[left:left+256]
        x0 = np.pad(d, ((0, 0), (1, 0)))[:, :, None]
        y0 = np.r_[0., y][None, :, None]
        dx = d[:, None, :] - x0
        r = np.divide(y-y0, dx, where=dx != 0, out=np.zeros_like(dx))
        ix = np.argsort(r, axis=-1)
        c = np.take_along_axis(abs(dx)*w, ix, -1).cumsum(-1)
        pos = (c >= c[:, :, -1:] / 2).argmax(-1)[:, :, None]
        slope = np.take_along_axis(r, np.take_along_axis(ix, pos, -1), -1)
        high = np.divide(y0, x0, where=x0>0, out=np.full_like(x0, hi))
        a = np.clip(slope, lo, np.minimum(high, hi))
        b = np.maximum(0., y0-a*x0)
        loss = (abs(y - a*d[:, None, :] - b)*w).sum(-1)
        loss[high[:, :, 0] < lo] = np.inf
        ii = np.arange(len(d))
        jj = loss.argmin(1)
        best[left:left+len(d)] = np.column_stack((loss[ii, jj], a[ii,jj,0], b[ii,jj,0]))
    i = np.flatnonzero(best[:, 0] <= best[:, 0].min() + 1e-9)[0]
    loss, a, b = best[i]
    if np.ptp(w) == 0:
        b = max(0., np.median(y - a*x[i]))  # midpoint for even unweighted samples
    return Fit(tuple(map(int, choices[i])), float(a), float(b), float(loss))


@dataclass
class Fold:
    y: np.ndarray
    avg: np.ndarray
    paths: np.ndarray
    train: np.ndarray
    target: np.ndarray
    test_paths: np.ndarray
    test: np.ndarray

    def fit(self, k, objective='inverse_mean', omit=(), **kwargs):
        mask = self.train.copy()
        mask[list(omit)] = False
        require(mask.sum() >= 16, 'Insufficient training origins')
        weights = {'inverse_mean': 1/self.avg[mask], 'inverse_median': 1/self.y[mask],
                   'absolute_ms': np.ones(mask.sum())}[objective]
        return solve(self.y[mask], self.paths[mask], weights, k, **kwargs)


def split(campaign, supplier, held=None, complete=False, forward=False, trim=False):
    """Zero-based held index. None pools all sessions. Trim is training-only."""
    valid = campaign.eligible[supplier].copy()
    if complete:
        valid &= campaign.full[supplier]
    pool = valid.copy()
    if held is not None:
        pool[held] = False
        if forward:
            pool[held:] = False
    rpc = campaign.rpc[supplier]
    values = np.where(pool[:, :, None] & ((rpc <= 1000) if trim else True), rpc, np.nan)
    y = median(values, (0, 2))
    n = np.isfinite(values).sum((0, 2))
    avg = np.nansum(values, (0, 2)) / np.maximum(1, n)
    d = median(np.where(pool[:, :, None, None], campaign.tcp, np.nan), (0, 3))
    train = pool.sum(0) >= 3
    if held is None:
        return Fold(y, avg, d, train, y, d, train.copy())
    return Fold(y, avg, d, train, median(rpc[held], 1),
                d if forward else median(campaign.tcp[held], 2), train & valid[held])


def score(y, pred):
    error = abs(y - pred)
    return np.array([error.mean(), 100*(error/y).mean()])
