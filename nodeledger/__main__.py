"""nodeledger: node history and retry-aware quotes from Nosana's public job ledger.

usage:
  python3 -m nodeledger collect  [--days 30] [--end 2026-12-12T19:00] [--workers 4]
  python3 -m nodeledger build    [--force]
  python3 -m nodeledger analyze  [--reps 1000]          # summary, backtest, attribution, quotes -> results/
  python3 -m nodeledger stoprule                        # repeat-failure cost and stop rule -> results/stop_rule.json
  python3 -m nodeledger quote    --market nvidia-4090 [--hours 1] [--budget 70] [--class non_fah|fah|all]
  python3 -m nodeledger fah      [--limit 700]          # optional F@h throughput table
  python3 -m nodeledger report                          # results/*.json -> docs/index.html
"""
import argparse
import calendar
import collections
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(ROOT, "data", "raw")
DB = os.path.join(ROOT, "data", "ledger.sqlite")
RES = os.path.join(ROOT, "results")


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _write(name, obj):
    os.makedirs(RES, exist_ok=True)
    with open(os.path.join(RES, name), "w") as f:
        json.dump(obj, f, indent=1, sort_keys=False)
        f.write("\n")


def cmd_collect(a):
    from .collect import collect
    end = calendar.timegm(time.strptime(a.end, "%Y-%m-%dT%H:%M")) if a.end else int(time.time()) // 3600 * 3600
    s = collect(RAW, end, a.days, workers=a.workers, deadline_s=a.deadline,
                log=lambda m: print(time.strftime("%H:%M:%S"), m, flush=True))
    with open(os.path.join(RAW, "collect_run.json"), "w") as f:
        json.dump(s, f, indent=1)
    print(json.dumps({k: v for k, v in s.items() if k != "chunks"}))


def cmd_build(a):
    from .db import build
    n = build(RAW, DB, force=a.force)
    print(f"ledger: {n} jobs -> {os.path.relpath(DB, ROOT)}")


def window(jobs):
    """Contiguous collected window from the chunk state files (fully walked chunks only)."""
    import glob
    st = []
    for p in glob.glob(os.path.join(glob.escape(RAW), "chunk_*.state.json")):
        with open(p) as f:
            st.append(json.load(f))
    done = sorted((s["start"], s["end"]) for s in st if s.get("done"))
    if not done:
        return min(j["ts"] for j in jobs), max(j["ts"] for j in jobs), st
    # newest contiguous run of done chunks
    end = done[-1][1]
    start = done[-1][0]
    for s0, e0 in reversed(done[:-1]):
        if e0 == start:
            start = s0
        else:
            break
    return start, end, st


def summary(all_rows, jobs, markets, t0, t1, st):
    import sqlite3
    con = sqlite3.connect(DB)
    status = dict(con.execute("SELECT COALESCE(status,'null'), COUNT(*) FROM jobs WHERE ts>=? AND ts<? GROUP BY 1",
                              (t0, t1)).fetchall())
    con.close()
    y = [j["y"] for j in jobs]
    cnt = lambda key: collections.Counter(j[key] for j in jobs)
    fails_by_node = collections.Counter(j["node"] for j in jobs if j["y"])
    mname = {m["address"]: m["name"] for m in markets.values()}
    return {
        "window_utc": [_iso(t0), _iso(t1)], "days": round((t1 - t0) / 86400, 2),
        "api": {"jobs": "https://dashboard.k8s.prd.nos.ci/api/jobs?limit=50&state=COMPLETED&cursor=<base64url('<timeStart>:<id>')>",
                "markets": "https://dashboard.k8s.prd.nos.ci/api/markets",
                "paging": "offset is capped at 10,000 (HTTP 422 'use cursor'); nextCursor = base64url('<timeStart>:<id>') "
                          "without padding; a synthesised cursor '<chunk_end>:2147483647' starts each day-long chunk",
                "example_urls": [u for s in st for u in s.get("urls", [])][:3],
                "total_completed_reported_by_api": max((s.get("totalJobs") or 0) for s in st) if st else None},
        "chunks": {"done": sum(1 for s in st if s.get("done")), "total": len(st),
                   "pages": sum(s.get("pages", 0) for s in st)},
        "jobs_in_window_all_statuses": sum(status.values()), "status_counts": status,
        "jobs_decided": len(jobs), "failed": int(sum(y)), "failure_rate": sum(y) / len(y) if y else None,
        "fah_jobs": int(sum(j["fah"] for j in jobs)), "fah_failed": int(sum(j["y"] for j in jobs if j["fah"])),
        "non_fah_jobs": int(sum(1 - j["fah"] for j in jobs)),
        "non_fah_failed": int(sum(j["y"] for j in jobs if not j["fah"])),
        "private_definition_jobs": int(sum(j["private"] for j in jobs)),
        "non_fah_private_jobs": int(sum(1 for j in jobs if not j["fah"] and j["private"])),
        "non_fah_private_failed": int(sum(j["y"] for j in jobs if not j["fah"] and j["private"])),
        "non_fah_visible_jobs": int(sum(1 for j in jobs if not j["fah"] and not j["private"])),
        "non_fah_visible_failed": int(sum(j["y"] for j in jobs if not j["fah"] and not j["private"])),
        "markets_in_api": len(markets), "markets_seen": len(cnt("market")), "nodes": len(cnt("node")),
        "projects": len(cnt("project")), "payers": len(cnt("payer")), "workloads": len(cnt("workload")),
        "images": len(cnt("image")),
        "top_projects_share": [round(v / len(jobs), 4) for _, v in cnt("project").most_common(5)],
        "top_payer_share": round(cnt("payer").most_common(1)[0][1] / len(jobs), 4),
        "nodes_with_failures": len(fails_by_node),
        "top_images": [{"image": k, "jobs": v} for k, v in cnt("image").most_common(8)],
        "markets": [{"market": mname.get(k, k), "jobs": v, "failed": int(sum(j["y"] for j in jobs if j["market"] == k))}
                    for k, v in cnt("market").most_common()],
    }


