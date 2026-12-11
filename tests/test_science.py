"""Deterministic tests for the identity and inference risks raised in the audit."""
import csv
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

# Use the same thread count as the offline pipeline.
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["OMP_NUM_THREADS"] = "1"
import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / p) for p in
                ("analysis", "analysis/methods", "collection/template/public_tool")]
import discover
from launch import eligible_targets
from measurement_contract import validate
from calibration_diagnostics import pair_envelope
from check_reproduction import fold_data
from independent_lad import affine_fit, exhaustive
from replay_checks import compare_replay
from optimise_mainnet import exact, fixed_alpha_milp, heuristic
from routing_stress import generate, SCENARIOS


class AttributionTests(unittest.TestCase):
    def test_host_membership_and_operator_rotation(self):
        a, b = (discover.address_from_key(f"{i:064x}") for i in (2, 3))
        host = "a.example"
        root = "https://" + host
        inv = {"service_id": "eth", "session_start": 1, "session_end": 20, "observed_height": 3,
               "domains": [{"hostname": host, "eligible_eth_operators": [a,b],
                            "endpoints": [{"url": root, "rpc_type": "JSON_RPC", "operators": [a,b]},
                                          {"url": root+"/path", "rpc_type": "JSON_RPC", "operators": [a]},
                                          {"url": "wss://a.example", "rpc_type": "WEBSOCKET", "operators": [b]}]}]}
        snapshot = {"network":"main", "schema_version":1, "delegated_gateway_count":0,
                    "stake":{"denom":"upokt","amount":"1000000001"}, "inventories":[inv], "final_observed_height":3}
        chosen=eligible_targets(snapshot,"eth",[host])[0]
        self.assertEqual(chosen["url"],root)
        self.assertEqual(chosen["operator"],min(a,b))
        self.assertEqual(chosen["eligible_operator_count"],2)
        inv["domains"][0]["eligible_eth_operators"]=[max(a,b)]
        repin=eligible_targets(snapshot,"eth",[host],{host:chosen})[0]
        self.assertEqual(repin["operator"],max(a,b))
        self.assertEqual(repin["url"],root)
        with self.assertRaises(ValueError):
            eligible_targets(snapshot,"eth",["other.example"])

    def test_parser_and_timing_identity(self):
        a, b = (discover.address_from_key(f"{i:064x}") for i in (2, 3))
        target={"hostname":"a.example","operator":b,"url":"https://a.example"}
        block={"number":"0x1","hash":"0x"+"a"*64,"stateRoot":"0x"+"b"*64,"timestamp":"0x2","miner":"0x"+"2"*40}
        request={"jsonrpc":"2.0","id":5,"method":"eth_getBalance","params":["0x"+"4"*40,"0x1"]}
        response=b'{"jsonrpc":"2.0","id":5,"result":"0x0"}'
        log=(f"app: {a}\nservice: eth (json_rpc)\nsession: TEST (ends at block 20)\n"
             f"attempt 1: {b} in 1ms via https://a.example/ -> ok\n"
             f"research_timing_v1 supplier={b} response_body_ns=100000 attempt_ns=200000\n").encode()
        check=lambda out, lines, ns: validate(out,lines,0,request,target,
                                             {"session_id":"TEST","session_end":20},a,block,ns)
        self.assertEqual(check(response,log,300000)["response_body_ns"],100000)
        self.assertFalse(check(response.replace(b'"id":5',b'"id":6'),log,300000)["accepted"])
        self.assertFalse(check(response,log.replace(b"//a.example",b"//b.example"),300000)["accepted"])
        self.assertFalse(check(response,log,199999)["accepted"])


