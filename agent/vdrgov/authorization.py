"""Proposal verification (WP2 step 3b).

For each governance event the agent finds the decision that caused it, on-chain, and returns the
decoded calldata of that decision. Indy requests are then built from this calldata, never from
the event alone, so a compromised RPC endpoint or a forged log cannot make an agent sign.

Accepted causes:
  * an executed Governor proposal (ProposalExecuted in the same transaction, state == Executed,
    and an action in `proposalDetails` whose target and function match the event);
  * a GuardianModule action (ActionExecuted in the same transaction, recorded as executed);
  * genesis bootstrapping (sequence numbers up to the genesis sequence, already in Indy genesis).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from web3 import Web3

from .chain import PROPOSAL_EXECUTED, Chain
from .events import EventReader, GovernanceEvent

# event name -> function that emits it, per contract
EVENT_SOURCE: dict[str, dict[str, str]] = {
    "MemberRegistry": {
        "OrganizationAdmitted": "admitOrganization",
        "OrganizationStatusChanged": "setOrganizationStatus",
        "OrganizationAdminChanged": "setOrganizationAdmin",
        "AgentChanged": "setAgent",
        "NodeAdded": "addNode",
        "NodeRemoved": "removeNode",
        "RoleGranted": "grantRole",
        "RoleRevoked": "revokeRole",
        "DidFrozen": "freezeDid",
        "DidSuspensionConfirmed": "confirmDidSuspension",
        "DidSuspensionLifted": "liftDidSuspension",
        "GuardianChanged": "setGuardian",
        "MaxEmergencyDurationChanged": "setMaxEmergencyDuration",
    },
    "AuthRuleRegistry": {
        "RuleSet": "setRule",
        "RuleRemoved": "removeRule",
        "GuardianChanged": "setGuardian",
        "MaxEmergencyDurationChanged": "setMaxEmergencyDuration",
    },
    "TrustRegistry": {
        "IssuerAccredited": "accreditIssuer",
        "IssuerStatusChanged": "setIssuerStatus",
        "IssuerFrozen": "freezeIssuer",
        "SchemaApproved": "approveSchema",
        "SchemaWithdrawn": "withdrawSchema",
        "GuardianChanged": "setGuardian",
        "MaxEmergencyDurationChanged": "setMaxEmergencyDuration",
    },
    "LedgerConfigRegistry": {
        "IndyThresholdSet": "setIndyThreshold",
        "PoolConfigSet": "setPoolConfig",
        "TaaSet": "setTaa",
        "UpgradeScheduled": "scheduleUpgrade",
        "GuardianChanged": "setGuardian",
        "MaxEmergencyDurationChanged": "setMaxEmergencyDuration",
    },
    "ThresholdPolicy": {
        "ClassParamsSet": "setClassParams",
        "SelectorClassSet": "setSelectorClass",
        "GuardianChanged": "setGuardian",
        "MaxEmergencyDurationChanged": "setMaxEmergencyDuration",
    },
    "GuardianModule": {
        "CommitteeSet": "setCommittee",
        "GuardianChanged": "setGuardian",
        "MaxEmergencyDurationChanged": "setMaxEmergencyDuration",
    },
}

GUARDIAN_FUNCTIONS = {"freezeDid", "freezeIssuer"}


class Unauthorized(Exception):
    """The event has no executed DAO decision (or guardian action) behind it."""


@dataclass(frozen=True)
class Authorization:
    kind: str  # "proposal" | "guardian" | "genesis"
    reference: int | str | None  # proposal id or guardian action id
    function: str
    args: dict[str, Any]


class Authorizer:
    def __init__(self, chain: Chain, reader: EventReader, genesis_seq: int):
        self.chain = chain
        self.reader = reader
        self.genesis_seq = genesis_seq
        self._executed_topic = bytes(Web3.keccak(text="ProposalExecuted(uint256)"))
        self._guardian_topic = bytes(Web3.keccak(text="ActionExecuted(bytes32,address,bytes)"))

    def authorize(self, ev: GovernanceEvent) -> Authorization:
        if ev.seq <= self.genesis_seq:
            return Authorization("genesis", None, "bootstrapOrganization", dict(ev.args))
        function = EVENT_SOURCE.get(ev.contract, {}).get(ev.event)
        if function is None:
            raise Unauthorized(f"unknown event {ev.contract}.{ev.event}")

        receipt = self.chain.w3.eth.get_transaction_receipt(ev.tx_hash)
        if receipt["status"] != 1:
            raise Unauthorized("transaction reverted")

        if function in GUARDIAN_FUNCTIONS:
            return self._authorize_guardian(ev, receipt, function)
        return self._authorize_proposal(ev, receipt, function)

    # ---------------------------------------------------------------- proposal path

    def _authorize_proposal(self, ev: GovernanceEvent, receipt: Any, function: str) -> Authorization:
        gov = self.chain["VDRGovernor"]
        proposal_ids = [
            int.from_bytes(bytes(lg["data"])[:32], "big")
            for lg in receipt["logs"]
            if Web3.to_checksum_address(lg["address"]) == gov.address
            and lg["topics"]
            and bytes(lg["topics"][0]) == self._executed_topic
        ]
        if len(proposal_ids) != 1:
            raise Unauthorized(f"expected one executed proposal in tx, found {len(proposal_ids)}")
        pid = proposal_ids[0]
        if gov.functions.state(pid).call() != PROPOSAL_EXECUTED:
            raise Unauthorized(f"proposal {pid} is not in the Executed state")

        targets, _values, calldatas, _desc = gov.functions.proposalDetails(pid).call()
        contract = self.chain[ev.contract]

        # k-th event of this kind from this contract in the tx <-> k-th matching action
        same = [
            e for e in self.reader.decode_receipt(receipt) if e.contract == ev.contract and e.event == ev.event
        ]
        k = next(i for i, e in enumerate(same) if e.log_index == ev.log_index)
        matches = []
        for t, data in zip(targets, calldatas):
            if Web3.to_checksum_address(t) != contract.address:
                continue
            fn, args = contract.decode_function_input(bytes(data))
            if fn.fn_name == function:
                matches.append(dict(args))
        if k >= len(matches):
            raise Unauthorized(f"no action {ev.contract}.{function} in proposal {pid} for event #{k}")
        args = matches[k]
        _check_consistent(ev, function, args)
        return Authorization("proposal", pid, function, args)

    # ---------------------------------------------------------------- guardian path

    def _authorize_guardian(self, ev: GovernanceEvent, receipt: Any, function: str) -> Authorization:
        g = self.chain["GuardianModule"]
        target = self.chain[ev.contract]
        ids = [
            bytes(lg["topics"][1])
            for lg in receipt["logs"]
            if Web3.to_checksum_address(lg["address"]) == g.address
            and lg["topics"]
            and bytes(lg["topics"][0]) == self._guardian_topic
        ]
        if len(ids) != 1:
            raise Unauthorized("expected one guardian action in tx")
        action = g.functions.getAction(ids[0]).call()
        a_target, a_data, _epoch, _approvals, executed = action
        if not executed or Web3.to_checksum_address(a_target) != target.address:
            raise Unauthorized("guardian action not executed or wrong target")
        fn, args = target.decode_function_input(bytes(a_data))
        if fn.fn_name != function:
            raise Unauthorized("guardian action does not match event")
        args = dict(args)
        _check_consistent(ev, function, args)
        return Authorization("guardian", "0x" + ids[0].hex(), function, args)


def _check_consistent(ev: GovernanceEvent, function: str, args: dict[str, Any]) -> None:
    """Defence in depth: key fields of the event must equal those of the calldata."""
    pairs = {
        "grantRole": [("did", "did"), ("role", "role")],
        "revokeRole": [("did", "did")],
        "admitOrganization": [("did", "did"), ("admin", "admin"), ("agentDid", "agentDid")],
        "removeNode": [("alias_", "alias_")],
        "freezeDid": [("didHash", "didHash"), ("until", "until")],
        "setIndyThreshold": [("m", "m")],
    }.get(function, [])
    for e_key, a_key in pairs:
        if e_key in ev.args and ev.args[e_key] != args.get(a_key):
            raise Unauthorized(f"event field {e_key} differs from calldata")
