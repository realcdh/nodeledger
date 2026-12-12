import gzip
import json
import os
import sqlite3
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import numpy as np  # noqa: E402

import synth  # noqa: E402
from nodeledger import attribution, backtest, collect, db, fah, quote, report, retries, stats, stoprule  # noqa: E402
from nodeledger.score import Ledger  # noqa: E402


class TestCollect(unittest.TestCase):
    def test_cursor_roundtrip(self):
        c = collect.make_cursor(1797103103, 48550175)
        self.assertEqual(c, "MTc5NzEwMzEwMzo0ODU1MDE3NQ")  # value returned by the live API as nextCursor
        self.assertEqual(collect.parse_cursor(c), (1797103103, 48550175))
        self.assertNotIn("=", collect.make_cursor(1, 2))

    def test_slim_hashes_long_strings_and_drops_logs(self):
        j = synth.raw_job(1, 1_700_000_000, "N", "M", "failed", long_cmd=True)
        s = collect.slim_job(j)
        cmd = s["jobDefinition"]["ops"][0]["args"]["cmd"]
        self.assertEqual(set(cmd), {"sha256", "len"})
        self.assertEqual(cmd["len"], 5000)
        self.assertNotIn("secret-ish", json.dumps(s))
        self.assertNotIn('"logs"', json.dumps(s["jobResult"]))
        self.assertEqual(s["jobResult"]["opStates"][0]["n_logs"], 1)
        self.assertEqual(len(s["def_sha256"]), 64)
        self.assertEqual(s["jobStatus"], "failed")

    def test_chunks(self):
        b = collect.chunk_bounds(1000 * 86400, 3)
        self.assertEqual(b[0], (999 * 86400, 1000 * 86400))
        self.assertEqual(len(b), 3)
        self.assertEqual(b[-1][0], 997 * 86400)


class TestDb(unittest.TestCase):
    def _raw(self, d, n):
        with gzip.open(os.path.join(d, "chunk_x.jsonl.gz"), "wt") as f:
            for i in range(n):
                img = "lscr.io/linuxserver/foldingathome:8.4.9" if i % 2 else "docker.io/x/app:1"
                j = collect.slim_job(synth.raw_job(i, 1_700_000_000 + i, f"N{i % 3}", "MktA", "failed" if i % 5 == 0 else "success", image=img))
                f.write(json.dumps(j) + "\n")
        with open(os.path.join(d, "markets_x.json"), "w") as f:
            json.dump(list(synth.MARKETS.values()), f)

    def test_build_load_and_never_shrink(self):
        with tempfile.TemporaryDirectory() as root:
            d = os.path.join(root, "[x] dir")  # glob metacharacters in the path must not hide files
            os.makedirs(d)
            self._raw(d, 20)
            p = os.path.join(d, "l.sqlite")
            self.assertEqual(db.build(d, p), 20)
            jobs, markets = db.load(p)
            self.assertEqual(len(jobs), 20)
            self.assertEqual(sum(j["y"] for j in jobs), 4)
            self.assertEqual(sum(j["fah"] for j in jobs), 10)
            self.assertTrue(all(j["workload"].startswith("ProjA|") for j in jobs))
            self.assertIn("MktA", markets)
            self._raw(d, 5)
            with self.assertRaises(SystemExit):
                db.build(d, p)
            con = sqlite3.connect(p)
            self.assertEqual(con.execute("select count(*) from jobs").fetchone()[0], 20)
            con.close()