class ReplayComparisonTests(unittest.TestCase):
    def test_rounding_and_substantive_differences(self):
        reference = {"windows": [0, 1, 1], "fits": [{"sites": [2], "loss": 1330.0}]}
        rounded = {**reference, "fits": [{"sites": [2], "loss": 1330.0 + 9e-13}]}
        delta, ties = compare_replay(rounded, reference, "bootstrap[0]")
        self.assertGreater(delta, 0)
        self.assertEqual(ties, 0)
        for changed, field in (
            ({**reference, "windows": [1, 0, 1]}, r"windows\[0\]"),
            ({**reference, "fits": [{"sites": [3], "loss": 1330.0}]}, r"sites\[0\]"),
            ({**reference, "fits": [{"sites": [2], "loss": 1330.001}]}, "loss"),
            ({**reference, "fits": [{"sites": [2], "loss": float("nan")}]}, "loss"),
        ):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field):
                compare_replay(changed, reference, "bootstrap[0]")

    def test_out_of_bag_tie_requires_both_score_vectors_to_agree(self):
        reference = {"oob_mae": [61.9, 45.8, 45.8], "oob_k": 2}
        rounded = {"oob_mae": [61.9, 45.8, 45.8 - 2e-14], "oob_k": 3}
        self.assertEqual(compare_replay(rounded, reference, "spatial[60]")[1], 1)
        with self.assertRaisesRegex(ValueError, "oob_k"):
            compare_replay({**rounded, "oob_k": 1}, reference, "spatial[60]")
        with self.assertRaisesRegex(ValueError, "oob_mae"):
            compare_replay({"oob_mae": [61.9, 49.8, 45.8], "oob_k": 3}, reference, "spatial[60]")


