"""How much of the failure variation belongs to the node and how much to the job?

1. Cross-validated logistic regressions on one-hot market / workload / node (held-out pseudo-R2).
2. Mixed logistic (variational Bayes, statsmodels): latent-scale variance of node, workload and market effects.
3. Permutation test inside job-type strata (workload x market, and workload x market x UTC day) that ran
   on >= 2 nodes: are failures spread over nodes more unevenly than chance? The day version keeps a job
   type that was broken for a few days from making whichever nodes ran it then look bad.
4. Concentration of excess failures (observed minus job-type expected) over nodes.
"""
import math
import warnings
from collections import defaultdict

import numpy as np

from .stats import poisson_sf


def _codes(values):
    uniq = {}
    return np.array([uniq.setdefault(v, len(uniq)) for v in values]), len(uniq)


def cv_decomposition(jobs, folds=5, C=1.0, seed=3):
    from scipy import sparse
    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import StratifiedKFold

    y = np.array([j["y"] for j in jobs])
    blocks = {}
    for key in ("market", "workload", "node"):
        c, k = _codes([j[key] for j in jobs])
        blocks[key] = sparse.csr_matrix((np.ones(len(c)), (np.arange(len(c)), c)), shape=(len(c), k))
    models = {"market": ["market"], "market+workload": ["market", "workload"], "market+node": ["market", "node"],
              "market+workload+node": ["market", "workload", "node"], "workload+node": ["workload", "node"]}
    skf = StratifiedKFold(n_splits=folds, shuffle=True, random_state=seed)
    ll = defaultdict(float)
    for tr, te in skf.split(np.zeros(len(y)), y):
        p0 = y[tr].mean()
        ll["null"] += -np.sum(y[te] * np.log(p0) + (1 - y[te]) * np.log(1 - p0))
        for name, parts in models.items():
            X = sparse.hstack([blocks[p] for p in parts]).tocsr()
            m = LogisticRegression(C=C, max_iter=2000)
            m.fit(X[tr], y[tr])
            p = np.clip(m.predict_proba(X[te])[:, 1], 1e-6, 1 - 1e-6)
            ll[name] += -np.sum(y[te] * np.log(p) + (1 - y[te]) * np.log(1 - p))
    r2 = {k: 1 - v / ll["null"] for k, v in ll.items() if k != "null"}
    return {
        "n": int(len(y)), "failed": int(y.sum()), "folds": folds, "C": C,
        "heldout_log_loss_per_job": {k: v / len(y) for k, v in ll.items()},
        "heldout_pseudo_r2": r2,
        "unique_node": r2["market+workload+node"] - r2["market+workload"],
        "unique_workload": r2["market+workload+node"] - r2["market+node"],
    }


def mixed_logit(jobs, seed=5):
    from scipy import sparse
    from statsmodels.genmod.bayes_mixed_glm import BinomialBayesMixedGLM

    y = np.array([j["y"] for j in jobs], dtype=float)
    cols, ident, sizes = [], [], {}
    for g, key in enumerate(("node", "workload", "market")):
        c, k = _codes([j[key] for j in jobs])
        cols.append(sparse.csr_matrix((np.ones(len(c)), (np.arange(len(c)), c)), shape=(len(c), k)))
        ident += [g] * k
        sizes[key] = k
    Z = sparse.hstack(cols).tocsr()
    X = np.ones((len(y), 1))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        model = BinomialBayesMixedGLM(y, X, Z, np.array(ident), vcp_p=1.0, fe_p=2.0)
        res = model.fit_vb()
    sd = {k: float(math.exp(res.vcp_mean[i])) for i, k in enumerate(("node", "workload", "market"))}
    var = {k: v ** 2 for k, v in sd.items()}
    resid = math.pi ** 2 / 3
    tot = sum(var.values()) + resid
    return {"method": "BinomialBayesMixedGLM.fit_vb (statsmodels), random intercepts for node, workload, market",
            "n": int(len(y)), "levels": sizes, "sd_logit": sd,
            "latent_variance_share": {**{k: v / tot for k, v in var.items()}, "residual(pi^2/3)": resid / tot},
            "node_share_of_grouped_variance": var["node"] / sum(var.values()) if sum(var.values()) else None}


