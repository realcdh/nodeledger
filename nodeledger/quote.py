"""Pre-deployment quote from the public ledger.

For a market, job length H hours and a budget:
  listed price   = market usd_reward_per_hour x (1 + network_fee_percentage / 100)   (from /api/markets)
  job types      = comparable jobs in that market (class non-F@h by default) split by job type
                   (project | image); one job type can dominate a market's record, so the quote shows the
                   pooled rate, the rate with the largest job type removed, and the median over job types.
  billing        = on-chain, `finish` and `end` pay the node get_reimbursement() = price x min(run time,
                   timeout) whatever the result (nosana-programs, nosana-jobs/src/state.rs), so a failed
                   attempt is billed for its run time ("mid"). Lower (failed attempts free) and upper (billed
                   the full H) are kept as bounds.
  retries        = two models, both shown:
                   independent  - every attempt fails with the pooled rate p: E[attempts] = 1 / (1 - p)
                   correlated   - first attempt fails with p0 (rate without the largest job type); after a
                                  failure the same job type fails again with q, measured on the ledger
                                  (retries.py): E[attempts] = 1 + p0 / (1 - q). A first failure is a signal
                                  to fix the job, not to resubmit it unchanged.
  hosts          = avoid / preferred hosts computed on the same class of jobs as the quote. Nosana can
                   assign a job to one queued host (`nosana job post --host`), also through the credit
                   (API key) path; it has no exclude list.
"""
import statistics
from collections import Counter, defaultdict

from . import retries as retries_mod
from .score import Ledger

CLASSES = {"non_fah": lambda j: j["fah"] == 0, "fah": lambda j: j["fah"] == 1, "all": lambda j: True}
BILLING_SOURCE = ("nosana-programs programs/nosana-jobs/src/state.rs get_reimbursement() = "
                  "get_deposit(min(time_end - time_start, timeout)); instructions/finish.rs and end.rs transfer it to the "
                  "node and refund the rest of the deposit; finish.rs only checks that ipfs_result is not null")


def find_market(markets, key):
    key_l = key.lower()
    for m in markets.values():
        if key_l in (m["address"].lower(), (m["slug"] or "").lower(), (m["name"] or "").lower()):
            return m
    return None


def listed_price(m):
    fee = (m.get("network_fee_percentage") or 0) / 100.0
    return (m.get("usd_reward_per_hour") or 0) * (1 + fee)


def _rate(f, n):
    return (f + 1.0) / (n + 2.0)


def class_context(jobs, job_class):
    """Ledger and measured retry rate for one class; reuse across markets."""
    cj = [j for j in jobs if CLASSES[job_class](j)]
    L = Ledger(cj, now=max(j["te"] or j["ts"] for j in cj)) if cj else None
    cr = retries_mod.conditional_rates(cj) if cj else {}
    return {"ledger": L, "retries": cr, "class": job_class}


def job_type_profile(mj, min_type_jobs=10):
    n = Counter(j["workload"] for j in mj)
    f = Counter(j["workload"] for j in mj if j["y"])
    largest = n.most_common(1)[0][0]
    top_fail = f.most_common(1)[0][0] if f else None
    rest = [j for j in mj if j["workload"] != largest]
    rates = [f[w] / n[w] for w in n if n[w] >= min_type_jobs]
    tot_f = sum(f.values())
    return {
        "job_types": len(n),
        "largest_job_type": {"job_type": largest, "jobs": n[largest], "failed": f[largest],
                             "share_of_jobs": n[largest] / len(mj), "share_of_failures": (f[largest] / tot_f) if tot_f else None},
        "most_failing_job_type": ({"job_type": top_fail, "jobs": n[top_fail], "failed": f[top_fail],
                                   "share_of_failures": f[top_fail] / tot_f} if top_fail else None),
        "rate_pooled": _rate(tot_f, len(mj)),
        "rate_without_largest_job_type": _rate(sum(j["y"] for j in rest), len(rest)) if rest else None,
        "jobs_without_largest_job_type": len(rest),
        "median_rate_over_job_types": statistics.median(rates) if rates else None,
        "job_types_with_min_jobs": len(rates), "min_type_jobs": min_type_jobs,
    }


