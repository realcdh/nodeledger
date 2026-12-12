"""Scorers fitted on a training slice of the ledger.

Job baseline  p_job(j): smoothed failure rate of the job's workload (project | image) in its market,
              backed off to the workload across markets, then to the global rate.
Node score    p_job(j) * (F_n + a) / (E_n + a): the node's observed failures F_n against the failures
              E_n its past jobs were expected to have under their own job baselines (observed/expected),
              both time-decayed. This is the job-type-controlled node history.
"""
import math
from collections import defaultdict

from .stats import poisson_sf

DAY = 86400.0


def _decay(age_s, half_life_days):
    if not half_life_days:
        return 1.0
    return 0.5 ** (max(0.0, age_s) / (half_life_days * DAY))


class Ledger:
    def __init__(self, train, now, k_job=20.0, a_node=1.0, half_life_days=7.0):
        """train: jobs with known outcome (y) and te < now."""
        self.now = now
        self.k = k_job
        self.a = a_node
        self.hl = half_life_days
        n = len(train)
        self.g = (sum(j["y"] for j in train) + 1.0) / (n + 2.0)
        c_m, c_w, c_wm = (defaultdict(lambda: [0.0, 0.0]) for _ in range(3))
        for j in train:
            for c, key in ((c_m, j["market"]), (c_w, j["workload"]), (c_wm, (j["workload"], j["market"]))):
                c[key][0] += j["y"]
                c[key][1] += 1
        self.c_m, self.c_w, self.c_wm = dict(c_m), dict(c_w), dict(c_wm)
        # node observed / expected with time decay
        F, E, N, Nraw, Fraw = (defaultdict(float) for _ in range(5))
        last = {}
        for j in train:
            w = _decay(now - (j["te"] or j["ts"]), self.hl)
            pj = self.p_job(j)
            F[j["node"]] += w * j["y"]
            E[j["node"]] += w * pj
            N[j["node"]] += w
            Nraw[j["node"]] += 1
            Fraw[j["node"]] += j["y"]
            last[j["node"]] = j["y"]  # train is time-ordered
        self.F, self.E, self.N, self.Nraw, self.Fraw, self.last = F, E, N, Nraw, Fraw, last

    # ---- baselines -------------------------------------------------------------
    def p_market(self, j):
        f, n = self.c_m.get(j["market"], (0.0, 0.0))
        return (f + self.k * self.g) / (n + self.k)

    def p_workload(self, j):
        f, n = self.c_w.get(j["workload"], (0.0, 0.0))
        return (f + self.k * self.g) / (n + self.k)

    def p_job(self, j):
        prior = self.p_workload(j)
        f, n = self.c_wm.get((j["workload"], j["market"]), (0.0, 0.0))
        return (f + self.k * prior) / (n + self.k)

    def p_prev(self, j):
        return float(self.last.get(j["node"], self.g))

    def p_node_raw(self, j):
        n = self.N.get(j["node"], 0.0)
        f = self.F.get(j["node"], 0.0)
        return (f + self.k * self.g) / (n + self.k)

    # ---- node history controlled for job type -----------------------------------
    def node_ratio(self, node):
        return (self.F.get(node, 0.0) + self.a) / (self.E.get(node, 0.0) + self.a)

    def p_node(self, j):
        return min(0.999, self.p_job(j) * self.node_ratio(j["node"]))

    def node_evidence(self, node):
        """Undecayed counts and a one-sided Poisson test of excess failures."""
        n = int(self.Nraw.get(node, 0))
        f = int(self.Fraw.get(node, 0))
        e_w = self.E.get(node, 0.0)
        n_w = self.N.get(node, 0.0)
        e = e_w * (n / n_w) if n_w else 0.0  # expected failures on the undecayed count
        return {"node": node, "jobs": n, "failed": f, "expected": e,
                "ratio": (f + self.a) / (e + self.a), "p_excess": poisson_sf(f, e) if e > 0 else (0.0 if f else 1.0)}

    def flagged(self, min_jobs=20, min_failed=3, alpha=0.01):
        out = []
        for node in self.Nraw:
            ev = self.node_evidence(node)
            if ev["jobs"] >= min_jobs and ev["failed"] >= min_failed and ev["p_excess"] < alpha:
                out.append(ev)
        return sorted(out, key=lambda e: (e["p_excess"], -e["failed"]))


SCORERS = {
    "node_score": lambda L, j: L.p_node(j),
    "job_baseline": lambda L, j: L.p_job(j),
    "market_avg": lambda L, j: L.p_market(j),
    "node_prev": lambda L, j: L.p_prev(j),
    "node_rate_raw": lambda L, j: L.p_node_raw(j),
}


def logit(p):
    p = min(1 - 1e-9, max(1e-9, p))
    return math.log(p / (1 - p))
