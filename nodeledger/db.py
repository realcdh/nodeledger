"""Build the SQLite ledger from slimmed raw pages."""
import glob
import gzip
import json
import os
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY, address TEXT, market TEXT, node TEXT, payer TEXT, project TEXT,
  type TEXT, state INTEGER, status TEXT, ts INTEGER, te INTEGER, listed INTEGER, timeout INTEGER,
  usd_h REAL, price INTEGER, image TEXT, n_ops INTEGER, private INTEGER, def_sha TEXT, def_len INTEGER,
  exit_code INTEGER, oom INTEGER, err0 TEXT, workload TEXT, fah INTEGER, ipfs_result TEXT
);
CREATE TABLE IF NOT EXISTS markets (
  address TEXT PRIMARY KEY, slug TEXT, name TEXT, type TEXT, usd_reward_per_hour REAL,
  network_fee_percentage REAL, vram TEXT, n_required_images INTEGER
);
CREATE INDEX IF NOT EXISTS jobs_ts ON jobs(ts);
CREATE INDEX IF NOT EXISTS jobs_node ON jobs(node);
"""

COLS = ["id", "address", "market", "node", "payer", "project", "type", "state", "status", "ts", "te",
        "listed", "timeout", "usd_h", "price", "image", "n_ops", "private", "def_sha", "def_len",
        "exit_code", "oom", "err0", "workload", "fah", "ipfs_result"]


def is_fah(image):
    return bool(image) and "foldingathome" in image.lower()


def job_row(j):
    jd = j.get("jobDefinition") or {}
    ops = jd.get("ops") or []
    images = [(o.get("args") or {}).get("image") for o in ops if isinstance(o, dict)]
    images = [i for i in images if isinstance(i, str)]
    image = images[0] if images else None
    private = int(bool(jd.get("logistics")) and not ops)
    jr = j.get("jobResult") or {}
    exit_code, oom, err0 = 0, 0, None
    for s in jr.get("opStates") or []:
        if s.get("exitCode") not in (None, 0) and exit_code == 0:
            exit_code = s.get("exitCode")
        if s.get("OOMKilled"):
            oom = 1
        if s.get("errors") and err0 is None:
            err0 = s["errors"][0]
    if err0 is None and jr.get("errors"):
        err0 = jr["errors"][0]
    project = j.get("project") or j.get("payer")
    workload = f"{project}|{image or ('private' if private else 'none')}"
    return {
        "id": j["id"], "address": j.get("address"), "market": j.get("market"), "node": j.get("node"),
        "payer": j.get("payer"), "project": project, "type": j.get("type"), "state": j.get("state"),
        "status": j.get("jobStatus"), "ts": j.get("timeStart"), "te": j.get("timeEnd"),
        "listed": j.get("listedAt"), "timeout": j.get("timeout"), "usd_h": j.get("usdRewardPerHour"),
        "price": j.get("price"), "image": image, "n_ops": len(ops), "private": private,
        "def_sha": j.get("def_sha256"), "def_len": j.get("def_len"), "exit_code": exit_code, "oom": oom,
        "err0": err0, "workload": workload, "fah": int(is_fah(image)), "ipfs_result": j.get("ipfsResult"),
    }


def iter_raw(raw_dir):
    for p in sorted(glob.glob(os.path.join(glob.escape(raw_dir), "chunk_*.jsonl.gz"))):
        with gzip.open(p, "rt") as f:
            for line in f:
                line = line.strip()
                if line:
                    yield json.loads(line)


def market_row(m):
    vram = next((x.get("value") for x in (m.get("metadata") or []) if x.get("key") == "vram"), None)
    return (m["address"], m.get("slug"), m.get("name"), m.get("type"), m.get("usd_reward_per_hour"),
            m.get("network_fee_percentage"), vram, len(m.get("required_images") or []))


def build(raw_dir, db_path, markets=None, force=False):
    """Write a fresh ledger. Refuses to replace a larger existing ledger unless force (never shrink data)."""
    rows = {}
    for j in iter_raw(raw_dir):
        r = job_row(j)
        rows[r["id"]] = r
    if markets is None:
        mfiles = sorted(glob.glob(os.path.join(glob.escape(raw_dir), "markets_*.json")))
        markets = []
        if mfiles:
            with open(mfiles[-1]) as f:
                markets = json.load(f)
    if os.path.exists(db_path) and not force:
        con0 = sqlite3.connect(db_path)
        try:
            old = con0.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        finally:
            con0.close()
        if old > len(rows):
            raise SystemExit(f"refusing to shrink ledger: existing {old} rows > new {len(rows)} (use --force)")
    tmp = db_path + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    con = sqlite3.connect(tmp)
    con.executescript(SCHEMA)
    con.executemany(f"INSERT INTO jobs VALUES ({','.join('?' * len(COLS))})",
                    [tuple(r[c] for c in COLS) for r in rows.values()])
    con.executemany("INSERT OR REPLACE INTO markets VALUES (?,?,?,?,?,?,?,?)", [market_row(m) for m in markets])
    con.commit()
    con.close()
    os.replace(tmp, db_path)
    return len(rows)


def load(db_path, statuses=("success", "failed")):
    """Return jobs with a decided outcome as a list of dicts sorted by start time, plus markets."""
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    q = f"SELECT * FROM jobs WHERE status IN ({','.join('?' * len(statuses))}) AND ts IS NOT NULL ORDER BY ts, id"
    jobs = [dict(r) for r in con.execute(q, statuses)]
    for j in jobs:
        j["y"] = int(j["status"] == "failed")
    markets = {r["address"]: dict(r) for r in con.execute("SELECT * FROM markets")}
    con.close()
    return jobs, markets
