from dataclasses import replace
from itertools import combinations
import unittest
import numpy as np
from analysis.inputs import original, warm, GROUPS
from analysis.model import solve, split, score


def vertices(y, d, w, k, lo, hi):
    """Independent oracle for short vectors. All pairwise residual intersections."""
    best = np.inf
    for sites in combinations(range(d.shape[1]), k):
        x = d[:,sites].min(1)
        a = [lo, hi, *(y/x)]
        a += [(y[i]-y[j])/(x[i]-x[j]) for i,j in combinations(range(len(y)),2) if x[i] != x[j]]
        for t in a:
            if lo <= t <= hi:
                z = y-t*x
                for b in [0., *z[z >= 0]]:
                    best = min(best, (w*abs(z-b)).sum())
    return best


class Solver(unittest.TestCase):
    def test_known_pair(self):
        d = np.array([[1,9,8],[5,3,8],[6,3,2],[4,1,5],[8,8,1]],float)
        y = 2*d[:,[0,1]].min(1)+11
        fit = solve(y,d,np.ones(5),2)
        self.assertEqual(fit.sites, (0,1))
        np.testing.assert_allclose(fit.predict(d),y)

    def test_vertices(self):
        rng = np.random.default_rng(45)
        for k in [1,2,3]:
            for lo,hi in [(1,4),(0,4),(1,1)]:
                for run in range(5):
                    y = rng.integers(1,45,7)
                    d = rng.integers(1,11,(7,5))
                    w = np.ones(7) if run==0 else 1/rng.integers(1,20,7)
                    exact = vertices(y,d,w,k,lo,hi)
                    for prune in [True,False]:
                        fit = solve(y,d,w,k,lo,hi,prune=prune)
                        self.assertAlmostEqual(exact,fit.loss,places=7)
                        self.assertAlmostEqual(exact,(abs(fit.predict(d)-y)*w).sum(),places=7)

    def test_constant(self):
        fit=solve([2,4,6,8],np.ones((4,2)),np.ones(4))
        self.assertEqual(fit.sites,(0,))
        self.assertAlmostEqual(fit.alpha+fit.beta,5)
        self.assertRaises(ValueError,solve,[1],[[-1]],[1])

    def test_units(self):
        np.testing.assert_allclose(score(np.array([10,100]),np.array([8,120])),[11,20])


class Inputs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = warm()

    def test_coverage(self):
        c = self.c
        self.assertEqual(np.isfinite(c.rpc).sum(),4449)
        self.assertEqual(c.eligible.sum(),740)
        self.assertEqual((c.eligible & c.full).sum(),739)
        self.assertTrue(np.isnan(c.tcp[3,5]).all())
        self.assertEqual(np.isfinite(c.rpc[:,3,5]).sum(),12)
        self.assertFalse(c.full[3,4,12])
        self.assertTrue(c.eligible[3,4,12])
        self.assertTrue(original().eligible.all())
        self.assertEqual(sorted(sum(GROUPS.values(),[])),list(range(31)))

    def test_no_session_leakage(self):
        c = self.c
        perturb = replace(c,rpc=c.rpc.copy(),tcp=c.tcp.copy())
        perturb.rpc[:,2] *= 4
        perturb.tcp[2] *= 3
        a,b = [split(source,1,2) for source in [c,perturb]]
        for prop in ['y','avg','paths','train']:
            np.testing.assert_array_equal(getattr(a,prop),getattr(b,prop))
        self.assertEqual(a.fit(2),b.fit(2))
        np.testing.assert_allclose(a.target*4,b.target)

    def test_no_group_leakage(self):
        group = GROUPS['US-EAST']
        f=split(self.c,3,2)
        before=f.fit(1,omit=group)
        for field in [f.y,f.paths,f.avg]:
            field[group]*=7
        self.assertEqual(f.fit(1,omit=group),before)

    def test_no_future_paths(self):
        f=split(self.c,2,3,forward=True)
        np.testing.assert_allclose(f.test_paths,np.median(self.c.tcp[:3],(0,3)))
        self.assertEqual(f.test.sum(),30)
