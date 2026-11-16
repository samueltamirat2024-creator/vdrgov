"""E3: end-to-end latency of a DAO decision on the live testbed (Besu QBFT + Indy pool + agents).

Each repetition passes one ROLES proposal (grant ENDORSER to a fresh DID) through the full lifecycle
on Besu, then waits until the Governance Agents have written the NYM to the real Indy pool, and
reads the transaction back to record which agent DIDs signed it.

    ./testbed/up.sh 5                                  # testbed running
    python bench/e3_live.py --reps 5 --out bench/results/e3_live_5orgs.csv

Failure experiment (fewer than M agents must not change the ledger; M = 4 with 5 organizations):

    (cd testbed/docker && docker compose stop agent-org4 agent-org5)
    python bench/e3_live.py --reps 1 --expect-unapplied --timeout 120 --out bench/results/e3_minority.csv
    (cd testbed/docker && docker compose start agent-org4 agent-org5)   # the change then lands

Run from the repository root on the Docker host (the pool genesis lists the nodes' bridge IPs).
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

from eth_account import Account  # noqa: E402

from vdrgov.chain import Chain  # noqa: E402
from vdrgov.dao import Dao  # noqa: E402
from vdrgov.keys import IndyKey  # noqa: E402
from vdrgov.ledger import IndyVdrLedger  # noqa: E402

ENDORSER = 3  # MemberRegistry role code -> Indy "101"


def fetch_genesis(path: Path) -> None:
    compose = ROOT / "testbed" / "docker" / "docker-compose.yml"
    subprocess.run(["docker", "compose", "-f", str(compose), "cp",
                    "indy1:/shared/pool_transactions_genesis", str(path)], check=True)


def wait_for_role(led: IndyVdrLedger, did: str, role: str, timeout: float, poll: float) -> dict | None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            n = led.get_nym_txn(did)
        except Exception as e:  # transient pool errors: keep polling
            print(f"  read failed: {e}")
            n = None
        if n and n.get("role") == role:
            return n
        time.sleep(poll)
    return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--testbed", type=Path, default=ROOT / "testbed" / "local")
    ap.add_argument("--rpc", default="http://127.0.0.1:8545")
    ap.add_argument("--genesis", type=Path, help="pool genesis (default: copied from indy1)")
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--timeout", type=float, default=180.0, help="seconds to wait for the Indy write")
    ap.add_argument("--poll", type=float, default=0.5)
    ap.add_argument("--expect-unapplied", action="store_true",
                    help="failure run: succeed only if the change does NOT reach Indy within --timeout")
    ap.add_argument("--out", type=Path, default=ROOT / "bench" / "results" / "e3_live.csv")
    a = ap.parse_args()

    agents = json.loads((a.testbed / "agents.json").read_text())
    dep = json.loads((a.testbed / "deployment.json").read_text())
    m = int(json.loads((a.testbed / "vdrgov.json").read_text())["indyThreshold"])
    genesis = a.genesis or a.testbed / "pool_transactions_genesis"
    if not genesis.exists():
        fetch_genesis(genesis)

    chain = Chain.connect(a.rpc, dep)
    dao = Dao(chain, dev=False)  # Besu: wait for real blocks and real time
    led = IndyVdrLedger(str(genesis))
    admins = [Account.from_key(x["adminKey"]) for x in agents]
    agent_dids = {x["indyDid"]: x["name"] for x in agents}
    n_orgs = chain["MemberRegistry"].functions.activeOrganizationCount().call()
    voters = admins[: math.ceil(2 * n_orgs / 3)]
    print(f"chain {chain.chain_id} head {chain.head()}; {n_orgs} organizations, {len(voters)} voters, M = {m}")

    tag = int(time.time())
    rows, failures = [], 0
    for rep in range(a.reps):
        key = IndyKey.deterministic(f"e3-{tag}-{rep}")
        did = f"did:indy:vdrgov:{key.did}"
        desc = f"E3 grant endorser {key.did} ({tag}/{rep})"
        print(f"[{rep}] {desc}")
        actions = [("MemberRegistry", "grantRole", [did, key.verkey, ENDORSER, 1])]

        t0 = time.time()
        pid, targets, datas, _ = dao.propose(admins[0], actions, desc)
        t1 = time.time()
        dao.vote(pid, voters)
        t2 = time.time()
        dao.finish_voting(pid)
        t3 = time.time()
        _, rexec = dao.queue_and_execute(admins[0], targets, datas, desc)
        t4 = time.time()
        print(f"  executed in block {rexec['blockNumber']} after {t4 - t0:.1f}s; waiting for Indy")

        n = wait_for_role(led, key.did, "101", a.timeout, a.poll)
        t5 = time.time()
        applied = n is not None
        signers = sorted(agent_dids.get(s, s) for s in (n or {}).get("signers", []))
        row = {
            "rep": rep, "did": key.did, "exec_block": rexec["blockNumber"],
            "t_propose": round(t1 - t0, 3), "t_vote": round(t2 - t1, 3), "t_voting_period": round(t3 - t2, 3),
            "t_queue_execute": round(t4 - t3, 3), "t_governance": round(t4 - t0, 3),
            "t_enforce": round(t5 - t4, 3) if applied else "", "t_total": round(t5 - t0, 3) if applied else "",
            "applied": applied, "indy_seqno": (n or {}).get("seqNo", ""), "n_signatures": len(signers),
            "signers": " ".join(signers), "m": m,
        }
        rows.append(row)
        if applied:
            ok = len(signers) >= m
            print(f"  on Indy after {t5 - t4:.1f}s (seqNo {row['indy_seqno']}, {len(signers)} signatures: "
                  f"{row['signers']}){'' if ok else '  << FEWER THAN M SIGNATURES'}")
            failures += (not ok) or a.expect_unapplied
        else:
            print(f"  not on Indy after {a.timeout:.0f}s")
            failures += not a.expect_unapplied

    a.out.parent.mkdir(parents=True, exist_ok=True)
    with a.out.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    done = [r for r in rows if r["applied"]]
    if done:
        enf = sorted(r["t_enforce"] for r in done)
        tot = sorted(r["t_total"] for r in done)
        print(f"enforcement latency: median {enf[len(enf) // 2]:.1f}s, max {enf[-1]:.1f}s; "
              f"end-to-end: median {tot[len(tot) // 2]:.1f}s, max {tot[-1]:.1f}s")
    print(f"wrote {len(rows)} rows to {a.out}; {'OK' if not failures else f'{failures} FAILED'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
