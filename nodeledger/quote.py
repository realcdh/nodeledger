"""Pre-deployment quote from the public ledger.

For a market, job length H hours and a budget:
  listed price  = market usd_reward_per_hour x (1 + network_fee_percentage / 100)   (from /api/markets)
  p             = smoothed failure rate of comparable jobs in that market (workload class: non-F@h by default)
  cost bounds   = lower: failed attempts not billed         -> price x H
                  mid:   failed attempt billed for the median observed failed-job duration (capped at H)
                  upper: failed attempt billed for the full H -> price x H / (1 - p)
  hosts         = nodes to avoid (excess failures vs their job types, with counts) and nodes with clean
                  evidence in this market. Nosana's CLI can assign a job to one queued host
                  (`nosana job post --market <m> --host <address>`); it has no exclude list.
"""
import statistics

from .score import Ledger

CLASSES = {"non_fah": lambda j: j["fah"] == 0, "fah": lambda j: j["fah"] == 1, "all": lambda j: True}


def find_market(markets, key):
    key_l = key.lower()
    for m in markets.values():
        if key_l in (m["address"].lower(), (m["slug"] or "").lower(), (m["name"] or "").lower()):
            return m
    return None


def listed_price(m):
    fee = (m.get("network_fee_percentage") or 0) / 100.0
    return (m.get("usd_reward_per_hour") or 0) * (1 + fee)


def quote(jobs, markets, market_key, hours=1.0, budget=70.0, job_class="non_fah", min_jobs=30,
          min_node_jobs=20, now=None, top_hosts=5, ledger=None):
    m = find_market(markets, market_key)
    if not m:
        return {"error": f"unknown market {market_key!r}"}
    now = now or max(j["te"] or j["ts"] for j in jobs)
    L = ledger or Ledger(jobs, now=now)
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
    nodes_m = {j["node"] for j in mj}
    f = sum(j["y"] for j in mj)
    p = (f + 1.0) / (len(mj) + 2.0)
    fdur = [(j["te"] - j["ts"]) / 3600.0 for j in mj if j["y"] and j["te"] and j["ts"]]
    d_fail = min(hours, statistics.median(fdur)) if fdur else hours
    base = price * hours

    def costs(pp):
        retries = pp / (1 - pp)
        return {"failure_rate": pp, "expected_attempts": 1 / (1 - pp),
                "cost_lower": base, "cost_mid": base + retries * price * d_fail, "cost_upper": base / (1 - pp),
                "completed_jobs_in_budget_mid": int(budget // (base + retries * price * d_fail)) if base > 0 else None}

    avoid = [e for e in L.flagged(min_jobs=min_node_jobs) if e["node"] in nodes_m]
    avoid_set = {e["node"] for e in avoid}
    rest = [j for j in mj if j["node"] not in avoid_set]
    p_rest = (sum(j["y"] for j in rest) + 1.0) / (len(rest) + 2.0)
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
    out["median_failed_duration_h"] = statistics.median(fdur) if fdur else None
    out["estimate"] = costs(p)
    out["estimate_without_avoided_nodes"] = {**costs(p_rest), "jobs_left": len(rest),
                                             "note": "in-sample; see backtest avoid_rule for the out-of-sample effect"}
    out["avoid_hosts"] = [{k: e[k] for k in ("node", "jobs", "failed", "expected", "ratio", "p_excess")} for e in avoid]
    out["preferred_hosts"] = clean[:top_hosts]
    out["nodes_seen"] = len(nodes_m)
    hosts = [e["node"] for e in clean[:top_hosts]]
    out["pinning"] = {
        "supported": "assign to one host (no exclude list)",
        "source": "nosana-cli src/cli/job/post/command.ts option '-h, --host <host>' ('Assign job to host within the market queue'); "
                  "nosana-kit jobs.assign({market, node, ...}); on-chain Assign needs the host to be queued in the market",
        "commands": [f"nosana job post --market {m['slug']} --host {h} --file job.json" for h in hosts],
        "fallback": "if none of these hosts is queued, post to the market without --host and budget the retries above",
    }
    return out


def all_markets(jobs, markets, hours=1.0, budget=70.0, job_class="non_fah", min_jobs=30):
    rows = []
    L = Ledger(jobs, now=max(j["te"] or j["ts"] for j in jobs))
    for m in markets.values():
        q = quote(jobs, markets, m["address"], hours, budget, job_class, min_jobs, ledger=L)
        e = q.get("estimate")
        rows.append({"market": m["name"], "slug": m["slug"], "listed_usd_per_hour": q.get("listed_usd_per_hour"),
                     "evidence_jobs": q.get("evidence_jobs"), "evidence_failed": q.get("evidence_failed"),
                     "failure_rate": e and e["failure_rate"], "cost_mid": e and e["cost_mid"],
                     "cost_upper": e and e["cost_upper"],
                     "completed_jobs_in_budget_mid": e and e["completed_jobs_in_budget_mid"],
                     "avoid_hosts": len(q.get("avoid_hosts") or []),
                     "failure_rate_without_avoided": (q.get("estimate_without_avoided_nodes") or {}).get("failure_rate"),
                     "nodes_seen": q.get("nodes_seen")})
    rows.sort(key=lambda r: (r["cost_mid"] is None, r["cost_mid"] or 0))
    return rows


def render(q):
    if "error" in q:
        return q["error"]
    lines = [f"market      {q['market']['name']} ({q['market']['slug']})",
             f"job         {q['hours']} h, class {q['job_class']}, budget ${q['budget_usd']:.2f}",
             f"listed      ${q['listed_usd_per_hour']:.4f}/h  -> ${q['listed_usd_per_hour'] * q['hours']:.4f} per attempt",
             f"evidence    {q['evidence_jobs']} comparable jobs, {q['evidence_failed']} failed (min {q['min_jobs']})"]
    e = q.get("estimate")
    if not e:
        lines.append("estimate    not shown: " + q.get("note", ""))
        return "\n".join(lines)
    w = q["estimate_without_avoided_nodes"]
    lines += [f"failure     {e['failure_rate']:.4f}  -> expected attempts {e['expected_attempts']:.3f}",
              f"median failed-attempt duration {q['median_failed_duration_h']:.3f} h",
              f"per completed job  lower ${e['cost_lower']:.4f}  mid ${e['cost_mid']:.4f}  upper ${e['cost_upper']:.4f}",
              f"completed jobs in budget (mid)  {e['completed_jobs_in_budget_mid']}",
              f"without avoid-list nodes: failure {w['failure_rate']:.4f}, mid ${w['cost_mid']:.4f}, "
              f"{w['completed_jobs_in_budget_mid']} jobs in budget ({w['note']})",
              f"avoid ({len(q['avoid_hosts'])}):"]
    for a in q["avoid_hosts"][:10]:
        pv = "< 1e-15" if a["p_excess"] < 1e-15 else f"{a['p_excess']:.2g}"
        lines.append(f"  {a['node']}  jobs {a['jobs']}  failed {a['failed']}  expected {a['expected']:.2f}  p {pv}")
    lines.append(f"preferred hosts ({len(q['preferred_hosts'])}; >= {q.get('min_node_jobs', 20)} jobs here, shrunk failure rate below the market's):")
    for c in q["preferred_hosts"]:
        lines.append(f"  {c['node']}  jobs here {c['jobs_in_market_class']}  failed here {c['failed_in_market_class']}")
    for c in q["pinning"]["commands"][:3]:
        lines.append("  $ " + c)
    lines.append("pinning     " + q["pinning"]["supported"] + "; " + q["pinning"]["fallback"])
    return "\n".join(lines)
