"""End-to-end harness: anvil (governance chain) + deployed VDRGov + N Governance Agents +
a simulated Indy ledger with the same request serialization and signature rules as indy-node."""

from __future__ import annotations

import json
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import pytest
from eth_account import Account

from vdrgov.agent import AgentConfig, GovernanceAgent
from vdrgov.chain import Chain
from vdrgov.dao import Dao
from vdrgov.keys import IndyKey
from vdrgov.ledger import SimulatedIndyLedger
from vdrgov.relay import InMemoryRelay
from vdrgov.store import Store
from vdrgov.testbed import accounts_needed, deploy, generate

N_ORGS = 5


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@dataclass
class Testbed:
    rpc: str
    dir: Path
    cfg: dict
    agents_cfg: list[dict]
    chain: Chain
    dao: Dao
    ledger: SimulatedIndyLedger
    relay: InMemoryRelay
    agents: list[GovernanceAgent]
    admins: list
    guardians: list

    def make_agent(self, i: int, store: Store | None = None, **cfg) -> GovernanceAgent:
        a = self.agents_cfg[i]
        ag = GovernanceAgent(
            a["name"], IndyKey.from_seed(bytes.fromhex(a["seed"])), self.chain, self.ledger, self.relay,
            store or Store(), AgentConfig(**{"retry_after": 3600, "reconcile_every": 3600, **cfg}),
        )
        ag.start()
        return ag

    def run(self, which: list[int] | None = None, rounds: int = 3) -> None:
        idx = range(len(self.agents)) if which is None else which
        for _ in range(rounds):
            for i in idx:
                self.agents[i].step()


@pytest.fixture(scope="module")
def anvil():
    port = _free_port()
    proc = subprocess.Popen(
        ["anvil", "--port", str(port), "--accounts", str(accounts_needed(N_ORGS)), "--silent", "--chain-id", "31337"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    rpc = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    yield rpc
    proc.terminate()


@pytest.fixture()
def tb(anvil, tmp_path_factory) -> Testbed:
    # each test gets a fresh deployment on the shared chain
    d = tmp_path_factory.mktemp("testbed")
    cfg = generate(N_ORGS, d)
    dep = deploy(d, anvil)
    chain = Chain.connect(anvil, dep)
    agents_cfg = json.loads((d / "agents.json").read_text())
    trustees = {t["did"]: t["verkey"] for t in json.loads((d / "trustees.json").read_text())}
    ledger = SimulatedIndyLedger(trustees=trustees, threshold=cfg["indyThreshold"])
    relay = InMemoryRelay()
    tbed = Testbed(anvil, d, cfg, agents_cfg, chain, Dao(chain), ledger, relay, [],
                   [Account.from_key(a["adminKey"]) for a in agents_cfg],
                   [Account.from_key(k) for k in cfg["guardianKeys"]])
    tbed.agents = [tbed.make_agent(i) for i in range(N_ORGS)]
    return tbed