class TestStats(unittest.TestCase):
    def test_auc(self):
        self.assertEqual(stats.auc([0, 0, 1, 1], [0.1, 0.2, 0.3, 0.4]), 1.0)
        self.assertEqual(stats.auc([0, 0, 1, 1], [0.4, 0.3, 0.2, 0.1]), 0.0)
        self.assertEqual(stats.auc([0, 1], [0.5, 0.5]), 0.5)
        self.assertIsNone(stats.auc([0, 0], [0.1, 0.2]))

    def test_ranks_and_poisson(self):
        self.assertEqual(list(stats.rankdata([3, 1, 3, 2])), [3.5, 1.0, 3.5, 2.0])
        self.assertAlmostEqual(stats.poisson_sf(1, 2.0), 1 - np.exp(-2.0))
        self.assertAlmostEqual(stats.poisson_sf(3, 1.0), 1 - np.exp(-1) * (1 + 1 + 0.5))
        self.assertEqual(stats.poisson_sf(0, 1.0), 1.0)
        self.assertLess(stats.poisson_sf(40, 1500.0), 1.0 + 1e-12)

    def test_calibration_and_bootstrap(self):
        rng = np.random.default_rng(0)
        p = rng.random(2000)
        y = (rng.random(2000) < p).astype(int)
        cal = stats.calibration(y, p, bins=5)
        self.assertEqual(sum(c["n"] for c in cal), 2000)
        for c in cal:
            self.assertLess(abs(c["pred"] - c["obs"]), 0.08)
        bs = stats.cluster_bootstrap(y, {"p": p, "r": rng.random(2000)}, rng.integers(0, 50, 2000), reps=200, pairs=[("p", "r")])
        lo, hi = bs["auc_ci"]["p"]
        self.assertLess(lo, stats.auc(y, p))
        self.assertGreater(hi, stats.auc(y, p))
        self.assertGreater(bs["diff_ci"]["p - r"][0], 0)


class TestScore(unittest.TestCase):
    def test_bad_nodes_get_flagged(self):
        jobs = synth.ledger(n=6000)
        L = Ledger(jobs, now=max(j["te"] for j in jobs))
        self.assertGreater(L.node_ratio("NodeBad1"), 5)
        self.assertLess(L.node_ratio("Node00"), 2)
        flagged = {e["node"] for e in L.flagged()}
        self.assertEqual(flagged, {"NodeBad1", "NodeBad2"})
        # job baseline separates the two workloads
        a = next(j for j in jobs if j["fah"] == 1)
        b = next(j for j in jobs if j["fah"] == 0)
        self.assertLess(L.p_job(a), L.p_job(b))
        # unseen node falls back to the job baseline
        self.assertAlmostEqual(L.p_node({**b, "node": "NeverSeen"}), L.p_job(b))


class TestBacktest(unittest.TestCase):
    def test_no_leakage_and_node_signal(self):
        jobs = synth.ledger(n=6000)
        t0, t1 = jobs[0]["ts"], jobs[-1]["ts"] + 1
        rows = backtest.predict(jobs, t0, t1, first_day=10, step_days=5)
        self.assertTrue(rows)
        for s in {r["split"] for r in rows}:
            self.assertTrue(all(r["split"] <= j["ts"] for r in rows if r["split"] == s for j in jobs if j["id"] == r["id"]))
        res = backtest.evaluate(rows, reps=100)
        self.assertGreater(res["all"]["auc"]["node_score"], res["all"]["auc"]["market_avg"] + 0.05)
        self.assertGreater(res["all"]["auc"]["node_score"], 0.75)
        self.assertLess(abs(res["all"]["auc"]["random"] - 0.5), 0.1)
        self.assertGreater(res["all"]["avoid_rule"]["rate_flagged"], res["all"]["avoid_rule"]["rate_unflagged"])

    def test_no_node_effect_no_gain(self):
        jobs = synth.ledger(n=6000, node_effect=False, seed=4)
        t0, t1 = jobs[0]["ts"], jobs[-1]["ts"] + 1
        res = backtest.evaluate(backtest.predict(jobs, t0, t1, first_day=10, step_days=5), reps=100)
        lo, hi = res["all"]["auc_diff_ci95"]["node_score - job_baseline"]
        self.assertLess(lo, 0.02)


