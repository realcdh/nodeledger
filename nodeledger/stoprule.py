"""What do repeat failures cost, and what would a past-data-only stop rule have saved?

Billing follows the on-chain rule in README §4: a finished job pays the node for min(run time, timeout)
at the market price, whatever the result. Run time = timeEnd - timeStart of the ledger row.
"""
import bisect
from collections import defaultdict

from .quote import listed_price

STRATA = {
    "non_fah": lambda j: not j["fah"],
    "non_fah_visible": lambda j: not j["fah"] and not j["private"],
    "non_fah_private": lambda j: not j["fah"] and j["private"],
    "fah": lambda j: bool(j["fah"]),
}


def billed_hours(j):
    run = max(0, (j["te"] or j["ts"]) - j["ts"])
    if j.get("timeout"):
        run = min(run, j["timeout"])
    return run / 3600.0


def _flags(jobs):
    """Per job id: repeat (previous decided job of the type by start order failed) and
    stop (latest same-type job that ENDED before this one started failed: the rule only uses past data)."""
    by_w = defaultdict(list)
    for j in jobs:
        by_w[j["workload"]].append(j)
    repeat, stop = {}, {}
    for js in by_w.values():
        js.sort(key=lambda j: (j["ts"], j["id"]))
        for a, b in zip(js, js[1:]):
            repeat[b["id"]] = bool(a["y"] and b["y"])
        repeat[js[0]["id"]] = False
        ended = sorted(js, key=lambda j: (j["te"] or j["ts"], j["id"]))
        tes = [j["te"] or j["ts"] for j in ended]
        for j in js:
            k = bisect.bisect_right(tes, j["ts"]) - 1
            stop[j["id"]] = k >= 0 and bool(ended[k]["y"])
    return repeat, stop


def _sum(rows, price):
    h = sum(billed_hours(j) for j in rows)
    usd = sum(billed_hours(j) * price[j["market"]] for j in rows if price.get(j["market"]) is not None)
    unpriced = sum(billed_hours(j) for j in rows if price.get(j["market"]) is None)
    return {"jobs": len(rows), "billed_hours": h, "usd": usd, "unpriced_hours": unpriced}


def _top1(rows, price):
    if not rows:
        return None
    usd = defaultdict(float)
    n = defaultdict(int)
    for j in rows:
        usd[j["workload"]] += billed_hours(j) * (price.get(j["market"]) or 0)
        n[j["workload"]] += 1
    tot = sum(usd.values())
    w = max(usd, key=usd.get)
    return {"job_type": w, "jobs": n[w], "share_of_jobs": n[w] / len(rows), "usd": usd[w],
            "share_of_usd": usd[w] / tot if tot else None}


def stratum(jobs, price):
    repeat, stop = _flags(jobs)
    fails = [j for j in jobs if j["y"]]
    rep = [j for j in fails if repeat[j["id"]]]
    avoided = [j for j in jobs if stop[j["id"]]]
    av_f = [j for j in avoided if j["y"]]
    av_s = [j for j in avoided if not j["y"]]
    all_f = _sum(fails, price)
    rf = _sum(rep, price)
    return {
        "jobs": len(jobs), "failed": len(fails), "failed_billed": all_f,
        "repeat_failures": {**rf, "share_of_failures": len(rep) / len(fails) if fails else None,
                            "share_of_failed_usd": rf["usd"] / all_f["usd"] if all_f["usd"] else None,
                            "top1_job_type": _top1(rep, price)},
        "stop_rule": {
            "jobs_avoided": len(avoided),
            "failed_avoided": _sum(av_f, price),
            "successes_forgone": _sum(av_s, price),
            "share_of_failures_avoided": len(av_f) / len(fails) if fails else None,
            "share_of_failed_usd_avoided": (sum(billed_hours(j) * (price.get(j["market"]) or 0) for j in av_f) / all_f["usd"])
            if all_f["usd"] else None,
            "top1_job_type": _top1(av_f, price),
        },
    }


def run(jobs, markets):
    price = {a: listed_price(m) for a, m in markets.items()}
    out = {
        "definition": {
            "repeat_failure": "failed job whose previous decided job of the same job type (by timeStart) also failed",
            "stop_rule": "skip a job when the latest same-type job that ENDED before it started had failed; resume after "
                         "any success of that type is visible (past data only; the signal is the observed ledger)",
            "billed": "min(timeEnd - timeStart, timeout) hours x market listed $/h "
                      "(usd_reward_per_hour x (1 + network_fee_percentage/100)); one job = one node of the market",
            "successes_forgone": "successful jobs the rule would also have held back; their cost is not a saving",
        },
        "priced": all(j["market"] in price for j in jobs),
    }
    for k, f in STRATA.items():
        out[k] = stratum([j for j in jobs if f(j)], price)
    return out
