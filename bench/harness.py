"""Shared setup for the evaluation scripts: anvil chain, VDRGov deployment, agents, simulated Indy."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))

from eth_account import Account  # noqa: E402

from vdrgov.agent import AgentConfig, GovernanceAgent  # noqa: E402
from vdrgov.chain import Chain  # noqa: E402
from vdrgov.dao import Dao  # noqa: E402
from vdrgov.keys import IndyKey  # noqa: E402
from vdrgov.ledger import SimulatedIndyLedger  # noqa: E402
from vdrgov.relay import InMemoryRelay  # noqa: E402
from vdrgov.store import Store  # noqa: E402
from vdrgov.testbed import accounts_needed, deploy, generate  # noqa: E402


class Anvil:
    def __init__(self, n_accounts: int, block_time: float | None = None):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.port = s.getsockname()[1]
        s.close()
        cmd = ["anvil", "--port", str(self.port), "--accounts", str(n_accounts), "--silent",
               "--gas-limit", "1000000000", "--code-size-limit", "100000"]
        if block_time:
            cmd += ["--block-time", str(block_time)]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.rpc = f"http://127.0.0.1:{self.port}"
        for _ in range(200):
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                return
            except OSError:
                time.sleep(0.05)

    def close(self):
        self.proc.terminate()
        self.proc.wait()


class RpcCounter:
    """Counts JSON-RPC calls made through a web3 provider."""

    def __init__(self, w3):
        self.n = 0
        prov = w3.provider
        orig = prov.make_request

        def counted(method, params):
            self.n += 1
            return orig(method, params)

        prov.make_request = counted
        prov._request_func_cache = (None, None)  # web3 caches the middleware chain around make_request


@dataclass
class Bed:
    anvil: Anvil
    dir: Path
    cfg: dict
    agents_cfg: list[dict]
    dep: dict
    chain: Chain
    dao: Dao
    admins: list
    guardians: list
    ledger: SimulatedIndyLedger | None = None
    relay: InMemoryRelay | None = None
    agents: list[GovernanceAgent] = field(default_factory=list)

    def make_agent(self, i: int, store: Store | None = None, chain: Chain | None = None, **cfg) -> GovernanceAgent:
        a = self.agents_cfg[i]
        ag = GovernanceAgent(a["name"], IndyKey.from_seed(bytes.fromhex(a["seed"])), chain or self.chain,
                             self.ledger, self.relay, store or Store(),
                             AgentConfig(**{"retry_after": 3600, "reconcile_every": 3600, "anchor": False, **cfg}))
        ag.start()
        return ag

    def run(self, which=None, rounds=3):
        idx = range(len(self.agents)) if which is None else which
        for _ in range(rounds):
            for i in idx:
                self.agents[i].step()

    def voters(self):
        n = self.chain["MemberRegistry"].functions.activeOrganizationCount().call()
        return self.admins[: -(-2 * n // 3)]


def make_bed(n_orgs: int, with_agents: bool = True, anvil: Anvil | None = None) -> Bed:
    anvil = anvil or Anvil(accounts_needed(n_orgs))
    d = Path(tempfile.mkdtemp())
    cfg = generate(n_orgs, d, voting_period=max(10, 2 * n_orgs + 5))  # anvil mines one block per vote
    dep = deploy(d, anvil.rpc)
    chain = Chain.connect(anvil.rpc, dep)
    agents_cfg = json.loads((d / "agents.json").read_text())
    bed = Bed(anvil, d, cfg, agents_cfg, dep, chain, Dao(chain),
              [Account.from_key(a["adminKey"]) for a in agents_cfg],
              [Account.from_key(k) for k in cfg["guardianKeys"]])
    if with_agents:
        trustees = {a["indyDid"]: a["verkey"] for a in agents_cfg}
        bed.ledger = SimulatedIndyLedger(trustees=trustees, threshold=cfg["indyThreshold"])
        bed.relay = InMemoryRelay()
        bed.agents = [bed.make_agent(i) for i in range(n_orgs)]
    return bed


def deploy_gas(contracts_dir: Path, chain_id: int = 31337) -> tuple[int, int]:
    run = json.loads((contracts_dir / "broadcast" / "Deploy.s.sol" / str(chain_id) / "run-latest.json").read_text())
    rec = run["receipts"]
    return len(rec), sum(int(r["gasUsed"], 16) for r in rec)
