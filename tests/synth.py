"""Deterministic synthetic ledgers for offline tests (no network, no real addresses)."""
import random

DAY = 86400


def raw_job(i, ts, node, market, status, image="docker.io/library/ubuntu:24.04", project="ProjA", long_cmd=False):
    cmd = "x" * 5000 if long_cmd else "echo hi"
    return {
        "id": i, "address": f"Job{i}", "ipfsJob": f"Qm{i}", "ipfsResult": f"Qr{i}", "market": market, "node": node,
        "payer": "PayerA", "price": 100, "project": project, "state": 2, "type": "cli",
        "jobDefinition": {"version": "0.1", "type": "container", "meta": {"trigger": "cli"},
                          "ops": [{"type": "container/run", "id": "main", "args": {"image": image, "cmd": cmd, "gpu": True}}]},
        "jobResult": {"status": status, "startTime": ts * 1000, "endTime": (ts + 600) * 1000, "errors": [],
                      "opStates": [{"operationId": "main", "status": status, "startTime": ts * 1000, "endTime": (ts + 600) * 1000,
                                    "exitCode": 0 if status == "success" else 1, "logs": [{"type": "stdout", "log": "secret-ish"}],
                                    "errors": [], "diagnostics": {"state": {"OOMKilled": False}}}]},
        "jobStatus": status, "timeStart": ts, "timeEnd": ts + 600, "timeout": 3600, "usdRewardPerHour": 0.4, "listedAt": ts,
    }


def ledger(n=6000, days=30, t0=1_700_000_000, bad=("NodeBad1", "NodeBad2"), seed=1, node_effect=True):
    """Loaded-form jobs: 40 nodes, 3 markets, 2 workloads with different base rates; `bad` nodes fail often."""
    rng = random.Random(seed)
    nodes = [f"Node{k:02d}" for k in range(38)] + list(bad)
    out = []
    for i in range(n):
        ts = t0 + int(days * DAY * i / n)
        node = rng.choice(nodes)
        fah = int(rng.random() < 0.7)
        market = rng.choice(["MktA", "MktB", "MktC"])
        p = 0.01 if fah else 0.10
        if node_effect and node in bad:
            p = 0.6
        y = int(rng.random() < p)
        out.append({"id": i, "ts": ts, "te": ts + 600, "node": node, "market": market, "y": y, "fah": fah,
                    "workload": ("P1|fah" if fah else "P2|app"), "project": "P1" if fah else "P2", "private": 0,
                    "status": "failed" if y else "success", "image": "fah" if fah else "app"})
    return out


MARKETS = {
    "MktA": {"address": "MktA", "slug": "mkt-a", "name": "Market A", "type": "PREMIUM", "usd_reward_per_hour": 0.40,
             "network_fee_percentage": 10, "vram": "24GB", "n_required_images": 1},
    "MktB": {"address": "MktB", "slug": "mkt-b", "name": "Market B", "type": "PREMIUM", "usd_reward_per_hour": 0.20,
             "network_fee_percentage": 10, "vram": "12GB", "n_required_images": 1},
    "MktC": {"address": "MktC", "slug": "mkt-c", "name": "Market C", "type": "COMMUNITY", "usd_reward_per_hour": 0.10,
             "network_fee_percentage": 0, "vram": "8GB", "n_required_images": 0},
}
