"""Deterministic mapping from an authorized DAO decision to Indy ledger operations (WP2 step 3c).

Every agent runs the same mapping on the same calldata and the same historical registry state
(read at the event's block), so all honest agents produce byte-identical requests and their
signatures can be combined into one M-of-N multi-signed transaction.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from indy_vdr import ledger
from web3 import Web3

from .authorization import Authorization
from .chain import Chain
from .events import GovernanceEvent

# MemberRegistry role code -> Indy role code (None = no role / demote)
INDY_ROLE: dict[int, str | None] = {0: None, 1: "0", 2: "2", 3: "101", 4: "201"}
ROLE_ANY = 255

# Indy txn type codes
NYM, NODE, ATTRIB, TAA, POOL_UPGRADE, POOL_CONFIG, AUTH_RULE = "1", "0", "100", "4", "109", "111", "120"

# Governance transaction rules whose signature count follows the DAO threshold M
# (txn type, action, field, old value, new value). Extend to match the pool's AUTH_RULE set.
POOL_RESTART, LEDGERS_FREEZE, TAA_AML, TAA_DISABLE, AUTH_RULES = "118", "9", "5", "8", "122"
_ROLES = ["0", "2", "101", "201"]

# Every authorization-map key that changes governance state. Each one is set to "M Trustee
# signatures" at bootstrap and rewritten when M changes. Keys follow indy-node's default AUTH_MAP
# (old value "" = no role); validate this list against the target indy-node version on a real pool,
# because any governance key left out keeps Indy's default of one Trustee signature.
GOVERNANCE_RULES: list[tuple[str, str, str, str | None, str]] = (
    [(NYM, "ADD", "role", None, r) for r in _ROLES]
    + [(NYM, "EDIT", "role", o, n) for o in _ROLES + [""] for n in _ROLES + [""] if o != n]
    + [
        (NODE, "ADD", "services", None, "['VALIDATOR']"),
        (NODE, "EDIT", "services", "['VALIDATOR']", "[]"),
        (NODE, "EDIT", "services", "[]", "['VALIDATOR']"),
        (POOL_UPGRADE, "ADD", "action", None, "start"),
        (POOL_UPGRADE, "EDIT", "action", "start", "cancel"),
        (POOL_CONFIG, "EDIT", "action", "*", "*"),
        (POOL_RESTART, "ADD", "action", None, "*"),
        # indy-node authorizes LEDGERS_FREEZE as an EDIT (9--EDIT--*--*--*, default 3 Trustees); an ADD
        # key does not exist and is rejected by AUTH_RULE (validated on indy-node 1.13.2).
        (LEDGERS_FREEZE, "EDIT", "*", "*", "*"),
        (AUTH_RULE, "EDIT", "*", "*", "*"),
        (AUTH_RULES, "EDIT", "*", "*", "*"),
        (TAA, "ADD", "*", None, "*"),
        (TAA, "EDIT", "*", "*", "*"),
        (TAA_AML, "ADD", "*", None, "*"),
        (TAA_DISABLE, "ADD", "*", None, "*"),
    ]
)


@dataclass(frozen=True)
class IndyOp:
    operation: dict[str, Any]
    note: str
    governance: bool = True  # needs M trustee signatures (False: single-signer, e.g. own ATTRIB)
    meta: dict[str, Any] = field(default_factory=dict, compare=False)

    def canonical(self) -> str:
        return json.dumps(self.operation, sort_keys=True, separators=(",", ":"))


def unqualify(did: str) -> str:
    """'did:indy:sovrin:ABC' -> 'ABC' (Indy NYM dest is the unqualified identifier)."""
    return did.rsplit(":", 1)[-1]


def nym(dest: str, role_code: str | None, verkey: str | None = None, note: str = "") -> IndyOp:
    op: dict[str, Any] = {"type": NYM, "dest": unqualify(dest), "role": role_code}
    if verkey:
        op["verkey"] = verkey
    return IndyOp(op, note or f"NYM {unqualify(dest)} role={role_code}")


def constraint(role: int, sig_count: int, need_to_be_owner: bool) -> dict[str, Any]:
    return {
        "constraint_id": "ROLE",
        "role": "*" if role == ROLE_ANY else INDY_ROLE[role],
        "sig_count": int(sig_count),
        "need_to_be_owner": bool(need_to_be_owner),
        "metadata": {},
    }


def auth_rule(txn_type: str, action: str, fld: str, old: str | None, new: str, cons: dict[str, Any]) -> IndyOp:
    op: dict[str, Any] = {
        "type": AUTH_RULE,
        "auth_type": txn_type,
        "auth_action": action,
        "field": fld,
        "new_value": new,
        "constraint": cons,
    }
    if action == "EDIT":
        op["old_value"] = old if old is not None else "*"
    return IndyOp(op, f"AUTH_RULE {txn_type} {action} {fld}")


class Mapper:
    def __init__(self, chain: Chain):
        self.chain = chain

    def ops_for(self, ev: GovernanceEvent, auth: Authorization) -> list[IndyOp]:
        fn, a = auth.function, auth.args
        mr = self.chain["MemberRegistry"]
        at = ev.block  # read registry state as it stood right after the event

        if auth.kind == "genesis":
            return []  # genesis trustees are in the pool genesis file

        if fn == "admitOrganization":
            return [nym(a["agentDid"], "0", a["agentVerkey"], f"admit org {a['did']}: agent becomes TRUSTEE")]

        if fn == "setOrganizationStatus":
            org = mr.functions.getOrganization(a["orgId"]).call(block_identifier=at)
            role = "0" if int(a["status"]) == 1 else None
            return [nym(org[3], role, None, f"org {a['orgId']} status {a['status']}: agent role {role}")]

        if fn == "setAgent":
            old = mr.functions.getOrganization(a["orgId"]).call(block_identifier=at - 1)
            ops = []
            if old[3] and unqualify(old[3]) != unqualify(a["agentDid"]):
                ops.append(nym(old[3], None, None, f"org {a['orgId']}: retire old agent DID"))
            ops.append(nym(a["agentDid"], "0", a["agentVerkey"], f"org {a['orgId']}: new agent TRUSTEE"))
            return ops

        if fn == "addNode":
            n = a["n"]
            if isinstance(n, dict):  # web3 decodes named struct fields as a mapping
                n = [n[k] for k in ("alias_", "dest", "nodeIp", "nodePort", "clientIp", "clientPort", "blsKey", "blsKeyPop")]
            data = {
                "alias": n[0],
                "node_ip": n[2],
                "node_port": int(n[3]),
                "client_ip": n[4],
                "client_port": int(n[5]),
                "services": ["VALIDATOR"],
                "blskey": n[6],
                "blskey_pop": n[7],
            }
            return [IndyOp({"type": NODE, "dest": n[1], "data": data}, f"NODE add {n[0]}")]

        if fn == "removeNode":
            node = mr.functions.getNode(a["alias_"]).call(block_identifier=at)
            return [IndyOp({"type": NODE, "dest": node[2], "data": {"alias": node[1], "services": []}}, f"NODE remove {node[1]}")]

        if fn == "grantRole":
            return [nym(a["did"], INDY_ROLE[int(a["role"])], a["verkey"] or None, f"grant role {a['role']}")]

        if fn == "revokeRole":
            return [nym(a["did"], None, None, "revoke role")]

        if fn in ("freezeDid", "confirmDidSuspension"):
            r = mr.functions.getRole(a["didHash"]).call(block_identifier=at)
            return [nym(r[1], None, None, f"{fn}: demote")]

        if fn == "liftDidSuspension":
            r = mr.functions.getRole(a["didHash"]).call(block_identifier=at)
            return [nym(r[1], INDY_ROLE[int(r[3])], None, "lift suspension: restore role")]

        if fn == "setRule":
            cons = constraint(int(a["role"]), int(a["sigCount"]), bool(a["needToBeOwner"]))
            old = a["oldValue"] or None
            return [auth_rule(a["txnType"], a["action"], a["field"], old, a["newValue"], cons)]

        if fn == "removeRule":
            rr = self.chain["AuthRuleRegistry"].functions.getRule(a["id"]).call(block_identifier=at - 1)
            m = self.chain["LedgerConfigRegistry"].functions.indyThreshold().call(block_identifier=at)
            # Indy cannot delete a rule; fall back to the most restrictive one (M trustees).
            return [auth_rule(rr[0], rr[1], rr[2], rr[3] or None, rr[4], constraint(1, m, False))]

        if fn == "setIndyThreshold":
            m = int(a["m"])
            return [auth_rule(t, ac, f, o, nv, constraint(1, m, False)) for (t, ac, f, o, nv) in GOVERNANCE_RULES]

        if fn == "setPoolConfig":
            return [IndyOp({"type": POOL_CONFIG, "writes": bool(a["writes"]), "force": bool(a["force"])}, "POOL_CONFIG")]

        if fn == "setTaa":
            op = {"type": TAA, "text": a["text"], "version": a["version"], "ratification_ts": int(a["ratificationTs"])}
            return [IndyOp(op, f"TAA {a['version']}")]

        if fn == "scheduleUpgrade":
            op = {
                "type": POOL_UPGRADE,
                "name": a["name"],
                "version": a["version"],
                "action": "cancel" if a["cancel"] else "start",
                "sha256": a["sha256_"],
                "schedule": json.loads(a["scheduleJson"] or "{}"),
                "reinstall": False,
                "force": False,
            }
            if a["packageName"]:
                op["package"] = a["packageName"]
            return [IndyOp(op, f"POOL_UPGRADE {a['version']}")]

        # Trust registry, policy, guardian committee, admin changes: governance-chain only.
        return []


def request_id(chain_id: int, log_address: str, seq: int, index: int, attempt: int) -> int:
    """Deterministic, JSON-safe Indy reqId for the index-th op of governance change `seq`."""
    h = Web3.solidity_keccak(
        ["uint256", "address", "uint256", "uint256", "uint256"],
        [chain_id, Web3.to_checksum_address(log_address), seq, index, attempt],
    )
    return int.from_bytes(bytes(h)[:6], "big") + 1


def build_request(op: IndyOp, submitter_did: str, req_id: int):
    """indy_vdr Request with fixed identifier and reqId, so its signature input is reproducible."""
    body = {"identifier": submitter_did, "operation": op.operation, "protocolVersion": 2, "reqId": req_id}
    return ledger.build_custom_request(body)