def _key(j, by_day=False):
    return (j["workload"], j["market"], j["ts"] // 86400) if by_day else (j["workload"], j["market"])


def _strata(jobs, min_nodes=2, by_day=False):
    by = defaultdict(list)
    for j in jobs:
        by[_key(j, by_day)].append(j)
    keep = {}
    for k, js in by.items():
        if len({j["node"] for j in js}) >= min_nodes and 0 < sum(j["y"] for j in js) < len(js):
            keep[k] = js
    return keep


def permutation_test(jobs, reps=999, seed=13, min_nodes=2, by_day=False):
    strata = _strata(jobs, min_nodes, by_day)
    rows = [(si, j["node"], j["y"]) for si, js in enumerate(strata.values()) for j in js]
    if not rows:
        return {"strata": 0}
    s = np.array([r[0] for r in rows])
    ncode, _ = _codes([r[1] for r in rows])
    y = np.array([r[2] for r in rows], dtype=float)
    cell, ncell = _codes(list(zip(s.tolist(), ncode.tolist())))
    cnt = np.bincount(cell, minlength=ncell).astype(float)
    srate = np.bincount(s, weights=y) / np.bincount(s)
    cell_stratum = np.zeros(ncell, dtype=int)
    cell_stratum[cell] = s
    E = cnt * srate[cell_stratum]

    def stat(yy):
        F = np.bincount(cell, weights=yy, minlength=ncell)
        return float(np.sum((F - E) ** 2 / np.where(E > 0, E, 1)))

    obs = stat(y)
    rng = np.random.default_rng(seed)
    ge = 0
    null = []
    for _ in range(reps):
        order = np.lexsort((rng.random(len(y)), s))      # shuffle inside each stratum
        yy = np.empty_like(y)
        yy[np.sort(order)] = y[order]                     # rows are grouped by stratum already
        v = stat(yy)
        null.append(v)
        ge += v >= obs
    return {"strata": len(strata), "by": "job type x market x UTC day" if by_day else "job type x market",
            "jobs": int(len(y)), "failed": int(y.sum()), "nodes": int(len(set(ncode.tolist()))),
            "statistic": "sum over (stratum, node) of (F - E)^2 / E, E = node jobs x stratum failure rate",
            "observed": obs, "null_mean": float(np.mean(null)), "null_p95": float(np.percentile(null, 95)),
            "reps": reps, "p_value": (ge + 1) / (reps + 1)}


def concentration(jobs, min_nodes=2, top=(1, 5, 10, 20)):
    """Excess failures per node inside multi-node strata; how few nodes carry them."""
    strata = _strata(jobs, min_nodes)
    F, E, N = defaultdict(float), defaultdict(float), defaultdict(int)
    tot_f = 0
    for js in strata.values():
        rate = sum(j["y"] for j in js) / len(js)
        for j in js:
            F[j["node"]] += j["y"]
            E[j["node"]] += rate
            N[j["node"]] += 1
            tot_f += j["y"]
    nodes = sorted(F, key=lambda n: -(F[n] - E[n]))
    excess = [max(0.0, F[n] - E[n]) for n in nodes]
    tot_excess = sum(excess)
    pval = {n: poisson_sf(int(F[n]), E[n]) for n in nodes}
    sig = [n for n in nodes if N[n] >= 20 and F[n] >= 3 and pval[n] < 0.01]
    bonf = 0.01 / len(nodes) if nodes else 0
    sig_bonf = [n for n in sig if pval[n] < bonf]
    by_fail = sorted(F.values(), reverse=True)
    lorenz = []
    cum = 0.0
    for i, f in enumerate(by_fail, 1):
        cum += f
        if i in (1, 2, 5, 10, 20, 50, 100) or i == len(by_fail):
            lorenz.append({"nodes": i, "node_share": i / len(by_fail), "failure_share": cum / tot_f if tot_f else None})
    return {"strata": len(strata), "nodes": len(nodes), "jobs": int(sum(N.values())), "failed": int(tot_f),
            "excess_failures": tot_excess, "excess_share_of_failures": tot_excess / tot_f if tot_f else None,
            "top_excess_share": {str(k): (sum(excess[:k]) / tot_f if tot_f else None) for k in top},
            "significant_nodes": {"rule": "jobs >= 20, failed >= 3, one-sided Poisson P(F >= f | E) < 0.01",
                                   "count": len(sig), "jobs": int(sum(N[n] for n in sig)),
                                   "failed": int(sum(F[n] for n in sig)),
                                   "expected": float(sum(E[n] for n in sig)),
                                   "bonferroni_alpha": bonf, "count_bonferroni": len(sig_bonf),
                                   "nodes": [{"node": n, "jobs": N[n], "failed": int(F[n]), "expected": E[n], "p": pval[n],
                                              "survives_bonferroni": n in sig_bonf} for n in sig]},
            "lorenz_failures": lorenz}


STRATA = {"all": lambda j: True, "fah": lambda j: j["fah"] == 1, "non_fah": lambda j: j["fah"] == 0,
          "non_fah_visible": lambda j: j["fah"] == 0 and j["private"] == 0,
          "non_fah_private": lambda j: j["fah"] == 0 and j["private"] == 1}


def _shares(ml):
    return ml.get("latent_variance_share") if isinstance(ml, dict) else None


def run(jobs, reps=999):
    out = {}
    for name, pick in STRATA.items():
        sub = [j for j in jobs if pick(j)]
        block = {"n": len(sub), "failed": int(sum(j["y"] for j in sub))}
        if block["failed"] >= 10:
            block["cv_logistic"] = cv_decomposition(sub)
            try:
                block["mixed_logit"] = mixed_logit(sub)
                if block["mixed_logit"]["levels"]["workload"] < 5:
                    block["mixed_logit"]["note"] = (f"only {block['mixed_logit']['levels']['workload']} job-type levels; "
                                                    "the job-type variance is not identifiable here, compare node vs residual only")
            except Exception as e:  # report, do not hide
                block["mixed_logit"] = {"error": repr(e)[:300]}
            block["permutation"] = permutation_test(sub, reps=reps)
            block["permutation_by_day"] = permutation_test(sub, reps=reps, by_day=True)
            block["concentration"] = concentration(sub)
            if name in ("fah", "non_fah", "non_fah_visible"):
                fails = defaultdict(lambda: [0, 0])
                for j in sub:
                    fails[j["node"]][0] += j["y"]
                    fails[j["node"]][1] += 1
                sig = block["concentration"]["significant_nodes"]["nodes"]
                # drop the significant node with the largest excess (failed - expected); else the one with most failures
                top = max(sig, key=lambda e: e["failed"] - e["expected"])["node"] if sig else max(fails, key=lambda n: fails[n][0])
                rest = [j for j in sub if j["node"] != top]
                loo = {"rule": "drop the node with the largest excess failures (failed - expected) among this stratum's significant nodes", "dropped_node": top, "dropped_jobs": fails[top][1], "dropped_failed": fails[top][0],
                       "n": len(rest), "failed": int(sum(j["y"] for j in rest)),
                       "permutation": permutation_test(rest, reps=reps),
                       "permutation_by_day": permutation_test(rest, reps=reps, by_day=True)}
                try:
                    ml = mixed_logit(rest)
                    loo["mixed_logit"] = {"levels": ml["levels"], "sd_logit": ml["sd_logit"],
                                          "latent_variance_share": ml["latent_variance_share"]}
                except Exception as e:
                    loo["mixed_logit"] = {"error": repr(e)[:300]}
                block["without_top_failure_node"] = loo
        out[name] = block
    a = {e["node"] for e in out.get("all", {}).get("concentration", {}).get("significant_nodes", {}).get("nodes", [])}
    f = {e["node"] for e in out.get("fah", {}).get("concentration", {}).get("significant_nodes", {}).get("nodes", [])}
    out["significant_set_overlap"] = {"all": len(a), "fah": len(f), "both": len(a & f),
                                      "only_all": sorted(a - f), "only_fah": sorted(f - a)}
    return out