class TestAttribution(unittest.TestCase):
    def test_permutation_detects_node_effect(self):
        p = attribution.permutation_test(synth.ledger(n=4000), reps=99)
        self.assertLess(p["p_value"], 0.05)
        q = attribution.permutation_test(synth.ledger(n=4000, node_effect=False, seed=9), reps=99)
        self.assertGreater(q["p_value"], 0.01)

    def test_concentration_and_cv(self):
        jobs = synth.ledger(n=4000)
        c = attribution.concentration(jobs)
        self.assertGreaterEqual(c["significant_nodes"]["count"], 2)
        self.assertGreater(c["top_excess_share"]["5"], 0.3)
        cv = attribution.cv_decomposition(jobs, folds=3)
        self.assertGreater(cv["unique_node"], 0)


class TestQuote(unittest.TestCase):
    def test_quote(self):
        jobs = synth.ledger(n=6000)
        q = quote.quote(jobs, synth.MARKETS, "mkt-a", hours=1, budget=70, job_class="non_fah")
        self.assertAlmostEqual(q["listed_usd_per_hour"], 0.44)
        e = q["estimate"]
        self.assertGreater(e["cost_upper"], e["cost_mid"])
        self.assertGreaterEqual(e["cost_mid"], e["cost_lower"])
        self.assertEqual(e["cost_lower"], q["listed_usd_per_hour"])
        self.assertEqual({a["node"] for a in q["avoid_hosts"]}, {"NodeBad1", "NodeBad2"})
        self.assertLess(q["failure_rate_without_avoided_nodes"]["rate"], e["failure_rate"])
        c = q["estimate_correlated"]
        self.assertAlmostEqual(c["expected_attempts"], 1 + c["p_first"] / (1 - c["q_after_failure"]))
        self.assertIn("--api", q["pinning"]["commands"][0])
        self.assertEqual(quote._short("3TaekmnEmjvLCjyHdsKXaR6yaKK4nkC23xp72BRDeoU6"), "3Taekm…eoU6")
        self.assertIn("NodeBad1", quote.render(q, short=True))
        self.assertTrue(all("--host" in c for c in q["pinning"]["commands"]))
        self.assertIn("market", quote.render(q))
        few = quote.quote(jobs, synth.MARKETS, "mkt-a", min_jobs=10**6)
        self.assertIsNone(few["estimate"])
        self.assertIn("error", quote.quote(jobs, synth.MARKETS, "nope"))


class TestRetries(unittest.TestCase):
    def test_conditional_rates(self):
        # job type W fails in a run of 3 then recovers; previous = latest job that ENDED before this one started
        js = []
        for i, y in enumerate([0, 1, 1, 1, 0, 0]):
            js.append({"id": i, "ts": 1000 * i, "te": 1000 * i + 500, "node": "A" if i % 2 else "B", "y": y,
                       "workload": "W", "fah": 0, "private": 0})
        r = retries.conditional_rates(js)
        self.assertEqual(r["no_previous"]["n"], 1)
        self.assertEqual((r["after_failure"]["failed"], r["after_failure"]["n"]), (2, 3))
        self.assertEqual((r["after_success"]["failed"], r["after_success"]["n"]), (1, 2))
        self.assertEqual(r["after_failure_other_node"]["n"], 3)

    def test_overlapping_jobs_are_not_previous(self):
        js = [{"id": 0, "ts": 0, "te": 100, "node": "A", "y": 1, "workload": "W"},
              {"id": 1, "ts": 50, "te": 200, "node": "B", "y": 0, "workload": "W"}]
        self.assertEqual(retries.conditional_rates(js)["no_previous"]["n"], 2)


