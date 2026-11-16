"""Experiments that can be measured without the Besu and Indy Docker testbed.

    python bench/run_all.py --out bench/results

  E1   deployment gas and transactions vs number of genesis organizations
  E2   gas per lifecycle stage for each operation class (N = 5)
  E2s  gas per stage vs number of organizations (ROLES class)
  E5   verifier latency and RPC calls, cached and uncached, on a 30k-block chain
  AG   Governance Agent processing per decision vs N (local, simulated Indy ledger)
  E8   fault injection outcomes (simulated Indy ledger)

Gas is deterministic and equals Besu figures for the same bytecode. Timings are measured on a
local anvil node (no network round trips, no consensus) and are therefore lower bounds; the
Besu QBFT and Indy pool latency (E3, E4) must come from the Docker testbed.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
import statistics
import time
from pathlib import Path

from harness import Anvil, RpcCounter, deploy_gas, make_bed
from web3 import Web3

from vdrgov.keys import IndyKey
from vdrgov.store import Store
from vdrgov.testbed import accounts_needed
from vdrgov.verifier import GovernanceVerifier

CONTRACTS = Path(__file__).resolve().parents[1] / "contracts"


def write_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    keys: list[str] = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)
    print(f"  -> {path} ({len(rows)} rows)")


def pct(xs, p):
    xs = sorted(xs)
    k = (len(xs) - 1) * p / 100
    lo, hi = math.floor(k), math.ceil(k)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


# ----------------------------------------------------------------------------- E1 + E2s


def e1_e2s(sizes: list[int]) -> tuple[list[dict], list[dict]]:
    e1, e2s = [], []
    for n in sizes:
        print(f"E1/E2s N={n}")
        anvil = Anvil(accounts_needed(n))
        try:
            bed = make_bed(n, with_agents=False, anvil=anvil)
            txs, gas = deploy_gas(CONTRACTS)
            e1.append({"orgs": n, "transactions": txs, "gas_total": gas})
            e = IndyKey.deterministic(f"scale-endorser-{n}")
            voters = bed.voters()
            _pid, t = bed.dao.pass_proposal(
                bed.admins[0], voters, [("MemberRegistry", "grantRole", [f"did:indy:s:{e.did}", e.verkey, 3, 1])],
                f"scale grant {n}")
            e2s.append({"orgs": n, "voters": len(voters), "gas_propose": t.gas["propose"],
                        "gas_vote_total": t.gas["vote"], "gas_per_vote": round(t.gas["vote"] / len(voters)),
                        "gas_queue": t.gas["queue"], "gas_execute": t.gas["execute"],
                        "gas_lifecycle": sum(t.gas.values())})
        finally:
            anvil.close()
    return e1, e2s


# ----------------------------------------------------------------------------- E2


def e2_cases(i: int):
    from eth_account import Account

    e = IndyKey.deterministic(f"bench-endorser-{i}")
    node = IndyKey.deterministic(f"bench-node-{i}")
    acct = Account.create()
    h = Web3.keccak(text=f"did:indy:bench:{e.did}")
    return [
        ("MEMBERSHIP", "admitOrganization", [("MemberRegistry", "admitOrganization",
                                              [f"did:indy:bench:org{i}", acct.address, acct.address, f"Agent{i}", "Vk"])]),
        ("VALIDATOR", "addNode", [("MemberRegistry", "addNode",
                                   [1, (f"Node{i}", node.verkey, "10.0.0.9", 9701, "10.0.0.9", 9702, "bls", "pop")])]),
        ("ROLES", "grantRole", [("MemberRegistry", "grantRole", [f"did:indy:bench:{e.did}", e.verkey, 3, 1])]),
        ("ROLES", "confirmDidSuspension", [("MemberRegistry", "confirmDidSuspension", [h])]),
        ("AUTH_RULES", "setRule", [("AuthRuleRegistry", "setRule", ["101", "ADD", "*", "", "*", 3, 1, False])]),
        ("TRUST", "accreditIssuer", [("TrustRegistry", "accreditIssuer", [f"did:indy:bench:Issuer{i}", 1, []])]),
        ("TRUST", "approveSchema", [("TrustRegistry", "approveSchema", [f"S{i}:2:degree:1.0"])]),
        ("LEDGER", "setIndyThreshold", [("LedgerConfigRegistry", "setIndyThreshold", [4])]),
        ("LEDGER", "setPoolConfig", [("LedgerConfigRegistry", "setPoolConfig", [True, False])]),
    ]


def e2(reps: int = 2) -> list[dict]:
    print("E2 N=5")
    anvil = Anvil(accounts_needed(5))
    rows = []
    try:
        bed = make_bed(5, with_agents=False, anvil=anvil)
        for rep in range(reps):
            for cls, fn, actions in e2_cases(rep):
                voters = bed.voters()
                _pid, t = bed.dao.pass_proposal(bed.admins[0], voters, actions, f"{fn} rep {rep}")
                rows.append({"class": cls, "operation": fn, "rep": rep, "voters": len(voters),
                             "gas_propose": t.gas["propose"], "gas_per_vote": round(t.gas["vote"] / len(voters)),
                             "gas_queue": t.gas["queue"], "gas_execute": t.gas["execute"],
                             "gas_lifecycle": sum(t.gas.values())})
        # emergency path, guardian 3-of-5
        e = IndyKey.deterministic("bench-endorser-0")
        h = Web3.keccak(text=f"did:indy:bench:{e.did}")
        bed.dao.pass_proposal(bed.admins[0], bed.voters(),
                              [("MemberRegistry", "liftDidSuspension", [h])], "lift")
        g = bed.chain["GuardianModule"]
        target, data = bed.dao.encode("MemberRegistry", "freezeDid",
                                      [h, bed.chain.block_timestamp(bed.chain.head()) + 3600])
        r1 = bed.dao.send(bed.guardians[0], g.functions.propose(target, data))
        aid = g.events.ActionProposed().process_receipt(r1)[0]["args"]["actionId"]
        r2 = bed.dao.send(bed.guardians[1], g.functions.approve(aid))
        r3 = bed.dao.send(bed.guardians[2], g.functions.approve(aid))
        r4 = bed.dao.send(bed.guardians[0], g.functions.execute(aid))
        rows.append({"class": "EMERGENCY", "operation": "freezeDid (guardian 3-of-5)", "rep": 0, "voters": 3,
                     "gas_propose": r1["gasUsed"], "gas_per_vote": round((r2["gasUsed"] + r3["gasUsed"]) / 2),
                     "gas_queue": 0, "gas_execute": r4["gasUsed"],
                     "gas_lifecycle": r1["gasUsed"] + r2["gasUsed"] + r3["gasUsed"] + r4["gasUsed"]})
    finally:
        anvil.close()
    return rows


# ----------------------------------------------------------------------------- E5


def e5(n_blocks: int = 30_000, samples: int = 200) -> list[dict]:
    print(f"E5 verifier, {n_blocks} blocks")
    anvil = Anvil(accounts_needed(5))
    rows = []
    try:
        bed = make_bed(5, with_agents=False, anvil=anvil)
        issuer, schema = "did:indy:vdrgov:IssuerE5", "IssuerE5:2:degree:1.0"
        bed.dao.pass_proposal(bed.admins[0], bed.voters(), [
            ("TrustRegistry", "approveSchema", [schema]), ("TrustRegistry", "accreditIssuer", [issuer, 1, []])],
            "accredit e5")
        t_start = bed.chain.block_timestamp(bed.chain.head())
        miner = Web3(Web3.HTTPProvider(bed.anvil.rpc, request_kwargs={"timeout": 300}))
        for _ in range(n_blocks // 1000):  # 2 s blocks, like QBFT; chunked to stay under the RPC timeout
            miner.provider.make_request("anvil_mine", [hex(1000), hex(2)])
        t_end = bed.chain.block_timestamp(bed.chain.head())
        counter = RpcCounter(bed.chain.w3)
        rnd = random.Random(7)
        ts = [rnd.randint(t_start + 10, t_end - 10) for _ in range(samples)]
        for mode in ("uncached", "cached"):
            v = GovernanceVerifier(bed.chain)
            if mode == "cached":
                for t in ts:
                    v.check(issuer, schema, t)
            for t in ts:
                c0 = counter.n
                t0 = time.perf_counter()
                r = v.check(issuer, schema, t) if mode == "cached" else GovernanceVerifier(bed.chain).check(
                    issuer, schema, t)
                dt = (time.perf_counter() - t0) * 1000
                assert r.valid_at_issuance
                rows.append({"mode": mode, "blocks": bed.chain.head(), "latency_ms": round(dt, 3),
                             "rpc_calls": counter.n - c0})
    finally:
        anvil.close()
    return rows


# ----------------------------------------------------------------------------- agent processing vs N


def agent_scale(sizes: list[int]) -> list[dict]:
    rows = []
    for n in sizes:
        print(f"AG N={n}")
        anvil = Anvil(accounts_needed(n))
        try:
            bed = make_bed(n, with_agents=True, anvil=anvil)
            counter = RpcCounter(bed.chain.w3)
            e = IndyKey.deterministic(f"ag-endorser-{n}")
            bed.dao.pass_proposal(bed.admins[0], bed.voters(),
                                  [("MemberRegistry", "grantRole", [f"did:indy:a:{e.did}", e.verkey, 3, 1])], "ag")
            sign_ms, sign_rpc = [], []
            submit_ms = submit_rpc = applied_by = applied_at = None
            for k, a in enumerate(bed.agents):  # one round: authorize, map, sign; the M-th signer also submits
                c0, t0 = counter.n, time.perf_counter()
                a.step()
                dt, drpc = (time.perf_counter() - t0) * 1000, counter.n - c0
                if applied_by is None and bed.ledger.role_of(e.did) == "101":
                    submit_ms, submit_rpc, applied_by, applied_at = dt, drpc, a.name, k + 1
                else:
                    sign_ms.append(dt)
                    sign_rpc.append(drpc)
            assert bed.ledger.role_of(e.did) == "101"
            txn = [t for t in bed.ledger.txns if t["operation"].get("dest") == e.did][0]
            rows.append({"orgs": n, "M": bed.cfg["indyThreshold"], "signatures_on_txn": len(txn["signers"]),
                         "sign_step_ms_median": round(statistics.median(sign_ms), 1),
                         "sign_step_ms_p95": round(pct(sign_ms, 95), 1),
                         "sign_step_rpc_median": int(statistics.median(sign_rpc)),
                         "submit_step_ms": round(submit_ms, 1), "submit_step_rpc": submit_rpc,
                         "applied_by": applied_by, "applied_after_agents": applied_at})
        finally:
            anvil.close()
    return rows


# ----------------------------------------------------------------------------- E8


def e8() -> list[dict]:
    print("E8 fault injection")
    rows = []

    def grant(bed, label):
        e = IndyKey.deterministic(label)
        bed.dao.pass_proposal(bed.admins[0], bed.voters(),
                              [("MemberRegistry", "grantRole", [f"did:indy:f:{e.did}", e.verkey, 3, 1])], label)
        return e

    def rounds_until(bed, did, which=None, max_rounds=10):
        for r in range(1, max_rounds + 1):
            bed.run(which=which, rounds=1)
            if bed.ledger.role_of(did) == "101":
                return r
        return None

    def writes(bed, did):
        return sum(1 for t in bed.ledger.txns if t["operation"].get("dest") == did)

    def scenario(name, fn):
        anvil = Anvil(accounts_needed(5))
        try:
            bed = make_bed(5, anvil=anvil)
            row = {"scenario": name, **fn(bed)}
            rows.append(row)
            print("  ", row)
        finally:
            anvil.close()

    def baseline(bed):
        e = grant(bed, "f-base")
        r = rounds_until(bed, e.did)
        return {"applied": r is not None, "rounds": r, "ledger_writes": writes(bed, e.did), "rejected_txns": 0}

    def crash(bed):
        db = str(bed.dir / "a0.sqlite")
        bed.agents[0] = bed.make_agent(0, Store(db))
        e = grant(bed, "f-crash")
        bed.agents[0].step()
        bed.agents[0] = bed.make_agent(0, Store(db))  # crash + restart from disk
        r = rounds_until(bed, e.did)
        return {"applied": r is not None, "rounds": r, "ledger_writes": writes(bed, e.did), "rejected_txns": 0}

    def dropped(bed):
        e1 = grant(bed, "f-drop-1")
        b = bed.chain.head()
        e2 = grant(bed, "f-drop-2")
        for a in bed.agents:
            a.store.put("scanned_block", b)  # every agent misses the first decision's logs
        r = rounds_until(bed, e1.did)
        return {"applied": r is not None and bed.ledger.role_of(e2.did) == "101", "rounds": r,
                "ledger_writes": writes(bed, e1.did), "rejected_txns": 0}

    def malicious_forge(bed):
        import base58

        from vdrgov.mapping import build_request, nym
        k = IndyKey.from_seed(bytes.fromhex(bed.agents_cfg[0]["seed"]))
        target = IndyKey.deterministic("f-evil")
        req = build_request(nym(target.did, "0", target.verkey), k.did, 4242)
        body = json.loads(req.body)
        body["signatures"] = {k.did: base58.b58encode(k.sign(req.signature_input)).decode()}
        res = bed.ledger.submit(body)
        # honest agents are asked to co-sign the same bytes through the relay: they never sign
        bed.relay.post("forged", k.did, body["signatures"][k.did])
        bed.run(rounds=2)
        signed_by_others = len(bed.relay.get("forged")) - 1
        return {"applied": bed.ledger.role_of(target.did) == "0", "rounds": None,
                "ledger_writes": writes(bed, target.did), "rejected_txns": int(res["op"] == "REJECT"),
                "note": f"honest co-signatures on forged request: {signed_by_others}"}

    def malicious_garbage(bed):
        e = grant(bed, "f-garbage")
        bad = bed.agents_cfg[1]["indyDid"]  # signs second, i.e. before M valid signatures exist
        orig = bed.relay.post

        def poison(d, did, sig):
            orig(d, did, "1" * 88 if did == bad else sig)
        bed.relay.post = poison
        r = rounds_until(bed, e.did)
        txn = [t for t in bed.ledger.txns if t["operation"].get("dest") == e.did]
        return {"applied": r is not None, "rounds": r, "ledger_writes": writes(bed, e.did), "rejected_txns": 0,
                "note": f"signers on txn exclude the bad agent: {bool(txn) and bad not in txn[0]['signers']}"}

    def late_submitter(bed):
        for a in bed.agents:
            a.cfg.retry_after = 0
        e = grant(bed, "f-late")
        r = rounds_until(bed, e.did, which=[1, 2, 3, 4])  # attempt 0's submitter is away
        bed.dao.pass_proposal(bed.admins[0], bed.voters(),
                              [("MemberRegistry", "revokeRole", [f"did:indy:f:{e.did}"])], "f-late revoke")
        bed.run(which=[1, 2, 3, 4], rounds=3)
        bed.run(rounds=3)  # the late submitter returns with attempt 0 (the old grant) still open
        return {"applied": r is not None and bed.ledger.role_of(e.did) is None, "rounds": r,
                "ledger_writes": writes(bed, e.did), "rejected_txns": 0,
                "note": "old grant not replayed after the revocation"}

    def silent_submitter(bed):
        for a in bed.agents:
            a.cfg.retry_after = 0
        e = grant(bed, "f-silent")
        r = rounds_until(bed, e.did, which=[1, 2, 3, 4])
        return {"applied": r is not None, "rounds": r, "ledger_writes": writes(bed, e.did), "rejected_txns": 0}

    def partition(bed, k):
        e = grant(bed, f"f-part-{k}")
        cut = {bed.agents_cfg[i]["indyDid"] for i in range(5 - k, 5)}
        bed.relay.dropped |= cut
        r = rounds_until(bed, e.did, max_rounds=3)
        healed = None
        if r is None:
            bed.relay.dropped -= cut
            healed = rounds_until(bed, e.did, max_rounds=5)
        return {"applied": (r or healed) is not None, "rounds": r, "rounds_after_heal": healed,
                "ledger_writes": writes(bed, e.did), "rejected_txns": 0}

    def lapse(bed):
        e = grant(bed, "f-lapse")
        bed.run()
        h = Web3.keccak(text=f"did:indy:f:{e.did}")
        now = bed.chain.block_timestamp(bed.chain.head())
        bed.dao.guardian_action(bed.guardians[:3], "MemberRegistry", "freezeDid", [h, now + 3600])
        bed.run()
        frozen = bed.ledger.role_of(e.did) is None
        bed.dao.advance(3601)
        for a in bed.agents:
            a.reconcile()
        r = rounds_until(bed, e.did)
        return {"applied": frozen and r is not None, "rounds": r, "ledger_writes": writes(bed, e.did),
                "rejected_txns": 0, "note": "freeze applied, then restored by reconciliation after expiry"}

    scenario("baseline", baseline)
    scenario("agent crash and restart", crash)
    scenario("dropped events (all agents)", dropped)
    scenario("malicious agent forges request", malicious_forge)
    scenario("malicious agent posts invalid signatures", malicious_garbage)
    scenario("designated submitter silent", silent_submitter)
    scenario("silent submitter returns after a newer decision", late_submitter)
    scenario("partition: 1 of 5 agents cut from relay", lambda b: partition(b, 1))
    scenario("partition: 2 of 5 agents cut from relay", lambda b: partition(b, 2))
    scenario("guardian freeze expires", lapse)
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=Path("bench/results"))
    ap.add_argument("--only", nargs="*")
    a = ap.parse_args()
    want = set(a.only or ["e1", "e2", "e5", "ag", "e8"])
    meta = {"started": time.strftime("%Y-%m-%d %H:%M:%S")}
    if "e1" in want:
        r1, r2s = e1_e2s([5, 10, 25, 50, 100])
        write_csv(a.out / "e1_deploy.csv", r1)
        write_csv(a.out / "e2_scale.csv", r2s)
    if "e2" in want:
        write_csv(a.out / "e2_lifecycle.csv", e2())
    if "e5" in want:
        write_csv(a.out / "e5_verifier.csv", e5())
    if "ag" in want:
        write_csv(a.out / "agent_scale.csv", agent_scale([5, 10, 25, 50]))
    if "e8" in want:
        write_csv(a.out / "e8_faults.csv", e8())
    meta["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    (a.out / "meta.json").write_text(json.dumps(meta))


if __name__ == "__main__":
    main()
