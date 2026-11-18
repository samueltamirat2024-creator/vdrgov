"""E8-live: the Indy pool itself enforces M agent signatures on governance transactions.

After bootstrap, for each governance transaction type that can be exercised without disturbing the
pool, submit the same request signed by M-1 agents (must be rejected) and by M agents (must be
accepted). Requests are built directly from agent keys, bypassing the DAO: this measures what a
coalition of agents can do on its own, which is the assumption behind the safety theorem.

    python bench/e8_live_threshold.py --out bench/results/e8_live_threshold.csv

Operations are no-ops or fresh entries: a new ENDORSER DID, re-setting a governance AUTH_RULE to its
current value, POOL_CONFIG with writes enabled, and LEDGERS_FREEZE of no ledgers.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from pathlib import Path

import base58

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

from vdrgov.keys import IndyKey  # noqa: E402
from vdrgov.ledger import IndyVdrLedger  # noqa: E402
from vdrgov.mapping import IndyOp, auth_rule, build_request, nym  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--testbed", type=Path, default=ROOT / "testbed" / "local")
    ap.add_argument("--out", type=Path, default=ROOT / "bench" / "results" / "e8_live_threshold.csv")
    a = ap.parse_args()

    agents = json.loads((a.testbed / "agents.json").read_text())
    m = int(json.loads((a.testbed / "vdrgov.json").read_text())["indyThreshold"])
    keys = [IndyKey.from_seed(bytes.fromhex(x["seed"])) for x in agents]
    led = IndyVdrLedger(str(a.testbed / "pool_transactions_genesis"))
    trustee_m = {"constraint_id": "ROLE", "role": "0", "sig_count": m, "need_to_be_owner": False, "metadata": {}}

    def cases(tag: str):
        e = IndyKey.deterministic(f"e8-live-{tag}")
        return [
            ("NYM grant ENDORSER", nym(e.did, "101", e.verkey, "grant endorser").operation),
            ("AUTH_RULE (re-set)", auth_rule("1", "ADD", "role", None, "101", trustee_m).operation),
            ("POOL_CONFIG", {"type": "111", "writes": True, "force": False}),
            ("LEDGERS_FREEZE", {"type": "9", "ledgers_ids": []}),
        ]

    def submit(op: dict, k: int) -> dict:
        signers = keys[:k]
        req = build_request(IndyOp(op, ""), signers[0].did, int(time.time() * 1000))
        body = json.loads(req.body)
        body["signatures"] = {s.did: base58.b58encode(s.sign(req.signature_input)).decode() for s in signers}
        return led.submit(body)

    rows, failures = [], 0
    tag = str(int(time.time()))
    for name, op in cases(tag):
        for k, expect in ((m - 1, "REJECT"), (m, "REPLY")):
            res = submit(op, k)
            got = res.get("op")
            ok = got == expect
            failures += not ok
            reason = str(res.get("reason", ""))
            reason = reason.split("Error: ")[-1][:80] if reason else ""
            rows.append({"operation": name, "signatures": k, "m": m, "expected": expect, "result": got,
                         "ok": ok, "reason": reason})
            print(f"{name:20s} {k} sigs: {got:7s} {'ok' if ok else '<< UNEXPECTED'} {reason}")
            time.sleep(0.2)

    a.out.parent.mkdir(parents=True, exist_ok=True)
    with a.out.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"wrote {a.out}; {'OK' if not failures else f'{failures} UNEXPECTED'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
