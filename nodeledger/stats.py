"""Small metric helpers (numpy only)."""
import math

import numpy as np


def rankdata(x):
    """Average ranks (1-based) with ties, vectorised."""
    x = np.asarray(x, dtype=float)
    _, inv, counts = np.unique(x, return_inverse=True, return_counts=True)
    cum = np.cumsum(counts)
    avg = cum - (counts - 1) / 2.0
    return avg[inv]


def auc(y, s):
    """Mann-Whitney AUC; None when one class is missing."""
    y = np.asarray(y, dtype=int)
    s = np.asarray(s, dtype=float)
    n1 = int(y.sum())
    n0 = len(y) - n1
    if n1 == 0 or n0 == 0:
        return None
    r = rankdata(s)
    return float((r[y == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))


def brier(y, p):
    y = np.asarray(y, dtype=float)
    p = np.asarray(p, dtype=float)
    return float(np.mean((p - y) ** 2)) if len(y) else None


def log_loss(y, p, eps=1e-6):
    y = np.asarray(y, dtype=float)
    p = np.clip(np.asarray(p, dtype=float), eps, 1 - eps)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p))) if len(y) else None


def calibration(y, p, bins=10):
    """Quantile bins of the prediction: mean predicted vs observed rate."""
    y = np.asarray(y, dtype=float)
    p = np.asarray(p, dtype=float)
    if len(y) == 0:
        return []
    order = np.argsort(p, kind="mergesort")
    out = []
    for chunk in np.array_split(order, min(bins, len(y))):
        if len(chunk) == 0:
            continue
        out.append({"n": int(len(chunk)), "pred": float(p[chunk].mean()), "obs": float(y[chunk].mean())})
    return out


def cluster_bootstrap(y, scores, clusters, reps=1000, seed=7, pairs=None):
    """Resample clusters (nodes) with replacement; percentile 95 % CIs for AUC of each scorer
    and for AUC differences listed in `pairs` [(a, b), ...] (a minus b)."""
    rng = np.random.default_rng(seed)
    y = np.asarray(y, dtype=int)
    clusters = np.asarray(clusters)
    uniq, inv = np.unique(clusters, return_inverse=True)
    members = [np.flatnonzero(inv == k) for k in range(len(uniq))]
    names = list(scores)
    S = {k: np.asarray(v, dtype=float) for k, v in scores.items()}
    draws = {k: [] for k in names}
    diffs = {f"{a} - {b}": [] for a, b in (pairs or [])}
    for _ in range(reps):
        pick = rng.integers(0, len(uniq), len(uniq))
        idx = np.concatenate([members[k] for k in pick])
        yy = y[idx]
        if yy.sum() == 0 or yy.sum() == len(yy):
            continue
        vals = {k: auc(yy, S[k][idx]) for k in names}
        for k in names:
            draws[k].append(vals[k])
        for a, b in (pairs or []):
            diffs[f"{a} - {b}"].append(vals[a] - vals[b])

    def ci(v):
        if len(v) < 50:
            return None
        return [float(np.percentile(v, 2.5)), float(np.percentile(v, 97.5))]

    return {"auc_ci": {k: ci(v) for k, v in draws.items()},
            "diff_ci": {k: ci(v) for k, v in diffs.items()},
            "reps_used": len(next(iter(draws.values()))) if draws else 0}


def poisson_sf(k, mu):
    """P(X >= k) for X ~ Poisson(mu), summed in log space."""
    if k <= 0:
        return 1.0
    if mu <= 0:
        return 0.0
    cdf = sum(math.exp(i * math.log(mu) - mu - math.lgamma(i + 1)) for i in range(k))
    return min(1.0, max(0.0, 1.0 - cdf))