def quote(jobs, markets, market_key, hours=1.0, budget=70.0, job_class="non_fah", min_jobs=30,
          min_node_jobs=20, top_hosts=5, ctx=None):
    m = find_market(markets, market_key)
    if not m:
        return {"error": f"unknown market {market_key!r}"}
    ctx = ctx or class_context(jobs, job_class)
    L = ctx["ledger"]
    pick = CLASSES[job_class]
    mj = [j for j in jobs if j["market"] == m["address"] and pick(j)]
    price = listed_price(m)
    out = {"market": {"name": m["name"], "slug": m["slug"], "address": m["address"]},
           "hours": hours, "budget_usd": budget, "job_class": job_class,
           "listed_usd_per_hour": price,
           "price_source": "usd_reward_per_hour x (1 + network_fee_percentage/100) from /api/markets",
           "evidence_jobs": len(mj), "evidence_failed": int(sum(j["y"] for j in mj)), "min_jobs": min_jobs,
           "min_node_jobs": min_node_jobs}
    if len(mj) < min_jobs:
        out["estimate"] = None
        out["note"] = f"fewer than {min_jobs} comparable jobs in this market; no estimate shown"
        return out
    prof = job_type_profile(mj)
    out["job_types"] = prof
    p = prof["rate_pooled"]
    # the largest job type is set aside only when the rest still has min_jobs jobs; else the pooled rate is used
    rest_ok = prof["rate_without_largest_job_type"] is not None and prof["jobs_without_largest_job_type"] >= min_jobs
    p0 = prof["rate_without_largest_job_type"] if rest_ok else p
    af = (ctx["retries"] or {}).get("after_failure") or {}
    q = af.get("rate")
    fdur = [(j["te"] - j["ts"]) / 3600.0 for j in mj if j["y"] and j["te"] and j["ts"]]
    d_fail = min(hours, statistics.median(fdur)) if fdur else hours
    base = price * hours
    out["median_failed_duration_h"] = statistics.median(fdur) if fdur else None
    out["billing"] = {"rule": "on-chain: a finished or ended job pays the node for its run time, whatever the result",
                      "source": BILLING_SOURCE}

    def cost(failed_attempts):
        mid = base + failed_attempts * price * d_fail
        return {"expected_failed_attempts": failed_attempts, "expected_attempts": 1 + failed_attempts,
                "cost_lower": base, "cost_mid": mid, "cost_upper": base * (1 + failed_attempts),
                "completed_jobs_in_budget_mid": int(budget // mid) if mid > 0 else None}

    out["estimate"] = {"model": "independent retries at the pooled market rate", "failure_rate": p, **cost(p / (1 - p))}
    if q is not None and q < 1:
        out["estimate_correlated"] = {
            "model": "first attempt at the rate without the largest job type (pooled rate if fewer than min_jobs jobs "
                     "remain); retries of the same job type fail at the measured after-failure rate", "p_first": p0,
            "p_first_source": "without_largest_job_type" if rest_ok else "pooled", "q_after_failure": q,
            "q_source": f"retries.json {job_class}.after_failure ({af.get('failed')}/{af.get('n')}, all markets)",
            **cost(p0 / (1 - q)),
            "advice": "if the first attempt fails, fix the job before resubmitting; an unchanged retry succeeds with "
                      f"probability {1 - q:.3f}"}
    avoid = [e for e in L.flagged(min_jobs=min_node_jobs) if e["node"] in {j["node"] for j in mj}]
    avoid_set = {e["node"] for e in avoid}
    nodes_m = {j["node"] for j in mj}
    rest = [j for j in mj if j["node"] not in avoid_set]
    clean = []
    for n in nodes_m - avoid_set:
        here = [j for j in mj if j["node"] == n]
        if len(here) < min_node_jobs:
            continue
        fh = sum(j["y"] for j in here)
        post = (fh + 20 * p) / (len(here) + 20)  # shrunk toward the market rate
        if post < p:
            clean.append({**L.node_evidence(n), "jobs_in_market_class": len(here), "failed_in_market_class": int(fh),
                          "shrunk_rate_in_market_class": post})
    clean.sort(key=lambda e: (e["shrunk_rate_in_market_class"], -e["jobs_in_market_class"]))
    out["hosts_scope"] = f"node evidence from {job_class} jobs in all markets"
    out["failure_rate_without_avoided_nodes"] = {"rate": _rate(sum(j["y"] for j in rest), len(rest)), "jobs_left": len(rest),
                                                 "note": "in-sample; see backtest avoid_rule for the out-of-sample effect"}
    out["avoid_hosts"] = [{k: e[k] for k in ("node", "jobs", "failed", "expected", "ratio", "p_excess")} for e in avoid]
    out["preferred_hosts"] = clean[:top_hosts]
    out["nodes_seen"] = len(nodes_m)
    hosts = [e["node"] for e in clean[:top_hosts]]
    out["pinning"] = {
        "supported": "assign to one queued host (no exclude list)",
        "source": "nosana-cli src/cli/job/post/command.ts '-h, --host <host>' ('Assign job to host within the market queue'); "
                  "action.ts passes options.host as `node` both to nosana.api.jobs.list (with --api <api key>, credit "
                  "path, POST /jobs/list) and to nosana.jobs.list (wallet path); on-chain Assign removes the host from the "
                  "market queue, so it must be queued",
        "commands": [f"nosana job post --api $NOSANA_API_KEY --market {m['slug']} --host {h} --file job.json" for h in hosts],
        "fallback": "if none of these hosts is queued, post to the market without --host and budget the retries above",
    }
    return out


def all_markets(jobs, markets, hours=1.0, budget=70.0, job_class="non_fah", min_jobs=30):
    ctx = class_context(jobs, job_class)
    rows = []
    for m in markets.values():
        q = quote(jobs, markets, m["address"], hours, budget, job_class, min_jobs, ctx=ctx)
        e = q.get("estimate")
        c = q.get("estimate_correlated") or {}
        jt = q.get("job_types") or {}
        rows.append({"market": m["name"], "slug": m["slug"], "listed_usd_per_hour": q.get("listed_usd_per_hour"),
                     "evidence_jobs": q.get("evidence_jobs"), "evidence_failed": q.get("evidence_failed"),
                     "failure_rate": e and e["failure_rate"],
                     "job_types": jt.get("job_types"),
                     "largest_job_type_share_of_jobs": (jt.get("largest_job_type") or {}).get("share_of_jobs"),
                     "largest_job_type_share_of_failures": (jt.get("largest_job_type") or {}).get("share_of_failures"),
                     "rate_without_largest_job_type": jt.get("rate_without_largest_job_type"),
                     "median_rate_over_job_types": jt.get("median_rate_over_job_types"),
                     "cost_mid": e and e["cost_mid"], "cost_upper": e and e["cost_upper"],
                     "completed_jobs_in_budget_mid": e and e["completed_jobs_in_budget_mid"],
                     "jobs_without_largest_job_type": jt.get("jobs_without_largest_job_type"),
                     "p_first_correlated": c.get("p_first"), "p_first_source": c.get("p_first_source"),
                     "cost_mid_correlated": c.get("cost_mid"), "expected_attempts_correlated": c.get("expected_attempts"),
                     "avoid_hosts": len(q.get("avoid_hosts") or []),
                     "nodes_seen": q.get("nodes_seen")})
    rows.sort(key=lambda r: (r["cost_mid"] is None, r["cost_mid"] or 0))
    return {"retries_used": ctx["retries"].get("after_failure"), "rows": rows}


def _short(addr):
    return addr if len(addr) < 16 else addr[:6] + "…" + addr[-4:]


def render(q, short=False):
    if "error" in q:
        return q["error"]
    A = _short if short else (lambda a: a)
    lines = [f"market      {q['market']['name']} ({q['market']['slug']})",
             f"job         {q['hours']} h, class {q['job_class']}, budget ${q['budget_usd']:.2f}",
             f"listed      ${q['listed_usd_per_hour']:.4f}/h  -> ${q['listed_usd_per_hour'] * q['hours']:.4f} per attempt",
             f"evidence    {q['evidence_jobs']} comparable jobs, {q['evidence_failed']} failed (min {q['min_jobs']})"]
    e = q.get("estimate")
    if not e:
        lines.append("estimate    not shown: " + q.get("note", ""))
        return "\n".join(lines)
    jt = q["job_types"]
    lg = jt["largest_job_type"]
    lines += [f"job types   {jt['job_types']}; largest = {lg['jobs']} jobs ({100 * lg['share_of_jobs']:.0f} %), "
              f"{lg['failed']} of the failures ({100 * (lg['share_of_failures'] or 0):.0f} %)",
              f"failure     pooled {jt['rate_pooled']:.4f}"
              + (f" | without the largest job type {jt['rate_without_largest_job_type']:.4f}"
                 if jt["rate_without_largest_job_type"] is not None else " | only one job type")
              + (f" | median over {jt['job_types_with_min_jobs']} job types {jt['median_rate_over_job_types']:.4f}"
                 if jt["median_rate_over_job_types"] is not None else ""),
              f"billing     failed attempts are paid for their run time on-chain; median failed attempt {q['median_failed_duration_h']:.3f} h",
              f"independent retries   attempts {e['expected_attempts']:.3f}  per completed job ${e['cost_mid']:.4f} "
              f"(bounds ${e['cost_lower']:.4f}-${e['cost_upper']:.4f})  {e['completed_jobs_in_budget_mid']} jobs in budget"]
    c = q.get("estimate_correlated")
    if c:
        lines += [f"correlated retries    first-attempt failure {c['p_first']:.4f}, same job fails again {c['q_after_failure']:.3f}"
                  f" -> attempts {c['expected_attempts']:.3f}  per completed job ${c['cost_mid']:.4f}  {c['completed_jobs_in_budget_mid']} jobs in budget",
                  f"            {c['advice']}"]
    lines.append(f"avoid ({len(q['avoid_hosts'])}, {q['hosts_scope']}):")
    for a in q["avoid_hosts"][:10]:
        pv = "< 1e-15" if a["p_excess"] < 1e-15 else f"{a['p_excess']:.2g}"
        lines.append(f"  {A(a['node'])}  jobs {a['jobs']}  failed {a['failed']}  expected {a['expected']:.2f}  p {pv}")
    lines.append(f"preferred hosts ({len(q['preferred_hosts'])}; >= {q['min_node_jobs']} jobs here, shrunk failure rate below the market's):")
    for h in q["preferred_hosts"]:
        lines.append(f"  {A(h['node'])}  jobs here {h['jobs_in_market_class']}  failed here {h['failed_in_market_class']}")
    for h, cmd in zip(q["preferred_hosts"][:3], q["pinning"]["commands"][:3]):
        lines.append("  $ " + (cmd.replace(h["node"], A(h["node"])) if short else cmd))
    lines.append("pinning     " + q["pinning"]["supported"] + "; " + q["pinning"]["fallback"])
    return "\n".join(lines)
