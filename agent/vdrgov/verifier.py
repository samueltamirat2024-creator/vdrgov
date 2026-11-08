"""Governance-aware credential verification (WP4).

A verifier asks two separate questions about a credential:
  * valid at issuance: was the issuer accredited (and not frozen or suspended), and the schema
    approved, in the governance state at the moment the credential was issued?
  * valid now: is that still true in the current governance state?

Issuance time is mapped to a governance-chain block by binary search on block timestamps. On Indy
ledgers, agents also anchor (governance seq, block) on their own DIDs, so a verifier can cross-check
which governance state a ledger write was made under (`anchor_of`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any

from web3 import Web3

from .chain import Chain
from .ledger import LedgerClient

STATUS = {0: "unknown", 1: "active", 2: "suspended", 3: "revoked"}


@dataclass
class TrustCheck:
    issuer: str
    schema: str | None
    issued_at: int  # unix seconds
    issuance_block: int
    valid_at_issuance: bool
    valid_now: bool
    issuer_status_at_issuance: str
    frozen_until_at_issuance: int
    schema_status_at_issuance: str | None
    notes: list[str] = field(default_factory=list)

    @property
    def verdict(self) -> str:
        if self.valid_at_issuance and self.valid_now:
            return "valid"
        if self.valid_at_issuance:
            return "valid-at-issuance-only"
        return "invalid"


class GovernanceVerifier:
    def __init__(self, chain: Chain, cache_size: int = 4096):
        self.chain = chain
        self._block_at = lru_cache(maxsize=cache_size)(self._block_at_uncached)
        self._authorized = lru_cache(maxsize=cache_size)(self._authorized_uncached)

    # ------------------------------------------------------------------ time -> block
    def _block_at_uncached(self, ts: int, head: int) -> int:
        """Highest block with timestamp <= ts (deploy block if earlier)."""
        lo, hi = self.chain.deploy_block, head
        if self.chain.block_timestamp(lo) > ts:
            return lo - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.chain.block_timestamp(mid) <= ts:
                lo = mid
            else:
                hi = mid - 1
        return lo

    def block_at(self, ts: int) -> int:
        head = self.chain.head()
        if self.chain.block_timestamp(head) <= ts:
            return head  # not cached: the head moves
        return self._block_at(ts, head)

    # ------------------------------------------------------------------ registry reads
    def _authorized_uncached(self, did_hash: bytes, schema_hash: bytes, block: int, ts: int) -> bool:
        return bool(
            self.chain["TrustRegistry"].functions.isAuthorizedAt(did_hash, schema_hash, block, ts).call()
        )

    def check(self, issuer_did: str, schema_id: str | None, issued_at: int | datetime) -> TrustCheck:
        if isinstance(issued_at, datetime):
            issued_at = int(issued_at.replace(tzinfo=issued_at.tzinfo or timezone.utc).timestamp())
        tr = self.chain["TrustRegistry"]
        did_hash = bytes(Web3.keccak(text=issuer_did))
        schema_hash = bytes(Web3.keccak(text=schema_id)) if schema_id else b"\x00" * 32
        notes: list[str] = []

        b = self.block_at(issued_at)
        if b < self.chain.deploy_block:
            notes.append("issued before the governance registry existed")
            at_issuance = False
            st, until, sst = 0, 0, None
        else:
            at_issuance = self._authorized(did_hash, schema_hash, b, issued_at)
            st, until = tr.functions.issuerStatusAt(did_hash, b).call()
            sst = STATUS[tr.functions.schemaStatusAt(schema_hash, b).call()] if schema_id else None
            if until and issued_at < until:
                notes.append(f"issuer frozen by guardian until {until}")

        head = self.chain.head()
        now_ts = self.chain.block_timestamp(head)
        valid_now = bool(tr.functions.isAuthorizedAt(did_hash, schema_hash, head, now_ts).call())
        return TrustCheck(issuer_did, schema_id, issued_at, b, at_issuance, valid_now, STATUS[st], int(until), sst, notes)

    # ------------------------------------------------------------------ credentials
    def check_credential(self, credential: dict[str, Any]) -> TrustCheck:
        """W3C VC (issuer, validFrom/issuanceDate, credentialSchema) or an AnonCreds credential
        (schema_id, cred_def_id; issuance time must be given as `issued_at`)."""
        if "cred_def_id" in credential:  # AnonCreds
            issuer = credential.get("issuer_did") or "did:indy:" + credential["cred_def_id"].split(":")[0]
            schema = credential.get("schema_id")
            ts = int(credential["issued_at"])
            return self.check(issuer, schema, ts)
        issuer = credential["issuer"]["id"] if isinstance(credential["issuer"], dict) else credential["issuer"]
        when = credential.get("validFrom") or credential.get("issuanceDate")
        if when is None:
            raise ValueError("credential has no validFrom / issuanceDate")
        ts = datetime.fromisoformat(when.replace("Z", "+00:00"))
        schema = None
        cs = credential.get("credentialSchema")
        if isinstance(cs, list):
            cs = cs[0] if cs else None
        if isinstance(cs, dict):
            schema = cs.get("id")
        return self.check(issuer, schema, ts)


def anchor_of(ledger: LedgerClient, agent_did: str) -> dict[str, Any] | None:
    """Latest governance anchor an agent wrote on the Indy ledger: {seq, block, chain}."""
    return ledger.get_attrib(agent_did, "vdrgov_anchor")
