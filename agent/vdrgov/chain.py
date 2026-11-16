"""Access to the VDRGov contracts on the governance chain (Besu, or anvil for development)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from web3 import Web3
from web3.contract import Contract
from web3.middleware import ExtraDataToPOAMiddleware

CONTRACT_NAMES = (
    "GovernanceLog",
    "MemberRegistry",
    "AuthRuleRegistry",
    "TrustRegistry",
    "LedgerConfigRegistry",
    "ThresholdPolicy",
    "GuardianModule",
    "VDRGovernor",
)

# Registries whose events carry a governance sequence number.
SEQUENCED = ("MemberRegistry", "AuthRuleRegistry", "TrustRegistry", "LedgerConfigRegistry", "ThresholdPolicy", "GuardianModule")

# Governor ProposalState enum
PROPOSAL_EXECUTED = 7


def default_artifacts_dir() -> Path:
    env = os.environ.get("VDRGOV_ARTIFACTS")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[2] / "contracts" / "out"


def load_abi(name: str, artifacts: Path | None = None) -> list[dict[str, Any]]:
    artifacts = artifacts or default_artifacts_dir()
    path = artifacts / f"{name}.sol" / f"{name}.json"
    return json.loads(path.read_text())["abi"]


@dataclass
class Chain:
    w3: Web3
    contracts: dict[str, Contract]
    deploy_block: int
    genesis_seq: int = 0

    @classmethod
    def connect(cls, rpc_url: str, deployment: dict[str, Any] | str | Path, artifacts: Path | None = None) -> "Chain":
        if not isinstance(deployment, dict):
            deployment = json.loads(Path(deployment).read_text())
        w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 30}))
        # Besu QBFT keeps validators and seals in extraData (> 32 bytes); without this middleware
        # web3 rejects every block it reads (get_block, and fee defaults when building transactions).
        w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
        contracts = {
            n: w3.eth.contract(address=Web3.to_checksum_address(deployment[n]), abi=load_abi(n, artifacts))
            for n in CONTRACT_NAMES
        }
        return cls(w3=w3, contracts=contracts, deploy_block=int(deployment.get("deployBlock", 0)),
                   genesis_seq=int(deployment.get("genesisSeq", 0)))

    def __getitem__(self, name: str) -> Contract:
        return self.contracts[name]

    @property
    def chain_id(self) -> int:
        return self.w3.eth.chain_id

    def name_of(self, address: str) -> str | None:
        address = Web3.to_checksum_address(address)
        for n, c in self.contracts.items():
            if c.address == address:
                return n
        return None

    def head(self) -> int:
        return self.w3.eth.block_number

    def block_timestamp(self, number: int) -> int:
        return int(self.w3.eth.get_block(number)["timestamp"])
