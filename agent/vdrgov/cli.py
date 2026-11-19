"""Command line entry points.

  vdrgov relay  --port 8710
  vdrgov agent  --testbed ../testbed/local --org org1 --rpc http://127.0.0.1:8545 \
                --genesis pool_transactions_genesis --relay http://127.0.0.1:8710
  vdrgov bootstrap-indy --testbed ../testbed/local --genesis pool_transactions_genesis
  vdrgov verify --testbed ../testbed/local --rpc ... credential.json
  vdrgov indy-genesis-domain --testbed ../testbed/local >> domain_transactions_genesis
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path

import base58

from .agent import AgentConfig, GovernanceAgent
from .chain import Chain
from .keys import IndyKey
from .mapping import GOVERNANCE_RULES, auth_rule, build_request, nym
from .relay import HttpRelay, serve_relay
from .store import Store


def _testbed(path: Path) -> tuple[dict, list[dict], dict]:
    return (
        json.loads((path / "vdrgov.json").read_text()),
        json.loads((path / "agents.json").read_text()),
        json.loads((path / "deployment.json").read_text()),
    )


def cmd_relay(a) -> None:
    server = serve_relay(a.host, a.port)
    print(f"relay listening on {server.server_address}")
    while True:
        time.sleep(3600)


def cmd_agent(a) -> None:
    from .ledger import IndyVdrLedger

    _cfg, agents, dep = _testbed(a.testbed)
    me = next(x for x in agents if x["name"] == a.org)
    chain = Chain.connect(a.rpc, dep)
    agent = GovernanceAgent(
        me["name"], IndyKey.from_seed(bytes.fromhex(me["seed"])), chain, IndyVdrLedger(str(a.genesis)),
        HttpRelay(a.relay), Store(str(a.state or a.testbed / f"{a.org}.sqlite")),
        AgentConfig(retry_after=a.retry_after, reconcile_every=a.reconcile_every, heartbeat_every=a.heartbeat,
                    submit_stagger=a.submit_stagger),
    )
    agent.start()
    while True:
        try:
            agent.step()
        except Exception:  # keep running; the next step re-reads from the store
            logging.exception("step failed")
        time.sleep(a.poll)


def cmd_indy_genesis_domain(a) -> None:
    """Domain genesis NYMs that make each member's agent DID a TRUSTEE (append to the pool's file)."""
    agents = json.loads((a.testbed / "agents.json").read_text())
    for i, x in enumerate(agents):
        txn = {"reqSignature": {}, "txn": {"data": {"dest": x["indyDid"], "role": "0", "verkey": x["verkey"],
                                                    "alias": x["name"] + "-agent"},
                                           "metadata": {}, "type": "1"},
               "txnMetadata": {"seqNo": a.start_seq + i}, "ver": "1"}
        print(json.dumps(txn))


def cmd_bootstrap_indy(a) -> None:
    """One-time: set governance AUTH_RULEs to M agent signatures and demote the default trustee.
    Signed by every genesis agent, so it needs no single key."""
    from .ledger import IndyVdrLedger

    cfg, agents, _ = _testbed(a.testbed)
    keys = [IndyKey.from_seed(bytes.fromhex(x["seed"])) for x in agents]
    led = IndyVdrLedger(str(a.genesis))
    m = int(cfg["indyThreshold"])
    ops = [auth_rule(t, ac, f, o, nv, {"constraint_id": "ROLE", "role": "0", "sig_count": m,
                                       "need_to_be_owner": False, "metadata": {}})
           for (t, ac, f, o, nv) in GOVERNANCE_RULES]
    if a.default_trustee:
        ops.append(nym(a.default_trustee, None, None, "demote default trustee"))
    for i, op in enumerate(ops):
        req = build_request(op, keys[0].did, int(time.time() * 1000) + i)
        body = json.loads(req.body)
        body["signatures"] = {k.did: base58.b58encode(k.sign(req.signature_input)).decode() for k in keys}
        res = led.submit(body)
        print(op.note, res.get("op"), res.get("reason", ""))


def cmd_wait_pool(a) -> None:
    """Block until the Indy pool answers reads and the genesis agent trustees are on the ledger."""
    from .ledger import IndyVdrLedger

    _cfg, agents, _ = _testbed(a.testbed)
    did = agents[0]["indyDid"]
    end = time.time() + a.timeout
    while True:
        try:
            n = IndyVdrLedger(str(a.genesis)).get_nym(did)
            if n and n.get("role") == "0":
                print(f"Indy pool ready: {did} is a TRUSTEE")
                return
            err = f"{did} not on the ledger as TRUSTEE yet ({n})"
        except Exception as e:  # pool still starting: no consensus, timeouts
            err = str(e)
        if time.time() >= end:
            print(f"Indy pool not ready after {a.timeout:.0f}s: {err}")
            sys.exit(1)
        print(f"Indy pool not ready ({err}); retrying in {a.interval:.0f}s")
        time.sleep(a.interval)


def cmd_verify(a) -> None:
    from .verifier import GovernanceVerifier

    _cfg, _agents, dep = _testbed(a.testbed)
    v = GovernanceVerifier(Chain.connect(a.rpc, dep))
    r = v.check_credential(json.loads(Path(a.credential).read_text()))
    print(json.dumps({**r.__dict__, "verdict": r.verdict}, indent=2, default=str))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="vdrgov")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("relay")
    r.add_argument("--host", default="0.0.0.0")
    r.add_argument("--port", type=int, default=8710)
    r.set_defaults(fn=cmd_relay)

    g = sub.add_parser("agent")
    g.add_argument("--testbed", type=Path, required=True)
    g.add_argument("--org", required=True)
    g.add_argument("--rpc", default="http://127.0.0.1:8545")
    g.add_argument("--genesis", type=Path, required=True)
    g.add_argument("--relay", default="http://127.0.0.1:8710")
    g.add_argument("--state", type=Path)
    g.add_argument("--poll", type=float, default=1.0)
    g.add_argument("--retry-after", type=float, default=30.0)
    g.add_argument("--reconcile-every", type=float, default=60.0)
    g.add_argument("--submit-stagger", type=float, default=4.0,
                   help="seconds between successive signers submitting the same request")
    g.add_argument("--heartbeat", type=float, default=60.0, help="seconds between status log lines; 0 disables")
    g.set_defaults(fn=cmd_agent)

    d = sub.add_parser("indy-genesis-domain")
    d.add_argument("--testbed", type=Path, required=True)
    d.add_argument("--start-seq", type=int, default=100)
    d.set_defaults(fn=cmd_indy_genesis_domain)

    b = sub.add_parser("bootstrap-indy")
    b.add_argument("--testbed", type=Path, required=True)
    b.add_argument("--genesis", type=Path, required=True)
    b.add_argument("--default-trustee", default="V4SGRU86Z58d6TV7PBUe6f",
                   help="trustee created by generate_indy_pool_transactions; empty to keep")
    b.set_defaults(fn=cmd_bootstrap_indy)

    w = sub.add_parser("wait-pool")
    w.add_argument("--testbed", type=Path, required=True)
    w.add_argument("--genesis", type=Path, required=True)
    w.add_argument("--timeout", type=float, default=300.0)
    w.add_argument("--interval", type=float, default=5.0)
    w.set_defaults(fn=cmd_wait_pool)

    v = sub.add_parser("verify")
    v.add_argument("--testbed", type=Path, required=True)
    v.add_argument("--rpc", default="http://127.0.0.1:8545")
    v.add_argument("credential")
    v.set_defaults(fn=cmd_verify)

    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