def cmd_analyze(a):
    from .db import load
    from . import backtest, attribution, quote, retries
    all_rows, markets = load(DB, statuses=("success", "failed"))
    t0, t1, st = window(all_rows)
    jobs = [j for j in all_rows if t0 <= j["ts"] < t1]
    t = time.time()
    s = summary(all_rows, jobs, markets, t0, t1, st)
    _write("collect_summary.json", s)
    print(f"summary: {s['jobs_decided']} decided jobs, {s['failed']} failed, window {s['window_utc']}", flush=True)
    _write("retries.json", retries.run(jobs))
    bt, rows = backtest.run(jobs, t0, t1, first_day=a.first_day, step_days=a.step_days, reps=a.reps)
    # sensitivity: Folding@home without its single most-failing node
    fah = [j for j in jobs if j["fah"] == 1]
    fails = collections.Counter(j["node"] for j in fah if j["y"])
    if fails:
        top, nf = fails.most_common(1)[0]
        rows2 = backtest.predict([j for j in jobs if j["node"] != top], t0, t1, first_day=a.first_day, step_days=a.step_days)
        ev = backtest.evaluate([r for r in rows2 if r["fah"] == 1], reps=a.reps)["all"]
        bt["fah_without_top_failure_node"] = {"dropped_node": top, "dropped_fah_jobs": sum(1 for j in fah if j["node"] == top),
                                              "dropped_fah_failed": nf, **ev}
    _write("backtest.json", bt)
    print(f"backtest done ({time.time() - t:.0f}s)", flush=True)
    at = attribution.run(jobs, reps=min(999, a.reps))
    _write("attribution.json", at)
    print(f"attribution done ({time.time() - t:.0f}s)", flush=True)
    qs = {"generated_from_window_utc": s["window_utc"], "hours": 1.0, "budget_usd": 70.0, "class": "non_fah", "min_jobs": 30,
          "budget_source": "https://decentralizeai.tech/claim/nosana ('$70 worth of compute credits')",
          "markets": quote.all_markets(jobs, markets, 1.0, 70.0, "non_fah", 30),
          "markets_fah": quote.all_markets(jobs, markets, 1.0, 70.0, "fah", 30)}
    ex = [r for r in qs["markets"]["rows"] if r["cost_mid"] is not None]
    if ex:
        # the organizer's credit page uses an NVIDIA 5090 as its example; fall back to the best-evidenced market
        pick = next((r for r in ex if r["slug"] == "nvidia-5090"), None) or max(ex, key=lambda r: r["evidence_jobs"])
        qs["example"] = quote.quote(jobs, markets, pick["slug"], 1.0, 70.0, "non_fah", 30)
        qs["example_fah"] = quote.quote(jobs, markets, pick["slug"], 1.0, 70.0, "fah", 30)
    _write("quotes.json", qs)
    print(f"quotes done ({time.time() - t:.0f}s)")


