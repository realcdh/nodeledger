"""Time-split backtest: fit on jobs that ENDED before a split, score jobs that START in the next window."""
import numpy as np

from .score import DAY, SCORERS, Ledger
from . import stats

STRATA = {"all": lambda j: True, "fah": lambda j: j["fah"] == 1, "non_fah": lambda j: j["fah"] == 0}
PAIRS = [("node_score", "market_avg"), ("node_score", "node_prev"), ("node_score", "job_baseline"),
         ("node_score", "random")]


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
    out = []
    for s in split_points(t_start, t_end, first_day, step_days):
        train = [j for j in jobs if j["ts"] >= t_start and j["te"] is not None and j["te"] < s]
        test = [j for j in jobs if s <= j["ts"] < s + step_days * DAY]
        if not train or not test:
            continue
        L = Ledger(train, now=s, **ledger_kw)
        flagged = {e["node"] for e in L.flagged()}
        for j in test:
            row = {"split": s, "id": j["id"], "y": j["y"], "node": j["node"], "market": j["market"],
                   "fah": j["fah"], "seen_node": int(j["node"] in L.Nraw), "flagged": int(j["node"] in flagged)}
            for name, f in SCORERS.items():
                row[name] = f(L, j)
            row["random"] = float(rng.random())
            out.append(row)
    return out


def evaluate(rows, reps=1000, seed=7):
    names = list(SCORERS) + ["random"]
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
        }
        res[sname] = block
    return res


def run(jobs, t_start, t_end, first_day=10, step_days=4, reps=1000, **ledger_kw):
    rows = predict(jobs, t_start, t_end, first_day=first_day, step_days=step_days, **ledger_kw)
    res = evaluate(rows, reps=reps)
    res["design"] = {
        "train": "jobs with timeEnd < split (no outcome leakage)", "test": f"jobs with timeStart in [split, split + {step_days} d)",
        "splits_utc": sorted({int(r['split']) for r in rows}), "first_split_day": first_day, "step_days": step_days,
        "ledger": ledger_kw or {"k_job": 20.0, "a_node": 1.0, "half_life_days": 7.0},
        "scorers": {
            "node_score": "workload x market baseline times node observed/expected failures (time-decayed)",
            "job_baseline": "workload (project|image) x market smoothed failure rate; no node information",
            "market_avg": "baseline 1: market's training failure rate",
            "node_prev": "baseline 2: outcome of the node's previous training job (global rate if unseen)",
            "node_rate_raw": "node's smoothed failure rate without job-type control",
            "random": "uniform random score",
        },
    }
    return res, rows