class ModelTests(unittest.TestCase):
    def test_known_affine_solution_and_milp(self):
        D=np.array([[1, 9, 20], [8, 1, 20], [12, 4, 20], [7, 8, 20]],float)
        # Candidate 0 + 1 produces distances [1,1,4,7]; alpha=2, beta=3.
        y=np.array([5,5,11,17],float)
        loss,winners=exhaustive(y,D,2)
        self.assertAlmostEqual(loss,0,places=8)
        self.assertEqual(winners[0][0],(0,1))
        np.testing.assert_allclose(winners[0][1],[0,2,3],atol=1e-8)
        optimum,_=exact(y,D,2)
        swap=heuristic(y,D,(0,2),"B")
        c=fixed_alpha_milp(y,D,2,2,5)
        self.assertEqual((optimum["sites"],swap["sites"],c["sites"]),([0,1],[0,1],[0,1]))
        self.assertEqual(c["status"],0)
        shuffled=[2,0,1]
        self.assertEqual(exhaustive(y,D[:,shuffled],2)[1][0][0],(1,2))

    def test_relative_weighting_solvers_agree(self):
        from fast_fit import fit as fast
        from optimise_mainnet import lp_check
        from weighting import weighted_median
        self.assertEqual(weighted_median([3., 1., 2.], [5., 1., 1.]), 3.)
        self.assertEqual(weighted_median([1., 2., 3., 4.], [1., 1., 1., 1.]), 2.)
        rng = np.random.default_rng(7)
        D = rng.uniform(5, 300, (31, 31))
        np.fill_diagonal(D, rng.uniform(.5, 2, 31))
        truth = [3, 17]
        clean = 3.2*D[:, truth].min(axis=1) + 20
        fit, _ = exact(clean, D, 2, 1/clean)
        self.assertEqual(fit["sites"], truth)
        self.assertLess(fit["loss"], 1e-8)
        noisy = clean + rng.normal(0, 8, 31)
        w = 1/noisy
        for k in (1, 2):
            fit, _ = exact(noisy, D, k, w)
            screened, full = fast(noisy, D, k, w=w), fast(noisy, D, k, w=w, screen=False)
            best, winners = exhaustive(noisy, D, k, weights=w)
            self.assertAlmostEqual(fit["loss"], screened["loss"], places=8)
            self.assertAlmostEqual(fit["loss"], full["loss"], places=8)
            self.assertAlmostEqual(fit["loss"], best, places=5)
            self.assertIn(tuple(fit["sites"]), [tuple(s) for s, _ in winners])
            lp_check(noisy, D[:, fit["sites"]].min(axis=1), fit["loss"], w)
            swap = heuristic(noisy, D, fit["sites"], "B", w)
            self.assertAlmostEqual(swap["loss"], fit["loss"], places=8)
            milp = fixed_alpha_milp(noisy, D, k, fit["alpha"], 20, w)
            if milp["status"] == 0:
                self.assertAlmostEqual(milp["loss"], fit["loss"], places=4)
        # The unweighted path must not change when no weights are supplied.
        self.assertAlmostEqual(exact(noisy, D, 2)[0]["loss"], fast(noisy, D, 2)["loss"], places=8)

    def test_intercept_boundary_and_exact_k(self):
        self.assertEqual(affine_fit(np.array([0.,0.]),np.array([1.,3.])),(4.,1.,0.))
        D=np.array([[1,0],[2,100],[3,0]],float)
        y=np.array([2,4,6],float)
        self.assertAlmostEqual(exhaustive(y,D,1)[0],0)
        self.assertGreater(exhaustive(y,D,2)[0],0)

    def test_pair_condition_applies_to_different_assigned_sites(self):
        D=np.array([[1,17,40],[18,3,33]],float)
        M=pair_envelope(D)
        # The two rows choose different minima when sites 0 and 1 both open.
        self.assertEqual(np.argmin(D[:,:2],axis=1).tolist(),[0,1])
        for size in (1,2,3):
            for subset in itertools.combinations(range(3),size):
                self.assertLessEqual(abs(np.diff(D[:,subset].min(axis=1))[0]),M[0,1])
        self.assertEqual(M[0,1],17)

    def test_session_split_and_routing_seed(self):
        # Change the held session by a visible amount. Training arrays must stay the same.
        shape=(1,2,6,8,1)
        raw=np.arange(np.prod(shape),dtype=float).reshape(shape)
        rtt=np.arange(6*2*2*10,dtype=float).reshape(6,2,2,10)
        q={"regions":["a","b"],"primary_ms":raw.copy(),"rtt_ms":rtt.copy(),
           "T_session_ms":np.median(raw,axis=3),"D_session_ms":np.median(rtt,axis=3)}
        before=fold_data(q,{},{"kind":"session","fold":"3"},0)
        q["primary_ms"][:,:,2]+=1000
        q["rtt_ms"][2]+=1000
        after=fold_data(q,{},{"kind":"session","fold":"3"},0)
        np.testing.assert_array_equal(before[0],after[0])
        np.testing.assert_array_equal(before[1],after[1])
        d=np.repeat(np.array([[[1,20],[19,2]]],float),6,axis=0)
        args=(d,2026121003,[0,1],SCENARIOS["virginia_minority"],np.zeros(2))
        a,share=generate(*args)
        b,_=generate(*args)
        np.testing.assert_array_equal(a,b)
        self.assertEqual(share,0.125)

    def test_frozen_matrix_uses_labelled_directed_raw_medians(self):
        archive=REPO/"data/mainnet_public_v1.zip"
        with tempfile.TemporaryDirectory() as temp, ZipFile(archive) as z:
            output=Path(temp)/"inputs"
            command=[sys.executable,str(REPO/"analysis/methods/prepare_public_inputs.py"),
                     "--dataset",str(archive),"--output",str(output)]
            subprocess.run(command,check=True,capture_output=True)
            design=json.loads(z.read("design.json"))
            rows=list(csv.DictReader(z.read("rtt.csv").decode().splitlines()))
            rpc=list(csv.DictReader(z.read("rpc.csv").decode().splitlines()))
            labels=design["regions"]
            a,b=(labels.index(x) for x in ("eu-west-2","us-east-1"))
            def median_path(origin,dest):
                return float(np.median([float(r["rtt_ms"]) for r in rows if
                                        (r["region"],r["destination"])==(origin,dest)]))
            with np.load(output/"model_inputs.npz",allow_pickle=False) as q:
                matrix=q["D_pooled_ms"]
                self.assertEqual(matrix[a,b],median_path(labels[a],labels[b]))
                self.assertEqual(matrix[b,a],median_path(labels[b],labels[a]))
                self.assertNotEqual(matrix[a,b],matrix[b,a])
                self.assertGreater(matrix[a,a],0)
                raw=[int(r["response_body_ns"])/1e6 for r in rpc if r["phase"]=="primary"
                     and (r["hostname"],r["region"])==(design["suppliers"][0],labels[a])]
                self.assertEqual(len(raw),48)
                self.assertEqual(np.median(raw),q["T_pooled_ms"][0,a,0])


if __name__=="__main__":
    unittest.main(verbosity=2)