def cmd_quote(a):
    from .db import load
    from . import quote
    rows, markets = load(DB)
    t0, t1, _ = window(rows)
    jobs = [j for j in rows if t0 <= j["ts"] < t1]
    q = quote.quote(jobs, markets, a.market, a.hours, a.budget, a.job_class, a.min_jobs)
    print(json.dumps(q, indent=1) if a.json else quote.render(q, short=a.short))


def cmd_fah(a):
    from .db import load
    from . import fah
    from .quote import listed_price
    rows, markets = load(DB)
    t0, t1, _ = window(rows)
    jobs = [j for j in rows if t0 <= j["ts"] < t1 and j.get("ipfs_result")]
    pick = fah.sample(jobs, per_node=a.per_node, limit=a.limit)
    t = time.time()
    res = fah.fetch(pick, workers=8)
    with open(os.path.join(ROOT, "data", "fah_parsed.json"), "w") as f:
        json.dump(res, f)
    out = fah.table(res, markets, listed_price)
    out["window_utc"] = [_iso(t0), _iso(t1)]
    out["gateway"] = fah.GATEWAY + "<ipfsResult>"
    out["seconds"] = round(time.time() - t, 1)
    _write("fah_throughput.json", out)
    print(f"fah: {out['fetched']}/{out['requested']} docs, {len(out['rows'])} rows, {out['seconds']}s")


def cmd_stoprule(a):
    from .db import load
    from . import stoprule
    rows, markets = load(DB)
    t0, t1, _ = window(rows)
    res = stoprule.run([j for j in rows if t0 <= j["ts"] < t1], markets)
    _write("stop_rule.json", res)
    for k in stoprule.STRATA:
        r = res[k]
        rf, sr = r["repeat_failures"], r["stop_rule"]
        print(f"{k:16s} failures {r['failed']:5d}  repeat {rf['jobs']:5d} ({rf['share_of_failures']:.1%}) "
              f"{rf['billed_hours']:8.1f} h ${rf['usd']:8.2f}  | stop rule avoids {sr['failed_avoided']['jobs']} failed "
              f"{sr['failed_avoided']['billed_hours']:.1f} h ${sr['failed_avoided']['usd']:.2f}, "
              f"holds back {sr['successes_forgone']['jobs']} successes")


def cmd_report(a):
    from .report import render
    out = os.path.join(ROOT, "docs", "index.html")
    render(RES, out)
    print("wrote", os.path.relpath(out, ROOT))


def main(argv=None):
    p = argparse.ArgumentParser(prog="nodeledger", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = p.add_subparsers(dest="cmd", required=True)
    c = sp.add_parser("collect")
    c.add_argument("--days", type=int, default=30)
    c.add_argument("--end", help="UTC, e.g. 2026-12-12T19:00 (default: this hour)")
    c.add_argument("--workers", type=int, default=4)
    c.add_argument("--deadline", type=int, default=None, help="seconds after which no new chunk starts")
    c.set_defaults(f=cmd_collect)
    b = sp.add_parser("build")
    b.add_argument("--force", action="store_true")
    b.set_defaults(f=cmd_build)
    n = sp.add_parser("analyze")
    n.add_argument("--reps", type=int, default=1000)
    n.add_argument("--first-day", type=int, default=10)
    n.add_argument("--step-days", type=int, default=4)
    n.set_defaults(f=cmd_analyze)
    q = sp.add_parser("quote")
    q.add_argument("--market", required=True, help="slug, name or address")
    q.add_argument("--hours", type=float, default=1.0)
    q.add_argument("--budget", type=float, default=70.0)
    q.add_argument("--class", dest="job_class", default="non_fah", choices=["non_fah", "fah", "all"])
    q.add_argument("--min-jobs", type=int, default=30)
    q.add_argument("--json", action="store_true")
    q.add_argument("--short", action="store_true", help="shorten node addresses in the text output")
    q.set_defaults(f=cmd_quote)
    h = sp.add_parser("fah", help="optional Folding@home throughput-per-dollar table")
    h.add_argument("--per-node", type=int, default=3)
    h.add_argument("--limit", type=int, default=700)
    h.set_defaults(f=cmd_fah)
    s = sp.add_parser("stoprule", help="cost of repeat failures and a past-data-only stop rule")
    s.set_defaults(f=cmd_stoprule)
    r = sp.add_parser("report")
    r.set_defaults(f=cmd_report)
    a = p.parse_args(argv)
    a.f(a)


if __name__ == "__main__":
    sys.exit(main())
