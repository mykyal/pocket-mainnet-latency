"""Optional synthetic controls using the original campaign and archived seeds.

Run python -m analysis.stress > stress.csv. These are simulations only.
"""
import csv
from itertools import combinations
import sys

import numpy as np

from .inputs import original, REGIONS
from .model import solve

BASE = 2026120702
SHARES = [0., .125, .25, .5, .75, 1.]
I = np.arange(31)
EU = [i for i, r in enumerate(REGIONS) if r.startswith('eu-')]


def pool(d, near, k):
    return [p for p in combinations(EU if near else range(31), k)
            if all(((d[i,j]+d[j,i])/2 <= 40 if near else (d[i,j]+d[j,i])/2 >= 70)
                   for i,j in combinations(p, 2))]


def run():
    c = original()
    hours = np.arange(6)
    d = np.median(c.tcp, (0,3))
    paths = np.median(c.tcp, 3)
    train = [np.median(c.tcp[hours != h], (0,3)) for h in hours]
    noise = c.rpc - np.median(c.rpc, 3, keepdims=True)
    err = [v-solve(v, d, np.ones(31)).predict(d) for v in np.median(c.rpc,(1,3))]
    pools = {(q,k): pool(d, q%2, k) for q in range(4) for k in [1,2,3]}

    def trial(rng, sites, q, rep, share=None):
        s, h = rng.integers(3), rng.integers(6)
        raw = []
        for j in hours:
            p = paths[j][:,sites]
            if share is None:
                delta = 0 if q < 2 else .5*(err[s]-np.median(err[s]))
                base = (3.5*p.min(1)+100+delta)[:,None]
            else:
                which = np.zeros((31,8), int)
                for i in I[p[:,1] < p[:,0]]:
                    which[i,rng.choice(8,round(8*share),replace=False)] = 1
                base = 3.5*p[I[:,None],which]+100
            jitter = noise[s,j,I[:,None],rng.integers(8,size=(31,8))]
            raw.append(np.maximum(.01, base+jitter))
        y = np.median(np.array(raw)[hours != h],(0,2))
        test = np.median(raw[h],1)
        fits = [solve(y, train[h], np.ones(31), k) for k in [1,2,3]]
        errors = [abs(f.predict(paths[h])-test).mean() for f in fits]
        best = int(np.argmin(errors))
        def names(seq):
            return ' '.join(REGIONS[r] for r in seq)
        return [q, rep, share, names(sites), best+1, names(fits[best].sites),
                int(fits[best].sites == sites) if share is None else '', *errors]

    for (q,k), choices in pools.items():
        for i in range(60):
            rng = np.random.default_rng(np.random.SeedSequence([BASE,1,q,k,i]))
            yield trial(rng, choices[rng.integers(len(choices))], q, i)
    for i in range(360):
        rng = np.random.default_rng(np.random.SeedSequence([BASE,2,i]))
        yield trial(rng, (REGIONS.index('eu-west-2'), REGIONS.index('ap-east-1')),
                    'mixture', i, SHARES[i%6])


if __name__ == '__main__':
    writer = csv.writer(sys.stdout,lineterminator='\n')
    writer.writerow(['scenario','replicate','hk_when_nearer','references','selected_k',
                     'selected_references','exact','k1_mae','k2_mae','k3_mae'])
    writer.writerows(run())
