"""Collect completed Nosana jobs and markets from the public dashboard API (no login).

Paging: the API sorts COMPLETED jobs by (timeStart desc, id desc) and returns
`nextCursor` = base64url("<timeStart>:<id>") without padding. `offset` is capped at
10,000, so the window is cut into day-long chunks; each chunk starts from a
synthesised cursor "<chunk_end>:<large id>" and walks `nextCursor` until timeStart
drops below the chunk start. Chunks run in parallel (default 4 workers, max 8).

Raw pages are slimmed before they touch disk: long strings inside the job
definition (commands that can be ~1 MB) are replaced by their sha256 and length,
and container logs are never stored (only their line counts).
"""
import base64
import gzip
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

API = "https://dashboard.k8s.prd.nos.ci/api"
UA = "nodeledger-research/0.1"
PAGE_LIMIT = 50          # API maximum
MAX_WORKERS = 8
LONG_STR = 256           # strings longer than this inside jobDefinition become {sha256,len}


def make_cursor(ts, job_id=2**31 - 1):
    raw = f"{int(ts)}:{int(job_id)}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def parse_cursor(cur):
    pad = "=" * (-len(cur) % 4)
    ts, jid = base64.urlsafe_b64decode(cur + pad).decode().split(":")
    return int(ts), int(jid)


def _digest(s):
    b = s.encode("utf-8", "replace")
    return {"sha256": hashlib.sha256(b).hexdigest(), "len": len(b)}


def _shrink(x):
    """Replace long strings anywhere in a JSON value by their digest."""
    if isinstance(x, str):
        return _digest(x) if len(x) > LONG_STR else x
    if isinstance(x, list):
        return [_shrink(v) for v in x]
    if isinstance(x, dict):
        return {k: _shrink(v) for k, v in x.items()}
    return x


def _short(e, n=160):
    s = e if isinstance(e, str) else json.dumps(e, sort_keys=True)
    return s[:n]


def slim_job(j):
    """Keep every ledger field; hash big definition strings; drop logs."""
    jd = j.get("jobDefinition")
    jr = j.get("jobResult") or {}
    out = {k: v for k, v in j.items() if k not in ("jobDefinition", "jobResult")}
    if jd is not None:
        full = json.dumps(jd, sort_keys=True, separators=(",", ":"))
        out["jobDefinition"] = _shrink(jd)
        out["def_sha256"] = hashlib.sha256(full.encode()).hexdigest()
        out["def_len"] = len(full)
    states = []
    for s in jr.get("opStates") or []:
        d = s.get("diagnostics") or {}
        ds = d.get("state") or {}
        states.append({
            "operationId": s.get("operationId"), "status": s.get("status"),
            "startTime": s.get("startTime"), "endTime": s.get("endTime"),
            "exitCode": s.get("exitCode"), "n_logs": len(s.get("logs") or []),
            "errors": [_short(e) for e in (s.get("errors") or [])[:3]],
            "reason": d.get("reason"), "OOMKilled": ds.get("OOMKilled"),
            "StartedAt": ds.get("StartedAt"), "FinishedAt": ds.get("FinishedAt"),
        })
    out["jobResult"] = {
        "status": jr.get("status"), "startTime": jr.get("startTime"), "endTime": jr.get("endTime"),
        "errors": [_short(e) for e in (jr.get("errors") or [])[:3]], "opStates": states,
    }
    return out


class Client:
    def __init__(self, base=API, timeout=180, tries=5, pause=0.5):
        self.base, self.timeout, self.tries, self.pause = base, timeout, tries, pause
        self.n_requests = 0
        self.n_retries = 0
        self.lock = threading.Lock()

    def get(self, path):
        url = self.base + path
        err = None
        for a in range(self.tries):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    data = json.load(r)
                with self.lock:
                    self.n_requests += 1
                time.sleep(self.pause)
                return data
            except urllib.error.HTTPError as e:
                err = e
                if e.code in (400, 401, 403, 404, 422):
                    raise
            except Exception as e:  # timeouts, truncated bodies
                err = e
            with self.lock:
                self.n_retries += 1
            time.sleep(min(60, 2 * 2 ** a))
        raise err


def chunk_bounds(end_ts, days, chunk_s=86400):
    return [(end_ts - (i + 1) * chunk_s, end_ts - i * chunk_s) for i in range(int(days * 86400 // chunk_s))]


def walk_chunk(client, start, end, raw_dir, log=print):
    """Walk one [start, end) chunk; resumable through a small state file."""
    tag = time.strftime("%Y%m%dT%H%M", time.gmtime(start))
    state_p = os.path.join(raw_dir, f"chunk_{tag}.state.json")
    data_p = os.path.join(raw_dir, f"chunk_{tag}.jsonl.gz")
    st = {"start": start, "end": end, "cursor": make_cursor(end), "pages": 0, "jobs": 0, "done": False, "urls": []}
    if os.path.exists(state_p):
        with open(state_p) as f:
            st = json.load(f)
        if st.get("done"):
            return st
    while True:
        path = f"/jobs?limit={PAGE_LIMIT}&state=COMPLETED&cursor={st['cursor']}"
        d = client.get(path)
        jobs = d.get("jobs") or []
        keep = [slim_job(j) for j in jobs if start <= (j.get("timeStart") or 0) < end]
        with gzip.open(data_p, "at") as f:
            for j in keep:
                f.write(json.dumps(j, separators=(",", ":")) + "\n")
        st["pages"] += 1
        st["jobs"] += len(keep)
        if len(st["urls"]) < 3:
            st["urls"].append(API + path)
        last_ts = min((j.get("timeStart") or 0) for j in jobs) if jobs else 0
        nxt = d.get("nextCursor")
        if not jobs or not nxt or last_ts < start:
            st["done"] = True
        else:
            st["cursor"] = nxt
        st["totalJobs"] = d.get("totalJobs")
        with open(state_p + ".tmp", "w") as f:
            json.dump(st, f)
        os.replace(state_p + ".tmp", state_p)
        if st["done"]:
            log(f"chunk {tag} done: {st['pages']} pages, {st['jobs']} jobs")
            return st


def collect(raw_dir, end_ts, days, workers=4, deadline_s=None, log=print):
    workers = max(1, min(MAX_WORKERS, workers))
    os.makedirs(raw_dir, exist_ok=True)
    client = Client()
    t0 = time.time()
    markets = client.get("/markets")
    mp = os.path.join(raw_dir, time.strftime("markets_%Y%m%dT%H%M.json", time.gmtime()))
    with open(mp, "w") as f:
        json.dump(markets, f)
    chunks = chunk_bounds(end_ts, days)
    results = {}

    def run(c):
        if deadline_s and time.time() - t0 > deadline_s:
            return c, None
        try:
            return c, walk_chunk(client, c[0], c[1], raw_dir, log)
        except Exception as e:
            log(f"chunk {c} failed: {e!r}")
            return c, None

    with ThreadPoolExecutor(workers) as ex:
        for c, st in ex.map(run, chunks):
            results[c] = st
    return {
        "markets_file": os.path.basename(mp), "n_markets": len(markets),
        "chunks": [{"start": c[0], "end": c[1], **({k: v for k, v in (st or {}).items() if k != "cursor"} if st else {"done": False})}
                   for c, st in sorted(results.items())],
        "requests": client.n_requests, "retries": client.n_retries, "seconds": round(time.time() - t0, 1),
    }
