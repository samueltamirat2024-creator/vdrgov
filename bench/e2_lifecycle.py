"""E2: gas per lifecycle stage, per operation class, on a local anvil chain.

    python bench/e2_lifecycle.py --orgs 5 --out bench/results/e2_anvil_5orgs.csv

Gas is deterministic, so anvil figures equal Besu figures for the same contracts; latency
figures from this script are not meaningful (anvil mines instantly) and are reported by E3 on
the Besu testbed instead.
"""

from __future__ import annotations

import argparse
import csv
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))

from eth_account import Account  # noqa: E402
from web3 import Web3  # noqa: E402

from vdrgov.chain import Chain  # noqa: E402
from vdrgov.dao import Dao  # noqa: E402
from vdrgov.keys import IndyKey  # noqa: E402
from vdrgov.testbed import accounts_needed, deploy, generate  # noqa: E402


def cases(i: int):
    e = IndyKey.deterministic(f"bench-endorser-{i}")
    node = IndyKey.deterministic(f"bench-node-{i}")
    acct = Account.create()
    return [
        ("MEMBERSHIP", [("MemberRegistry", "admitOrganization",
                         [f"did:indy:bench:org{i}", acct.address, acct.address, f"Agent{i}", "Verkey"])]),
        ("VALIDATOR", [("MemberRegistry", "addNode",
                        [1, (f"Node{i}", node.verkey, "10.0.0.9", 9701, "10.0.0.9", 9702, "bls", "pop")])]),
        ("ROLES", [("MemberRegistry", "grantRole", [f"did:indy:bench:{e.did}", e.verkey, 3, 1])]),
        ("AUTH_RULES", [("AuthRuleRegistry", "setRule", ["101", "ADD", "*", "", "*", 3, 1, False])]),
        ("TRUST", [("TrustRegistry", "accreditIssuer", [f"did:indy:bench:Issuer{i}", 1, []])]),
        ("LEDGER", [("LedgerConfigRegistry", "setPoolConfig", [True, False])]),
    ]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--orgs", type=int, default=5)
    ap.add_argument("--reps", type=int, default=2, help="each rep admits one org; keep ceil(2N/3) <= genesis orgs")
    ap.add_argument("--out", type=Path, default=Path("bench/results/e2.csv"))
    a = ap.parse_args()

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    anvil = subprocess.Popen(["anvil", "--port", str(port), "--accounts", str(accounts_needed(a.orgs)), "--silent",
                              "--gas-limit", "300000000"], stdout=subprocess.DEVNULL)
    rpc = f"http://127.0.0.1:{port}"
    time.sleep(1.5)
    try:
        d = Path(tempfile.mkdtemp())
        generate(a.orgs, d)
        dep = deploy(d, rpc)
        chain = Chain.connect(rpc, dep)
        dao = Dao(chain)
        import json
        agents = json.loads((d / "agents.json").read_text())
        admins = [Account.from_key(x["adminKey"]) for x in agents]
        rows = []
        for rep in range(a.reps):
            for cls, actions in cases(rep):
                n = chain["MemberRegistry"].functions.activeOrganizationCount().call()
                voters = admins[: -(-2 * n // 3)]  # ceil(2N/3) voters in favour; admitted orgs stay silent
                _pid, t = dao.pass_proposal(admins[0], voters, actions, f"{cls} rep {rep}")
                rows.append({"orgs": a.orgs, "class": cls, "rep": rep, **{f"gas_{k}": v for k, v in t.gas.items()},
                             "voters": len(voters)})
        a.out.parent.mkdir(parents=True, exist_ok=True)
        with a.out.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        print(f"wrote {len(rows)} rows to {a.out}")
        for r in rows[: len(cases(0))]:
            print(r)
    finally:
        anvil.terminate()


if __name__ == "__main__":
    main()
