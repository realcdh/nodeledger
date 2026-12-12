"""Folding@home throughput per dollar from public job result documents (optional table).

For successful Folding@home jobs (>= 25 min) the result document on Nosana's IPFS gateway holds the
container log. A work unit (WU) counts when its log has a GPU device line, a Project number and >= 4
"Completed N out of M steps" lines spanning >= 5 minutes. Only the parsed numbers are stored, never
the log text. Steps per second are compared only inside one F@h project (different projects are
different molecules), so the table is per (project, market).
"""
import collections
import json
import re
import statistics
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

GATEWAY = "https://nosana.mypinata.cloud/ipfs/"
RP = re.compile(r"(\d\d):(\d\d):(\d\d):I\d:(WU\d+):Project: (\d+)")
RD = re.compile(r"I\d:(WU\d+):\s+GPU info: Device: (.+)")
RS = re.compile(r"(\d\d):(\d\d):(\d\d):I\d:(WU\d+):Completed (\d+) out of (\d+) steps")


def parse_log(txt):
    proj = {m[3]: int(m[4]) for m in RP.findall(txt)}
    dev = {m[0]: m[1].strip() for m in RD.findall(txt)}
    st = collections.defaultdict(list)
    for h, mi, s, wu, n, tot in RS.findall(txt):
        st[wu].append((int(h) * 3600 + int(mi) * 60 + int(s), int(n)))
    wus = []
    for wu, v in st.items():
        if len(v) < 4 or wu not in dev or wu not in proj:
            continue
        dt = (v[-1][0] - v[0][0]) % 86400
        dn = v[-1][1] - v[0][1]
        if dt >= 300 and dn > 0:
            wus.append({"project": proj[wu], "device": dev[wu], "sps": dn / dt})
    return wus, len(st)


def sample(jobs, per_node=3, limit=700, min_dur=1500):
    pool = [j for j in jobs if j["fah"] and j["y"] == 0 and j.get("te") and j["te"] - j["ts"] >= min_dur]
    pool.sort(key=lambda j: j["id"] * 2654435761 % 2**32)  # deterministic shuffle
    seen = collections.Counter()
    out = []
    for j in pool:
        if seen[j["node"]] < per_node:
            seen[j["node"]] += 1
            out.append(j)
        if len(out) >= limit:
            break
    return out


def fetch(jobs_with_cid, workers=8, deadline_s=900):
    t0 = time.time()

    def one(j):
        if time.time() - t0 > deadline_s:
            return None
        try:
            req = urllib.request.Request(GATEWAY + j["ipfs_result"], headers={"User-Agent": "nodeledger-research/0.1"})
            with urllib.request.urlopen(req, timeout=30) as f:
                d = json.loads(f.read())
        except Exception as e:
            return {"id": j["id"], "err": type(e).__name__}
        txt = "".join((l.get("log") or "") for s in d.get("opStates") or [] for l in (s.get("logs") or []) if isinstance(l, dict))
        wus, n_wu = parse_log(txt)
        return {"id": j["id"], "node": j["node"], "market": j["market"], "n_wu": n_wu, "wus": wus}

    with ThreadPoolExecutor(min(8, workers)) as ex:
        return [r for r in ex.map(one, jobs_with_cid) if r]


def table(results, markets, listed, min_units=3, min_nodes=2):
    ok = [r for r in results if "err" not in r]
    single = [(r, r["wus"][0]) for r in ok if len(r["wus"]) == 1]
    g = collections.defaultdict(list)
    for r, w in single:
        g[(w["project"], r["market"])].append((w["sps"], r["node"]))
    rows = []
    for (p, m), v in g.items():
        nodes = {n for _, n in v}
        if len(v) < min_units or len(nodes) < min_nodes or m not in markets:
            continue
        sps = statistics.median([s for s, _ in v])
        usd = listed(markets[m])
        rows.append({"fah_project": p, "market": markets[m]["name"], "units": len(v), "nodes": len(nodes),
                     "steps_per_s": sps, "steps_per_s_range": [min(s for s, _ in v), max(s for s, _ in v)],
                     "usd_h": usd, "msteps_per_usd": sps * 3600 / usd / 1e6 if usd else None})
    rows.sort(key=lambda r: (r["fah_project"], -(r["msteps_per_usd"] or 0)))
    return {"requested": len(results), "fetched": len(ok), "errors": dict(collections.Counter(r["err"] for r in results if "err" in r)),
            "docs_without_step_lines": sum(1 for r in ok if r["n_wu"] == 0),
            "jobs_with_exactly_one_gpu_wu": len(single), "rows": rows,
            "method": "Median steps/s of single-GPU-work-unit Folding@home jobs per (F@h project, market), groups with "
                      f">= {min_units} work units on >= {min_nodes} nodes; price = market list price incl. network fee. "
                      "Different F@h projects are not comparable with each other."}
