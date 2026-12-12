"""Time-split backtest: fit on jobs that ENDED before a split, score jobs that START in the next window.

All scores are frozen at the split for the whole test window, except `node_prev_online`, which looks up
the node's latest job that ended before each test job started (an outcome the poster could have seen).
"""
import bisect
from collections import defaultdict

import numpy as np

from .score import DAY, SCORERS, Ledger
from . import stats

STRATA = {"all": lambda j: True, "fah": lambda j: j["fah"] == 1, "non_fah": lambda j: j["fah"] == 0,
          "non_fah_visible": lambda j: j["fah"] == 0 and j["private"] == 0,
          "non_fah_private": lambda j: j["fah"] == 0 and j["private"] == 1}
PAIRS = [("node_score", "market_avg"), ("node_score", "node_prev"), ("node_score", "node_prev_online"),
         ("node_score", "job_baseline"), ("node_score", "node_rate_raw"), ("node_score", "random")]


def split_points(t_start, t_end, first_day, step_days):
    pts = []
    s = t_start + first_day * DAY
    while s + step_days * DAY <= t_end + 1:
        pts.append(s)
        s += step_days * DAY
    return pts


def predict(jobs, t_start, t_end, first_day=10, step_days=4, seed=11, **ledger_kw):
    """Return per-split predictions on non-overlapping test windows [s, s + step)."""
    rng = np.random.default_rng(seed)
    hist = defaultdict(list)
    for j in jobs:
        if j.get("te") is not None:
            hist[j["node"]].append((j["te"], j["y"]))
    for v in hist.values():
        v.sort()
    hist_te = {n: [a for a, _ in v] for n, v in hist.items()}
    out = []
    for s in split_points(t_start, t_end, first_day, step_days):
        train = [j for j in jobs if j["ts"] >= t_start and j["te"] is not None and j["te"] < s]
        test = [j for j in jobs if s <= j["ts"] < s + step_days * DAY]
        if not train or not test:
            continue
        L = Ledger(train, now=s, **ledger_kw)
        flagged = {e["node"] for e in L.flagged()}
        for j in test:
            row = {"split": s, "id": j["id"], "ts": j["ts"], "y": j["y"], "node": j["node"], "market": j["market"],
                   "fah": j["fah"], "private": j.get("private", 0),
                   "seen_node": int(j["node"] in L.Nraw), "flagged": int(j["node"] in flagged)}
            for name, f in SCORERS.items():
                row[name] = f(L, j)
            k = bisect.bisect_right(hist_te.get(j["node"], []), j["ts"]) - 1
            row["node_prev_online"] = float(hist[j["node"]][k][1]) if k >= 0 else L.g
            row["random"] = float(rng.random())
            out.append(row)
    return out


def avoid_bootstrap(sub, reps=1000, seed=17):
    """Node-cluster bootstrap CI for (failure rate on flagged nodes - rate on the rest) and the share of failures."""
    rng = np.random.default_rng(seed)
    nodes = sorted({r["node"] for r in sub})
    agg = {n: [0, 0, 0, 0] for n in nodes}  # flagged n, flagged f, rest n, rest f
    for r in sub:
        a = agg[r["node"]]
        if r["flagged"]:
            a[0] += 1
            a[1] += r["y"]
        else:
            a[2] += 1
            a[3] += r["y"]
    A = np.array([agg[n] for n in nodes], dtype=float)
    diffs, shares = [], []
    for _ in range(reps):
        s = A[rng.integers(0, len(nodes), len(nodes))].sum(axis=0)
        if s[0] == 0 or s[2] == 0 or (s[1] + s[3]) == 0:
            continue
        diffs.append(s[1] / s[0] - s[3] / s[2])
        shares.append(s[1] / (s[1] + s[3]))
    ci = lambda v: [float(np.percentile(v, 2.5)), float(np.percentile(v, 97.5))] if len(v) >= 50 else None
    return {"rate_diff_ci95": ci(diffs), "share_ci95": ci(shares), "reps_used": len(diffs), "unit": "node"}


