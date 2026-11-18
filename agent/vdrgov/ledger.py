"""Ledger clients: a real Hyperledger Indy pool (indy-vdr) and an in-process simulator.

The simulator enforces the properties VDRGov relies on, with the same request serialization and
ed25519 signature checks as indy-node: AUTH_RULE constraints with role and sig_count, multi-
signatures, owner-only ATTRIB, and (identifier, reqId) replay protection. It is used for unit and
end-to-end tests and for the E8 fault-injection harness; experiments E3 to E6 use the real pool.
"""

from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import dataclass, field
from typing import Any, Protocol

import base58
from indy_vdr import ledger as vdr_ledger

from . import keys
from .mapping import ATTRIB, AUTH_RULE, GOVERNANCE_RULES, NODE, NYM, POOL_CONFIG, POOL_UPGRADE, TAA


class LedgerClient(Protocol):
    def submit(self, body: dict[str, Any]) -> dict[str, Any]: ...

    def get_nym(self, did: str) -> dict[str, Any] | None: ...

    def get_attrib(self, did: str, raw_name: str) -> dict[str, Any] | None: ...


def signature_input(body: dict[str, Any]) -> bytes:
    unsigned = {k: v for k, v in body.items() if k not in ("signature", "signatures")}
    return vdr_ledger.build_custom_request(unsigned).signature_input


# ---------------------------------------------------------------------------- simulator


def _match(value: str, pattern: str) -> bool:
    return pattern == "*" or value == pattern


