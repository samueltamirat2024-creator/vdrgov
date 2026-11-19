"""E3 emergency path: guardian freeze to suspension on the live Indy pool, and lapse back.

Each repetition grants ENDORSER to a fresh DID through the DAO and waits for it on Indy, then the
guardian committee (3 of 5) freezes the DID for --freeze seconds. It measures

  t_guardian   propose + approvals + execute on Besu (four transactions)
  t_suspend    guardian execute -> the role is removed on Indy (agents, M signatures)
  t_restore    freeze expiry -> the role is back on Indy (agent reconciliation, every 60 s)

    ./testbed/up.sh 5
    python bench/e3_freeze.py --reps 5 --out bench/results/e3_freeze_5orgs.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

from eth_account import Account  # noqa: E402
from web3 import Web3  # noqa: E402

from vdrgov.chain import Chain  # noqa: E402
from vdrgov.dao import Dao  # noqa: E402
from vdrgov.keys import IndyKey  # noqa: E402
from vdrgov.ledger import IndyVdrLedger  # noqa: E402

ENDORSER = 3


def wait_for(led: IndyVdrLedger, did: str, pred, timeout: float, poll: float) -> dict | None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            n = led.get_nym_txn(did)
        except Exception as e:  # transient pool errors
            print(f"  read failed: {e}")
            n = None
        if n is not None and pred(n.get("role")):
            return n
        time.sleep(poll)
    return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--testbed", type=Path, default=ROOT / "testbed" / "local")
    ap.add_argument("--rpc", default="http://127.0.0.1:8545")
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--freeze", type=int, default=60, help="freeze duration in seconds")
    ap.add_argument("--timeout", type=float, default=240.0)
    ap.add_argument("--poll", type=float, default=0.5)
    ap.add_argument("--out", type=Path, default=ROOT / "bench" / "results" / "e3_freeze.csv")
    a = ap.parse_args()

    agents = json.loads((a.testbed / "agents.json").read_text())
    cfg = json.loads((a.testbed / "vdrgov.json").read_text())
    dep = json.loads((a.testbed / "deployment.json").read_text())
    m = int(cfg["indyThreshold"])
    k = int(cfg["guardian"]["threshold"])
    guardians = [Account.from_key(x) for x in cfg["guardianKeys"]][:k]
    chain = Chain.connect(a.rpc, dep)
    dao = Dao(chain, dev=False)
    led = IndyVdrLedger(str(a.testbed / "pool_transactions_genesis"))
    admins = [Account.from_key(x["adminKey"]) for x in agents]
    names = {x["indyDid"]: x["name"] for x in agents}
    voters = admins[: math.ceil(2 * len(admins) / 3)]
    print(f"{len(admins)} organizations, M = {m}, guardians {k} of {len(cfg['guardianKeys'])}, freeze {a.freeze}s")

    tag, rows, failures = int(time.time()), [], 0
    for rep in range(a.reps):
        key = IndyKey.deterministic(f"e3f-{tag}-{rep}")
        did = f"did:indy:vdrgov:{key.did}"
        desc = f"E3 freeze target {key.did} ({tag}/{rep})"
        print(f"[{rep}] grant ENDORSER to {key.did}")
        pid, targets, datas, _ = dao.propose(admins[0], [("MemberRegistry", "grantRole", [did, key.verkey, ENDORSER, 1])], desc)
        dao.vote(pid, voters, parallel=True)
        dao.finish_voting(pid)
        dao.queue_and_execute(admins[0], targets, datas, desc)
        if wait_for(led, key.did, lambda r: r == "101", a.timeout, a.poll) is None:
            print("  grant did not reach Indy; skipping")
            failures += 1
            continue

        now = chain.block_timestamp(chain.head())
        until = now + a.freeze
        t0 = time.time()
        r = dao.guardian_action(guardians, "MemberRegistry", "freezeDid", [Web3.keccak(text=did), until])
        t1 = time.time()
        n = wait_for(led, key.did, lambda r: r is None or r == "", a.timeout, a.poll)
        t2 = time.time()
        suspended = n is not None
        sig = sorted(names.get(s, s) for s in (n or {}).get("signers", []))
        print(f"  guardian {t1 - t0:.1f}s; suspended on Indy {'after %.1fs' % (t2 - t1) if suspended else 'NOT'}"
              f" ({len(sig)} signatures)")

        # until is a block timestamp; wait for a block past it, then for reconciliation
        while chain.block_timestamp(chain.head()) <= until:
            time.sleep(0.5)
        t3 = time.time()
        n2 = wait_for(led, key.did, lambda r: r == "101", a.timeout, a.poll)
        t4 = time.time()
        restored = n2 is not None
        print(f"  freeze expired; role restored {'after %.1fs' % (t4 - t3) if restored else 'NOT'}")
        failures += (not suspended) or (not restored) or len(sig) < m
        rows.append({
            "rep": rep, "did": key.did, "orgs": len(admins), "m": m, "guardian_k": k, "freeze_s": a.freeze,
            "t_guardian": round(t1 - t0, 3), "gas_guardian_execute": r["gasUsed"],
            "suspended": suspended, "t_suspend": round(t2 - t1, 3) if suspended else "",
            "t_freeze_total": round(t2 - t0, 3) if suspended else "",
            "n_signatures": len(sig), "signers": " ".join(sig),
            "restored": restored, "t_restore": round(t4 - t3, 3) if restored else "",
        })

    a.out.parent.mkdir(parents=True, exist_ok=True)
    with a.out.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    s = [r["t_suspend"] for r in rows if r["suspended"]]
    g = [r["t_guardian"] for r in rows]
    rs = [r["t_restore"] for r in rows if r["restored"]]
    if s:
        print(f"guardian median {statistics.median(g):.1f}s; suspension median {statistics.median(s):.1f}s "
              f"(max {max(s):.1f}); restore median {statistics.median(rs) if rs else float('nan'):.1f}s")
    print(f"wrote {a.out}; {'OK' if not failures else f'{failures} FAILED'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
