"""E4: overhead of VDRGov on ordinary Indy writes (DID and schema), on the live pool.

Run twice on the same pool: once before VDRGov takes it over (default trustee, no AUTH_RULE changes,
no agents) and once with VDRGov running (bootstrapped rules, all agents active):

    BEFORE_BOOTSTRAP="python bench/e4_overhead.py --mode baseline" ./testbed/up.sh 5
    python bench/e4_overhead.py --mode vdrgov

The writer is an ENDORSER: in baseline it is created by the default trustee, with VDRGov it is
granted through a DAO decision. Each run measures sequential latency (one write at a time) and
throughput (--concurrency writes in flight) for NYM (new DID, no role) and SCHEMA writes.
Appends summary rows to bench/results/e4_overhead.csv and raw latencies to e4_<mode>_raw.csv.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

from indy_vdr import ledger as vl  # noqa: E402

from vdrgov.keys import IndyKey  # noqa: E402
from vdrgov.ledger import IndyVdrLedger  # noqa: E402

DEFAULT_TRUSTEE_SEED = "000000000000000000000000Trustee1"


def signed(req, key: IndyKey):
    req.set_signature(key.sign(req.signature_input))
    return req


def endorser_baseline(led: IndyVdrLedger, tag: str) -> IndyKey:
    tr = IndyKey.from_seed(DEFAULT_TRUSTEE_SEED)
    e = IndyKey.deterministic(f"e4-endorser-{tag}")
    led._run(led._pool.submit_request(signed(vl.build_nym_request(tr.did, e.did, e.verkey, None, "ENDORSER"), tr)))
    return e


def endorser_vdrgov(led: IndyVdrLedger, testbed: Path, rpc: str, tag: str) -> IndyKey:
    from eth_account import Account

    from vdrgov.chain import Chain
    from vdrgov.dao import Dao

    agents = json.loads((testbed / "agents.json").read_text())
    dao = Dao(Chain.connect(rpc, json.loads((testbed / "deployment.json").read_text())), dev=False)
    admins = [Account.from_key(x["adminKey"]) for x in agents]
    e = IndyKey.deterministic(f"e4-endorser-{tag}")
    desc = f"E4 writer {e.did} ({tag})"
    pid, t, d, _ = dao.propose(admins[0], [("MemberRegistry", "grantRole", [f"did:indy:vdrgov:{e.did}", e.verkey, 3, 1])], desc)
    dao.vote(pid, admins[: math.ceil(2 * len(admins) / 3)], parallel=True)
    dao.finish_voting(pid)
    dao.queue_and_execute(admins[0], t, d, desc)
    end = time.time() + 240
    while time.time() < end:
        n = led.get_nym(e.did)
        if n and n.get("role") == "101":
            return e
        time.sleep(0.5)
    sys.exit("writer ENDORSER did not reach Indy")


def make(op: str, w: IndyKey, tag: str, i: int):
    if op == "nym":
        k = IndyKey.deterministic(f"e4-{tag}-{i}")
        return signed(vl.build_nym_request(w.did, k.did, k.verkey), w)
    name, ver = f"e4s{tag}", f"{i // 1000}.{i % 1000}"
    schema = {"ver": "1.0", "id": f"{w.did}:2:{name}:{ver}", "name": name, "version": ver,
              "attrNames": ["name", "degree", "year"]}
    return signed(vl.build_schema_request(w.did, schema), w)


async def burst(pool, reqs, concurrency: int):
    sem = asyncio.Semaphore(concurrency)

    async def one(r):
        async with sem:
            t = time.perf_counter()
            try:
                await pool.submit_request(r)
                return (time.perf_counter() - t) * 1000, None
            except Exception as e:  # noqa: BLE001
                return (time.perf_counter() - t) * 1000, str(e)[:120]

    t0 = time.perf_counter()
    res = await asyncio.gather(*(one(r) for r in reqs))
    return res, time.perf_counter() - t0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["baseline", "vdrgov"], required=True)
    ap.add_argument("--testbed", type=Path, default=ROOT / "testbed" / "local")
    ap.add_argument("--rpc", default="http://127.0.0.1:8545")
    ap.add_argument("--latency-n", type=int, default=100)
    ap.add_argument("--throughput-n", type=int, default=300)
    ap.add_argument("--concurrency", type=int, default=20)
    ap.add_argument("--phases", nargs="+", default=["latency", "throughput"], choices=["latency", "throughput"])
    ap.add_argument("--out", type=Path, default=ROOT / "bench" / "results" / "e4_overhead.csv")
    a = ap.parse_args()

    led = IndyVdrLedger(str(a.testbed / "pool_transactions_genesis"))
    n_nodes = sum(1 for line in (a.testbed / "pool_transactions_genesis").read_text().splitlines() if line.strip())
    tag = f"{a.mode[0]}{int(time.time())}"
    w = endorser_baseline(led, tag) if a.mode == "baseline" else endorser_vdrgov(led, a.testbed, a.rpc, tag)
    print(f"[{a.mode}] writer ENDORSER {w.did}; {n_nodes} Indy nodes")

    summary, raw, failures = [], [], 0
    i = 0
    for op in ("nym", "schema"):
        for phase, n, c in (("latency", a.latency_n, 1), ("throughput", a.throughput_n, a.concurrency)):
            if phase not in a.phases:
                continue
            reqs = [make(op, w, tag, i + j) for j in range(n)]
            i += n
            res, wall = asyncio.run_coroutine_threadsafe(burst(led._pool, reqs, c), led._loop).result(timeout=1800)
            ok = [ms for ms, err in res if err is None]
            errs = [err for _, err in res if err is not None]
            failures += len(errs)
            if errs:
                print(f"  {len(errs)} errors, first: {errs[0]}")
            raw += [{"mode": a.mode, "op": op, "phase": phase, "i": j, "latency_ms": round(ms, 2), "error": err or ""}
                    for j, (ms, err) in enumerate(res)]
            q = statistics.quantiles(ok, n=20) if len(ok) >= 20 else [float("nan")] * 19
            row = {"mode": a.mode, "indy_nodes": n_nodes, "op": op, "phase": phase, "n": n, "concurrency": c,
                   "ok": len(ok), "errors": len(errs), "median_ms": round(statistics.median(ok), 1),
                   "mean_ms": round(statistics.mean(ok), 1), "p95_ms": round(q[18], 1),
                   "wall_s": round(wall, 2), "tx_per_s": round(len(ok) / wall, 2)}
            summary.append(row)
            print(f"  {op:6s} {phase:10s} n={n:3d} c={c:2d}: median {row['median_ms']} ms, "
                  f"p95 {row['p95_ms']} ms, {row['tx_per_s']} tx/s")

    a.out.parent.mkdir(parents=True, exist_ok=True)
    new = not a.out.exists()
    with a.out.open("a", newline="") as f:
        cw = csv.DictWriter(f, fieldnames=list(summary[0]))
        if new:
            cw.writeheader()
        cw.writerows(summary)
    rawp = a.out.parent / f"e4_{a.mode}_c{a.concurrency}_raw.csv"
    with rawp.open("w", newline="") as f:
        cw = csv.DictWriter(f, fieldnames=list(raw[0]))
        cw.writeheader()
        cw.writerows(raw)
    print(f"wrote {a.out} and {rawp}; {'OK' if not failures else f'{failures} errors'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