@dataclass
class SimulatedIndyLedger:
    trustees: dict[str, str]  # did -> verkey (genesis)
    threshold: int  # initial sig_count for governance rules
    nyms: dict[str, dict[str, Any]] = field(default_factory=dict)
    rules: dict[tuple[str, str, str, str, str], dict[str, Any]] = field(default_factory=dict)
    nodes: dict[str, dict[str, Any]] = field(default_factory=dict)
    attribs: dict[tuple[str, str], Any] = field(default_factory=dict)
    pool_config: dict[str, Any] = field(default_factory=lambda: {"writes": True, "force": False})
    upgrades: list[dict[str, Any]] = field(default_factory=list)
    taa: list[dict[str, Any]] = field(default_factory=list)
    txns: list[dict[str, Any]] = field(default_factory=list)
    _seen: dict[tuple[str, int], dict[str, Any]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        for did, vk in self.trustees.items():
            self.nyms[did] = {"verkey": vk, "role": "0"}
        for (t, a, f, o, n) in GOVERNANCE_RULES:
            self.rules[(t, a, f, o or "", n)] = {
                "constraint_id": "ROLE", "role": "0", "sig_count": self.threshold, "need_to_be_owner": False,
            }

    # ------------------------------------------------------------------ reads

    def get_nym(self, did: str) -> dict[str, Any] | None:
        with self._lock:
            n = self.nyms.get(did)
            return dict(n) if n else None

    def get_attrib(self, did: str, raw_name: str) -> dict[str, Any] | None:
        with self._lock:
            return self.attribs.get((did, raw_name))

    def role_of(self, did: str) -> str | None:
        n = self.get_nym(did)
        return n["role"] if n else None

    # ------------------------------------------------------------------ write path

    def submit(self, body: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            key = (body.get("identifier", ""), int(body.get("reqId", 0)))
            if key in self._seen:
                return self._seen[key]
            try:
                signers = self._verified_signers(body)
                op = body["operation"]
                self._authorize(body["identifier"], op, signers)
                self._apply(op)
            except PermissionError as e:
                return {"op": "REJECT", "reason": str(e)}
            except (KeyError, ValueError) as e:
                return {"op": "REQNACK", "reason": f"malformed: {e}"}
            seq = len(self.txns) + 1
            self.txns.append({"seqNo": seq, "identifier": body["identifier"], "reqId": key[1], "operation": op,
                              "signers": sorted(signers)})
            reply = {"op": "REPLY", "result": {"seqNo": seq, "reqId": key[1], "type": op["type"]}}
            self._seen[key] = reply
            return reply

    def _verified_signers(self, body: dict[str, Any]) -> set[str]:
        sigs: dict[str, str] = dict(body.get("signatures") or {})
        if body.get("signature"):
            sigs[body["identifier"]] = body["signature"]
        if body["identifier"] not in sigs:
            raise PermissionError("identifier's signature is missing")
        msg = signature_input(body)
        ok = set()
        for did, sig in sigs.items():
            n = self.nyms.get(did)
            if not n or not n.get("verkey"):
                raise PermissionError(f"unknown signer {did}")
            if not keys.verify(did, n["verkey"], msg, base58.b58decode(sig)):
                raise PermissionError(f"bad signature from {did}")
            ok.add(did)
        return ok

    def _rule_for(self, t: str, action: str, fld: str, old: str, new: str) -> dict[str, Any]:
        for (rt, ra, rf, ro, rn), c in self.rules.items():
            if rt == t and ra == action and _match(fld, rf) and (ra == "ADD" or _match(old, ro)) and _match(new, rn):
                return c
        # like indy-node, a key without an explicit rule falls back to one Trustee signature, so a
        # governance key missing from the bootstrap shows up as a single-key path in tests
        return {"constraint_id": "ROLE", "role": "0", "sig_count": 1, "need_to_be_owner": False}

    def _check(self, c: dict[str, Any], signers: set[str], owner: str | None) -> None:
        if c.get("need_to_be_owner") and owner not in signers:
            raise PermissionError("owner signature required")
        role, need = c["role"], int(c["sig_count"])
        have = sum(1 for d in signers if role == "*" or self.nyms[d].get("role") == role)
        if have < need:
            raise PermissionError(f"needs {need} signature(s) of role {role}, has {have}")

    def _authorize(self, identifier: str, op: dict[str, Any], signers: set[str]) -> None:
        t = op["type"]
        if not self.pool_config["writes"] and t not in (POOL_CONFIG, POOL_UPGRADE):
            raise PermissionError("pool is in read-only mode")
        if t == NYM:
            cur = self.nyms.get(op["dest"])
            new_role = op.get("role")
            new_s = "" if new_role is None else str(new_role)
            if cur is None:
                if new_role is None:  # plain identity: any signer
                    return
                return self._check(self._rule_for(NYM, "ADD", "role", "", new_s), signers, None)
            old_s = "" if cur.get("role") is None else str(cur["role"])
            if "role" in op and old_s != new_s:
                self._check(self._rule_for(NYM, "EDIT", "role", old_s, new_s), signers, op["dest"])
            if op.get("verkey") and op["verkey"] != cur.get("verkey"):
                self._check({"role": "*", "sig_count": 1, "need_to_be_owner": True}, signers, op["dest"])
            return
        if t == ATTRIB:
            if op["dest"] not in signers or len(signers) < 1:
                raise PermissionError("ATTRIB needs the owner's signature")
            return
        if t == NODE:
            svc = op["data"].get("services")
            cur = self.nodes.get(op["dest"])
            if cur is None:
                return self._check(self._rule_for(NODE, "ADD", "services", "", str(svc).replace('"', "'")), signers, None)
            return self._check(
                self._rule_for(NODE, "EDIT", "services", str(cur.get("services")).replace('"', "'"),
                               str(svc).replace('"', "'")), signers, None)
        if t == AUTH_RULE:
            return self._check(self._rule_for(AUTH_RULE, "EDIT", "*", "*", "*"), signers, None)
        if t == POOL_CONFIG:
            return self._check(self._rule_for(POOL_CONFIG, "EDIT", "action", "*", "*"), signers, None)
        if t == POOL_UPGRADE:
            return self._check(self._rule_for(POOL_UPGRADE, "ADD", "action", "", op["action"]), signers, None)
        if t == TAA:
            return self._check(self._rule_for(TAA, "ADD", "*", "", "*"), signers, None)
        raise PermissionError(f"unsupported txn type {t}")

    def _apply(self, op: dict[str, Any]) -> None:
        t = op["type"]
        if t == NYM:
            cur = self.nyms.setdefault(op["dest"], {"verkey": None, "role": None})
            if "role" in op:
                cur["role"] = op["role"]
            if op.get("verkey"):
                cur["verkey"] = op["verkey"]
        elif t == ATTRIB:
            raw = json.loads(op["raw"])
            for k, v in raw.items():
                self.attribs[(op["dest"], k)] = v
        elif t == NODE:
            self.nodes.setdefault(op["dest"], {}).update(op["data"])
        elif t == AUTH_RULE:
            key = (op["auth_type"], op["auth_action"], op["field"], op.get("old_value", "") or "", op["new_value"])
            self.rules[key] = op["constraint"]
        elif t == POOL_CONFIG:
            self.pool_config = {"writes": op["writes"], "force": op["force"]}
        elif t == POOL_UPGRADE:
            self.upgrades.append(op)
        elif t == TAA:
            self.taa.append(op)


# ---------------------------------------------------------------------------- real pool


class IndyVdrLedger:
    """Hyperledger Indy pool access through indy-vdr (used against the Docker pool)."""

    def __init__(self, genesis_path: str):
        import indy_vdr

        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever, daemon=True).start()
        self._pool = self._run(indy_vdr.open_pool(transactions_path=genesis_path))

    def _run(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout=60)

    def submit(self, body: dict[str, Any]) -> dict[str, Any]:
        req = vdr_ledger.build_custom_request(body)
        try:
            result = self._run(self._pool.submit_request(req))
            return {"op": "REPLY", "result": result}
        except Exception as e:  # indy_vdr raises VdrError with the ledger's reason
            msg = str(e)
            if "already" in msg.lower():  # same (identifier, reqId) was already ordered
                return {"op": "REPLY", "result": {"duplicate": True}}
            return {"op": "REJECT", "reason": msg}

    def get_nym(self, did: str) -> dict[str, Any] | None:
        req = vdr_ledger.build_get_nym_request(None, did)
        res = self._run(self._pool.submit_request(req))
        data = res.get("data")
        if not data:
            return None
        d = json.loads(data) if isinstance(data, str) else data
        return {"verkey": d.get("verkey"), "role": d.get("role")}

    def get_nym_txn(self, did: str) -> dict[str, Any] | None:
        """The NYM's current role plus the domain ledger transaction that last wrote it, with the DIDs
        that signed it (used by the E3 evaluation to show M agent signatures on the real pool)."""
        res = self._run(self._pool.submit_request(vdr_ledger.build_get_nym_request(None, did)))
        data = res.get("data")
        if not data:
            return None
        d = json.loads(data) if isinstance(data, str) else data
        seq = int(res.get("seqNo") or d.get("seqNo") or 0)
        signers: list[str] = []
        if seq:
            txn = self._run(self._pool.submit_request(vdr_ledger.build_get_txn_request(None, 1, seq)))
            sig = (txn.get("data") or {}).get("reqSignature") or {}
            signers = [v.get("from") for v in sig.get("values", [])]
        return {"role": d.get("role"), "verkey": d.get("verkey"), "seqNo": seq, "signers": signers}

    def get_attrib(self, did: str, raw_name: str) -> dict[str, Any] | None:
        req = vdr_ledger.build_get_attrib_request(None, did, raw_name, None, None)
        res = self._run(self._pool.submit_request(req))
        data = res.get("data")
        if not data:
            return None
        d = json.loads(data) if isinstance(data, str) else data
        return d.get(raw_name)