class TestStopRule(unittest.TestCase):
    def test_repeat_failures_and_stop_rule(self):
        # one job type, 1 h jobs back to back: S F F F S S; market price $2/h (1.0 reward + 100 % fee)
        mk = {"M": {"usd_reward_per_hour": 1.0, "network_fee_percentage": 100.0}}
        js = [{"id": i, "ts": 3600 * i, "te": 3600 * (i + 1), "timeout": 7200, "market": "M", "y": y, "workload": "W",
               "fah": 0, "private": 0} for i, y in enumerate([0, 1, 1, 1, 0, 0])]
        js.append({"id": 9, "ts": 0, "te": 36000, "timeout": 3600, "market": "M", "y": 1, "workload": "V", "fah": 0,
                   "private": 1})  # run 10 h, billed at the 1 h timeout; first of its type, so not a repeat
        r = stoprule.run(js, mk)
        b = r["non_fah"]
        self.assertTrue(r["priced"])
        self.assertEqual(b["failed"], 4)
        self.assertAlmostEqual(b["failed_billed"]["billed_hours"], 4.0)
        self.assertEqual(b["repeat_failures"]["jobs"], 2)          # jobs 2 and 3
        self.assertAlmostEqual(b["repeat_failures"]["usd"], 4.0)
        self.assertAlmostEqual(b["repeat_failures"]["share_of_failures"], 0.5)
        # stop rule: jobs 2, 3 (after a visible failure) and 4 (after job 3 failed) are held back
        s = b["stop_rule"]
        self.assertEqual(s["jobs_avoided"], 3)
        self.assertEqual((s["failed_avoided"]["jobs"], s["successes_forgone"]["jobs"]), (2, 1))
        self.assertEqual(s["top1_job_type"]["job_type"], "W")
        self.assertEqual(r["non_fah_private"]["repeat_failures"]["jobs"], 0)


class TestSensitivity(unittest.TestCase):
    def test_day_permutation_and_avoid_bootstrap(self):
        jobs = synth.ledger(n=4000)
        p = attribution.permutation_test(jobs, reps=99, by_day=True)
        self.assertEqual(p["by"], "job type x market x UTC day")
        self.assertLess(p["p_value"], 0.05)
        t0, t1 = jobs[0]["ts"], jobs[-1]["ts"] + 1
        rows = backtest.predict(jobs, t0, t1, first_day=10, step_days=5)
        self.assertIn("node_prev_online", rows[0])
        b = backtest.avoid_bootstrap(rows, reps=200)
        self.assertGreater(b["rate_diff_ci95"][0], 0)
        s = backtest.last_window_sensitivity(rows, 1.0, 5)
        self.assertLess(s["cut_all"]["n"], s["full_all"]["n"])
        c = attribution.concentration(jobs)["significant_nodes"]
        self.assertLessEqual(c["count_bonferroni"], c["count"])


class TestFah(unittest.TestCase):
    def test_parse_log(self):
        lines = ["10:00:00:I1:WU0:Project: 18264 (Run 1, Clone 2, Gen 3)", "10:00:01:I1:WU0:  GPU info: Device: GeForce RTX 4090"]
        for k in range(5):
            lines.append(f"10:{k * 2:02d}:00:I1:WU0:Completed {k * 60000} out of 1000000 steps ({k}%)")
        wus, n = fah.parse_log("\n".join(lines))
        self.assertEqual(n, 1)
        self.assertEqual(wus[0]["project"], 18264)
        self.assertAlmostEqual(wus[0]["sps"], 240000 / 480)
        self.assertEqual(fah.parse_log("no steps here")[0], [])


class TestReport(unittest.TestCase):
    def test_render(self):
        jobs = synth.ledger(n=3000)
        t0, t1 = jobs[0]["ts"], jobs[-1]["ts"] + 1
        bt, _ = backtest.run(jobs, t0, t1, first_day=10, step_days=5, reps=50)
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "backtest.json"), "w") as f:
                json.dump(bt, f)
            with open(os.path.join(d, "attribution.json"), "w") as f:
                json.dump({"all": {"n": 1, "failed": 1, "concentration": attribution.concentration(jobs)}}, f)
            out = os.path.join(d, "docs", "index.html")
            report.render(d, out)
            with open(out) as fh:
                h = fh.read()
            self.assertIn("<svg", h)
            self.assertNotIn("<script", h)


if __name__ == "__main__":
    unittest.main()
