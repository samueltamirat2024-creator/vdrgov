"""E3: end-to-end latency of a DAO decision on the live testbed (Besu QBFT + Indy pool + agents).

Each repetition passes one ROLES proposal (grant ENDORSER to a fresh DID) through the full lifecycle
on Besu, then waits until the Governance Agents have written the NYM to the real Indy pool, and
reads the transaction back to record which agent DIDs signed it.

    ./testbed/up.sh 5                                  # testbed running
    python bench/e3_live.py --reps 5 --out bench/results/e3_live_5orgs.csv

Failure experiment (fewer than M agents must not change the ledger; M = 4 with 5 organizations):

    (cd testbed/docker && docker compose stop agent-org4 agent-org5)
    python bench/e3_live.py --reps 1 --expect-unapplied --timeout 120 --recover org4,org5 \
        --out bench/results/e3_minority.csv

With --recover the script itself restarts the stopped agents after the timeout and records how long
the stalled change takes to land once quorum is back (t_recover, from `docker compose start`).

Run from the repository root on the Docker host (the pool genesis lists the nodes' bridge IPs).
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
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


COMPOSE_DIR = ROOT / "testbed" / "docker"  # its .env lists the compose files (base + generated agents)


def compose(*args: str) -> None:
    subprocess.run(["docker", "compose", *args], cwd=COMPOSE_DIR, check=True)


def fetch_genesis(path: Path) -> None:
    compose("cp", "indy1:/shared/pool_transactions_genesis", str(path))


def start_agents(orgs: list[str]) -> None:
    compose("start", *[f"agent-{o}" for o in orgs])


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
    ap.add_argument("--recover", default="",
                    help="with --expect-unapplied: comma-separated orgs (e.g. org4,org5) to restart after the "
                         "timeout; the run then also requires the change to land within --timeout")
    ap.add_argument("--parallel-votes", action="store_true",
                    help="submit all votes before waiting (needed when voters > votingPeriod blocks)")
    ap.add_argument("--out", type=Path, default=ROOT / "bench" / "results" / "e3_live.csv")
    a = ap.parse_args()
    recover = [o for o in a.recover.split(",") if o]
    if recover and (not a.expect_unapplied or a.reps != 1):
        ap.error("--recover needs --expect-unapplied and --reps 1")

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
        pid, targets, datas, rprop = dao.propose(admins[0], actions, desc)
        t1 = time.time()
        rvotes = dao.vote(pid, voters, parallel=a.parallel_votes)
        t2 = time.time()
        dao.finish_voting(pid)
        t3 = time.time()
        rqueue, rexec = dao.queue_and_execute(admins[0], targets, datas, desc)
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
            "signers": " ".join(signers), "m": m, "orgs": n_orgs, "voters": len(voters),
            "gas_propose": rprop["gasUsed"], "gas_vote": sum(r["gasUsed"] for r in rvotes),
            "gas_queue": rqueue["gasUsed"], "gas_execute": rexec["gasUsed"],
        }
        if a.expect_unapplied:
            row.update({"recovered": "", "t_recover": "", "recover_seqno": "", "recover_signers": ""})
        rows.append(row)
        if applied:
            ok = len(signers) >= m
            print(f"  on Indy after {t5 - t4:.1f}s (seqNo {row['indy_seqno']}, {len(signers)} signatures: "
                  f"{row['signers']}){'' if ok else '  << FEWER THAN M SIGNATURES'}")
            failures += (not ok) or a.expect_unapplied
        else:
            print(f"  not on Indy after {a.timeout:.0f}s")
            failures += not a.expect_unapplied
            if recover:
                print(f"  restarting {', '.join(recover)}")
                start_agents(recover)
                t6 = time.time()
                n = wait_for_role(led, key.did, "101", a.timeout, a.poll)
                t7 = time.time()
                rs = sorted(agent_dids.get(s, s) for s in (n or {}).get("signers", []))
                row.update({"recovered": n is not None, "t_recover": round(t7 - t6, 3) if n else "",
                            "recover_seqno": (n or {}).get("seqNo", ""), "recover_signers": " ".join(rs)})
                if n is None:
                    print(f"  still not on Indy {a.timeout:.0f}s after the restart")
                    failures += 1
                else:
                    print(f"  on Indy {t7 - t6:.1f}s after the restart (seqNo {row['recover_seqno']}, "
                          f"{len(rs)} signatures: {row['recover_signers']})")
                    failures += len(rs) < m

    a.out.parent.mkdir(parents=True, exist_ok=True)
    with a.out.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    done = [r for r in rows if r["applied"]]
    if done:
        enf = [r["t_enforce"] for r in done]
        tot = [r["t_total"] for r in done]
        print(f"enforcement latency: median {statistics.median(enf):.1f}s, max {max(enf):.1f}s; "
              f"end-to-end: median {statistics.median(tot):.1f}s, max {max(tot):.1f}s")
    print(f"wrote {len(rows)} rows to {a.out}; {'OK' if not failures else f'{failures} FAILED'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
