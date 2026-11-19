"""Testbed generation and deployment (local anvil, or a Besu network with funded accounts).

    python -m vdrgov.testbed generate --orgs 5 --out ../testbed/local
    python -m vdrgov.testbed deploy --config ../testbed/local --rpc http://127.0.0.1:8545

`generate` writes:
  vdrgov.json   Foundry deployment config (genesis members, guardian committee, thresholds)
  agents.json   per-organization agent seeds and EVM keys  (DEVELOPMENT ONLY: plain-text keys)
  trustees.json Indy trustee DIDs and verkeys, for the pool genesis (domain_transactions)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import subprocess
import time
from pathlib import Path

from .dao import anvil_accounts
from .keys import IndyKey

CONTRACTS_DIR = Path(__file__).resolve().parents[2] / "contracts"

# timelock per class in seconds: MEMBERSHIP, VALIDATOR, ROLES, AUTH_RULES, TRUST, LEDGER, META
PRODUCTION_DELAYS = [86_400, 86_400, 86_400, 259_200, 3_600, 172_800, 259_200]
EXPERIMENT_DELAYS = [0, 0, 0, 0, 0, 0, 0]


def accounts_needed(n_orgs: int, n_guardians: int = 5) -> int:
    return 1 + 2 * n_orgs + n_guardians


def generate(n_orgs: int, out: Path, n_guardians: int = 5, guardian_k: int = 3,
             delays: list[int] | None = None, voting_delay: int = 1, voting_period: int = 10,
             seed_label: str = "vdrgov-dev") -> dict:
    out.mkdir(parents=True, exist_ok=True)
    accts = anvil_accounts(accounts_needed(n_orgs, n_guardians))
    deployer, admins = accts[0], accts[1:1 + n_orgs]
    agent_evm = accts[1 + n_orgs:1 + 2 * n_orgs]
    guardians = accts[1 + 2 * n_orgs:1 + 2 * n_orgs + n_guardians]
    m = math.ceil(2 * n_orgs / 3)

    members, agents, trustees = [], [], []
    for i in range(n_orgs):
        seed = hashlib.sha256(f"{seed_label}-agent-{i}".encode()).digest()
        k = IndyKey.from_seed(seed)
        did = f"did:indy:vdrgov:org{i + 1}"
        members.append({"did": did, "admin": admins[i].address, "agent": agent_evm[i].address,
                        "agentDid": k.did, "agentVerkey": k.verkey})
        agents.append({"name": f"org{i + 1}", "orgDid": did, "seed": seed.hex(), "indyDid": k.did,
                       "verkey": k.verkey, "adminKey": "0x" + admins[i].key.hex().removeprefix("0x"), "agentKey": "0x" + agent_evm[i].key.hex().removeprefix("0x")})
        trustees.append({"did": k.did, "verkey": k.verkey, "alias": f"org{i + 1}-agent"})

    cfg = {
        "members": members,
        "guardian": {"members": [g.address for g in guardians], "threshold": guardian_k},
        "guardianKeys": ["0x" + g.key.hex().removeprefix("0x") for g in guardians],
        "indyThreshold": m,
        "votingDelayBlocks": voting_delay,
        "votingPeriodBlocks": voting_period,
        "timelockSeconds": delays if delays is not None else EXPERIMENT_DELAYS,
        "deployerKey": "0x" + deployer.key.hex().removeprefix("0x"),
    }
    (out / "vdrgov.json").write_text(json.dumps(cfg, indent=2))
    (out / "agents.json").write_text(json.dumps(agents, indent=2))
    (out / "trustees.json").write_text(json.dumps(trustees, indent=2))
    return cfg


def deploy(config_dir: Path, rpc: str) -> dict:
    cfg = json.loads((config_dir / "vdrgov.json").read_text())
    target = CONTRACTS_DIR / "config" / f"{config_dir.name}.json"
    target.write_text(json.dumps(cfg))
    env = dict(os.environ, CONFIG=f"config/{config_dir.name}.json")
    # a freshly started Besu network can answer RPC before it produces blocks steadily; retry
    for attempt in range(1, 4):
        r = subprocess.run(
            ["forge", "script", "script/Deploy.s.sol", "--rpc-url", rpc, "--broadcast", "--private-key",
             cfg["deployerKey"], "--slow", "-q", "--start-fresh"],  # each testbed is a new chain
            cwd=CONTRACTS_DIR, env=env, capture_output=True, text=True,
        )
        if r.returncode == 0:
            break
        print(f"forge deploy failed (attempt {attempt}):\n{(r.stderr or r.stdout)[-2000:]}", flush=True)
        if attempt == 3:
            raise SystemExit("contract deployment failed")
        time.sleep(15)
    from web3 import Web3

    chain_id = Web3(Web3.HTTPProvider(rpc)).eth.chain_id
    dep = json.loads((CONTRACTS_DIR / "deployments" / f"{chain_id}.json").read_text())
    (config_dir / "deployment.json").write_text(json.dumps(dep, indent=2))
    return dep


BESU_IPS = ["172.16.239.11", "172.16.239.12", "172.16.239.13", "172.16.239.14"]


def indy_ip(i: int) -> str:
    """Nodes 1-4 keep the addresses of the base compose file; further nodes use .105 upwards
    (.25-.30 would collide with the relay)."""
    return f"172.16.239.{20 + i if i <= 4 else 100 + i}"


def compose_agents(n_orgs: int, indy_nodes: int = 4, poll: float = 1.0) -> dict:
    """Generated compose services (JSON is valid compose YAML): the Indy pool size and one
    Governance Agent per organization. Indy nodes 1-4 are defined in docker-compose.yml and only get
    the pool size here; nodes 5+ are added. Agents spread their chain reads over the Besu validators."""
    ips = ",".join(indy_ip(i) for i in range(1, indy_nodes + 1))
    services: dict = {}
    for i in range(1, indy_nodes + 1):
        env = {"NODE_COUNT": str(indy_nodes), "NODE_IPS": ips, "NODE_NUM": str(i)}
        if i <= 4:
            services[f"indy{i}"] = {"environment": env}
        else:
            services[f"indy{i}"] = {
                "build": "./indy", "platform": "linux/amd64", "environment": env,
                "volumes": ["indy-shared:/shared", "../local:/testbed:ro"],
                "networks": {"vdr": {"ipv4_address": indy_ip(i)}},
            }
    for i in range(1, n_orgs + 1):
        services[f"agent-org{i}"] = {
            "build": {"context": "../..", "dockerfile": "testbed/docker/agent.Dockerfile"},
            "depends_on": ["relay"],
            "volumes": ["../local:/testbed", "indy-shared:/shared:ro"],
            "restart": "unless-stopped",
            "networks": ["vdr"],
            "command": ["agent", "--testbed", "/testbed", "--org", f"org{i}",
                        "--rpc", f"http://{BESU_IPS[(i - 1) % len(BESU_IPS)]}:8545",
                        "--genesis", "/shared/pool_transactions_genesis",
                        "--relay", "http://172.16.239.30:8710", "--state", f"/testbed/org{i}.sqlite",
                        "--poll", str(poll)],
        }
    return {"services": services}


def main() -> None:
    ap = argparse.ArgumentParser(prog="vdrgov.testbed")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate")
    g.add_argument("--orgs", type=int, default=5)
    g.add_argument("--out", type=Path, required=True)
    g.add_argument("--production-delays", action="store_true")
    c = sub.add_parser("compose-agents")
    c.add_argument("--orgs", type=int, default=5)
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--indy-nodes", type=int, default=4)
    c.add_argument("--poll", type=float, default=1.0)
    d = sub.add_parser("deploy")
    d.add_argument("--config", type=Path, required=True)
    d.add_argument("--rpc", default="http://127.0.0.1:8545")
    a = ap.parse_args()
    if a.cmd == "compose-agents":
        a.out.write_text(json.dumps(compose_agents(a.orgs, a.indy_nodes, a.poll), indent=2) + "\n")
        print(f"wrote {a.out} ({a.indy_nodes} Indy nodes, {a.orgs} agents, poll {a.poll}s)")
    elif a.cmd == "generate":
        generate(a.orgs, a.out, delays=PRODUCTION_DELAYS if a.production_delays else None)
        print(f"wrote {a.out}")
    else:
        dep = deploy(a.config, a.rpc)
        print(json.dumps(dep, indent=2))


if __name__ == "__main__":
    main()