def evaluate(rows, reps=1000, seed=7):
    names = list(SCORERS) + ["node_prev_online", "random"]
    res = {}
    for sname, pick in STRATA.items():
        sub = [r for r in rows if pick(r)]
        y = np.array([r["y"] for r in sub])
        block = {"n": len(sub), "failed": int(y.sum()) if len(sub) else 0,
                 "seen_node_share": float(np.mean([r["seen_node"] for r in sub])) if sub else None}
        if len(sub) == 0 or y.sum() == 0:
            res[sname] = block
            continue
        sc = {k: np.array([r[k] for r in sub]) for k in names}
        block["auc"] = {k: stats.auc(y, sc[k]) for k in names}
        block["brier"] = {k: stats.brier(y, sc[k]) for k in names if k != "random"}
        block["log_loss"] = {k: stats.log_loss(y, sc[k]) for k in names if k != "random"}
        bs = stats.cluster_bootstrap(y, sc, [r["node"] for r in sub], reps=reps, seed=seed, pairs=PAIRS)
        block["auc_ci95"] = bs["auc_ci"]
        block["auc_diff_ci95"] = bs["diff_ci"]
        block["bootstrap"] = {"unit": "node (cluster)", "reps_used": bs["reps_used"]}
        block["calibration"] = {k: stats.calibration(y, sc[k]) for k in ("node_score", "job_baseline", "market_avg")}
        # per split
        per = []
        for s in sorted({r["split"] for r in sub}):
            ss = [r for r in sub if r["split"] == s]
            yy = np.array([r["y"] for r in ss])
            per.append({"split": int(s), "n": len(ss), "failed": int(yy.sum()),
                        "auc": {k: stats.auc(yy, [r[k] for r in ss]) for k in names}})
        block["per_split"] = per
        # avoid-list rule, out of sample: failure rate on jobs whose node was flagged at the split
        fl = [r for r in sub if r["flagged"]]
        un = [r for r in sub if not r["flagged"]]
        block["avoid_rule"] = {
            "jobs_on_flagged": len(fl), "failed_on_flagged": int(sum(r["y"] for r in fl)),
            "rate_flagged": (sum(r["y"] for r in fl) / len(fl)) if fl else None,
            "jobs_unflagged": len(un), "failed_unflagged": int(sum(r["y"] for r in un)),
            "rate_unflagged": (sum(r["y"] for r in un) / len(un)) if un else None,
            "rate_all": float(y.mean()),
            "share_of_failures_on_flagged": (sum(r["y"] for r in fl) / y.sum()) if y.sum() else None,
            "flagged_nodes_in_test": len({r["node"] for r in fl}),
        }
        if fl and un:
            block["avoid_rule"]["bootstrap"] = avoid_bootstrap(sub, reps=reps)
        res[sname] = block
    return res


def last_window_sensitivity(rows, cut_days=1.0, step_days=4):
    """Long jobs that had not finished at collection time are missing from the last window; drop its last day."""
    if not rows:
        return {}
    last = max(r["split"] for r in rows)
    names = list(SCORERS) + ["node_prev_online", "random"]
    out = {"split": int(last), "cut_days": cut_days}
    for label, keep in (("full", lambda r: True), ("cut", lambda r: r["ts"] < last + (step_days - cut_days) * DAY)):
        for sname, pick in (("all", STRATA["all"]), ("non_fah", STRATA["non_fah"]), ("fah", STRATA["fah"])):
            sub = [r for r in rows if r["split"] == last and keep(r) and pick(r)]
            y = [r["y"] for r in sub]
            out[f"{label}_{sname}"] = {"n": len(sub), "failed": int(sum(y)), "rate": (sum(y) / len(y)) if y else None,
                                       "auc": {k: stats.auc(y, [r[k] for r in sub]) for k in names}}
    pooled = [r for r in rows if r["split"] != last or r["ts"] < last + (step_days - cut_days) * DAY]
    y = [r["y"] for r in pooled]
    out["pooled_with_cut_all"] = {"n": len(pooled), "failed": int(sum(y)),
                                  "auc": {k: stats.auc(y, [r[k] for r in pooled]) for k in names}}
    return out


def run(jobs, t_start, t_end, first_day=10, step_days=4, reps=1000, **ledger_kw):
    rows = predict(jobs, t_start, t_end, first_day=first_day, step_days=step_days, **ledger_kw)
    res = evaluate(rows, reps=reps)
    res["last_window_sensitivity"] = last_window_sensitivity(rows, 1.0, step_days)
    res["design"] = {
        "train": "jobs with timeEnd < split (no outcome leakage)", "test": f"jobs with timeStart in [split, split + {step_days} d)",
        "splits_utc": sorted({int(r['split']) for r in rows}), "first_split_day": first_day, "step_days": step_days,
        "ledger": ledger_kw or {"k_job": 20.0, "a_node": 1.0, "half_life_days": 7.0},
        "scorers": {
            "node_score": "workload x market baseline times node observed/expected failures (time-decayed)",
            "job_baseline": "workload (project|image) x market smoothed failure rate; no node information",
            "market_avg": "baseline 1: market's training failure rate",
            "node_prev": "baseline 2: the node's last outcome before the split (frozen for the window; global rate if unseen)",
            "node_prev_online": "the node's latest outcome that ended before each test job started (updated inside the window)",
            "node_rate_raw": "node's smoothed failure rate without job-type control",
            "random": "uniform random score",
        },
    }
    return res, rows
