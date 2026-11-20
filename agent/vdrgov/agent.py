"""Governance Agent (WP2, WP5).

One agent per member organization. It holds that organization's TRUSTEE key on the Indy ledger
and nothing else of value. Per step it:

  1. reads new governance events and checks their sequence numbers for gaps (re-reading if needed);
  2. for each event, in sequence order, finds the executed DAO decision (or guardian action) behind
     it, refusing anything without one;
  3. maps the decision's calldata to Indy operations, builds each request deterministically, signs
     it and posts the signature to the relay;
  4. collects signatures, verifies them against the members' agent keys, and submits once the
     identifier and M trustees have signed (any agent may submit; the ledger deduplicates);
  5. retries with the next submitter when the designated one stays silent;
  6. periodically reconciles Indy roles with the registries (freeze lapses, missed changes);
  7. anchors its progress (seq, block) on its own DID so verifiers can match ledger time to
     governance state (WP4).
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass
from typing import Any

import base58

from . import keys
from .authorization import Authorizer, Unauthorized
from .chain import Chain
from .events import EventReader, GovernanceEvent, find_gaps
from .ledger import LedgerClient
from .mapping import INDY_ROLE, IndyOp, Mapper, build_request, nym, request_id, unqualify
from .relay import SignatureRelay
from .store import Pending, Store

log = logging.getLogger("vdrgov.agent")


@dataclass
class AgentConfig:
    retry_after: float = 30.0  # seconds before trying the next submitter
    reconcile_every: float = 60.0  # seconds between reconciliations
    anchor: bool = True
    confirmations: int = 0  # blocks to wait before acting on an event
    heartbeat_every: float = 60.0  # seconds between status log lines (0 disables)
    # Every signer can submit a request once it has M signatures, but indy-node does not answer a
    # second copy of a request that is still being ordered, and indy-vdr then blocks the agent for
    # its ~30 s pool timeout. Signers therefore submit in a per-request order, one every
    # submit_stagger seconds (more than one 3 s ordering batch), each first checking the ledger.
    submit_stagger: float = 0.0


class GovernanceAgent:
    def __init__(
        self,
        name: str,
        key: keys.IndyKey,
        chain: Chain,
        ledger: LedgerClient,
        relay: SignatureRelay,
        store: Store | None = None,
        config: AgentConfig | None = None,
    ):
        self.name = name
        self.key = key
        self.chain = chain
        self.ledger = ledger
        self.relay = relay
        self.store = store or Store()
        self.cfg = config or AgentConfig()
        self.reader = EventReader(chain)
        self.authorizer = Authorizer(chain, self.reader, chain.genesis_seq)
        self.mapper = Mapper(chain)
        self._backlog: dict[int, GovernanceEvent] = {}
        self._last_reconcile = 0.0
        self._last_heartbeat = 0.0
        self._tried: dict[str, int] = {}
        self._quorum_at: dict[str, float] = {}
        self._quorum_cache: tuple[int, int, dict[str, str]] | None = None
        self.refusals: list[str] = []

    # ================================================================== lifecycle

    def start(self) -> None:
        """Start-up rebuild (WP5): reconcile before handling new events."""
        if self.store.get("scanned_block") is None:
            self.store.put("scanned_block", self.chain.deploy_block - 1)
        log.info("%s: starting as %s; chain %d head %d; governance seq %d; last applied seq %d",
                 self.name, self.key.did, self.chain.chain_id, self.chain.head(),
                 int(self.chain["GovernanceLog"].functions.seq().call()), self.store.last_seq())
        self.reconcile()
        self.heartbeat()

    def step(self) -> None:
        self._ingest()
        self._process()
        self._collect_and_submit()
        if time.monotonic() - self._last_reconcile >= self.cfg.reconcile_every:
            self.reconcile()
        if self.cfg.heartbeat_every and time.monotonic() - self._last_heartbeat >= self.cfg.heartbeat_every:
            self.heartbeat()

    def heartbeat(self) -> None:
        """One status line: progress through the governance log and the state of pending requests."""
        self._last_heartbeat = time.monotonic()
        log.info("%s: alive; scanned block %s; last applied seq %d; backlog %d; pending %s",
                 self.name, self.store.get("scanned_block"), self.store.last_seq(), len(self._backlog),
                 self.store.counts() or "{}")

    # ================================================================== 1. ingest + gaps

    def _ingest(self) -> None:
        head = self.chain.head() - self.cfg.confirmations
        frm = int(self.store.get("scanned_block", self.chain.deploy_block - 1)) + 1
        if frm <= head:
            for ev in self.reader.read(frm, head):
                if ev.seq > self.store.last_seq():
                    self._backlog[ev.seq] = ev
            self.store.put("scanned_block", head)
        gaps = find_gaps(self._backlog.keys(), self.store.last_seq())
        if gaps:
            # Missed logs (node restart, dropped subscription): re-read from the last applied block.
            since = int(self.store.get("last_seq_block", self.chain.deploy_block))
            log.warning("%s: gap in sequence %s, re-reading from block %s", self.name, gaps[:5], since)
            for ev in self.reader.read(since, head):
                if ev.seq > self.store.last_seq():
                    self._backlog[ev.seq] = ev

    # ================================================================== 2-3. authorize, map, sign

    def _process(self) -> None:
        while True:
            nxt = self.store.last_seq() + 1
            ev = self._backlog.pop(nxt, None)
            if ev is None:
                return
            try:
                auth = self.authorizer.authorize(ev)
            except Unauthorized as e:
                msg = f"seq {ev.seq} {ev.contract}.{ev.event}: refused ({e})"
                log.error("%s: %s", self.name, msg)
                self.refusals.append(msg)
                self.store.mark_processed(ev.seq, ev.block, ev.tx_hash, "refused", str(e))
                continue
            ops = self.mapper.ops_for(ev, auth)
            for i, op in enumerate(ops):
                self._sign_op(f"seq:{ev.seq}", ev.seq, i, op, attempt=0, at_block=ev.block)
            self.store.mark_processed(
                ev.seq, ev.block, ev.tx_hash, auth.kind, f"{auth.function} -> {len(ops)} op(s)"
            )

    def _submitters(self, at_block: int | str = "latest") -> list[str]:
        """Active agents' DIDs ordered by organization id, read at the block of the change so that
        every agent derives the same order whenever it processes the change."""
        mr = self.chain["MemberRegistry"]
        out = []
        for org_id in range(1, mr.functions.orgCount().call(block_identifier=at_block) + 1):
            o = mr.functions.getOrganization(org_id).call(block_identifier=at_block)
            if int(o[5]) == 1 and o[3]:
                out.append(unqualify(o[3]))
        return out

    def _trustee_keys(self) -> dict[str, str]:
        mr = self.chain["MemberRegistry"]
        out = {}
        for org_id in range(1, mr.functions.orgCount().call() + 1):
            o = mr.functions.getOrganization(org_id).call()
            if int(o[5]) == 1 and o[3]:
                out[unqualify(o[3])] = o[4]
        return out

    def _sign_op(self, origin: str, seq: int | None, index: int, op: IndyOp, attempt: int,
                 at_block: int | None = None) -> None:
        if self.store.has_origin(origin, index, attempt):
            return  # already signed before a restart: exactly once
        if at_block is None:
            at_block = self.store.block_of_origin(origin)
        submitters = self._submitters(at_block if at_block is not None else "latest")
        if not submitters:
            return
        submitter = submitters[attempt % len(submitters)]
        # seq-less (sync) requests get a seed derived from their origin string
        seed = seq if seq is not None else int.from_bytes(hashlib.sha256(origin.encode()).digest()[:6], "big")
        rid = request_id(self.chain.chain_id, self.chain["GovernanceLog"].address, seed, index, attempt)
        req = build_request(op, submitter, rid)
        msg = req.signature_input
        digest = hashlib.sha256(msg).hexdigest()
        sig = base58.b58encode(self.key.sign(msg)).decode()
        now = time.time()
        body = json.loads(req.body)
        self.store.add_pending(Pending(digest, origin, seq, index, attempt, submitter, body, op.operation,
                                       "pending", now, now), at_block=at_block)
        self.relay.post(digest, self.key.did, sig)
        log.info("%s: signed %s #%d attempt %d (%s)", self.name, origin, index, attempt, op.note)

    # ================================================================== 4-5. collect, submit, retry

    def _quorum_params(self) -> tuple[int, dict[str, str]]:
        """M and the trustee keys, re-read only when the governance log has advanced: both change
        only through sequenced governance events. Re-reading every organization on every step
        costs N calls per agent per poll, which saturated a single host at N = 50."""
        seq = int(self.chain["GovernanceLog"].functions.seq().call())
        if self._quorum_cache is None or self._quorum_cache[0] != seq:
            m = int(self.chain["LedgerConfigRegistry"].functions.indyThreshold().call())
            self._quorum_cache = (seq, m, self._trustee_keys())
        return self._quorum_cache[1], self._quorum_cache[2]

    def _collect_and_submit(self) -> None:
        pending = self.store.open_pending()
        if not pending:
            return
        m, trustees = self._quorum_params()
        for p in pending:
            sigs = self.relay.get(p.digest)
            msg = build_request(IndyOp(p.op, ""), p.submitter, int(p.body["reqId"])).signature_input
            if self.key.did not in sigs:
                # the relay lost our signature (restart, partition): post it again
                self.relay.post(p.digest, self.key.did, base58.b58encode(self.key.sign(msg)).decode())
                sigs = self.relay.get(p.digest)
            valid = {
                did: s for did, s in sigs.items()
                if did in trustees and keys.verify(did, trustees[did], msg, base58.b58decode(s))
            }
            if p.submitter in valid and len(valid) >= m and len(valid) > self._tried.get(p.digest, 0):
                rank = self._submit_rank(p.digest, valid)
                if time.time() - self._quorum_at.setdefault(p.digest, time.time()) < rank * self.cfg.submit_stagger:
                    continue  # an earlier signer in this request's order submits first
                if rank and self._applied_on_ledger(p.op):
                    self.store.close(p.digest, "done", {"observed": True})
                    self.store.close_origin(p.origin, p.op_index, "superseded")
                    log.info("%s: %s #%d already on the ledger, not resubmitted", self.name, p.origin, p.op_index)
                    continue
                if self._is_stale(p.op):
                    # a newer decision changed the same entry: never submit an outdated request
                    self.store.close(p.digest, "stale")
                    self.store.close_origin(p.origin, p.op_index, "stale")
                    log.warning("%s: %s #%d superseded by a newer decision, not submitted", self.name, p.origin, p.op_index)
                    continue
                body = dict(p.body)
                body["signatures"] = valid
                res = self.ledger.submit(body)
                self._tried[p.digest] = len(valid)
                if res.get("op") == "REPLY":
                    self.store.close(p.digest, "done", res.get("result"))
                    self.store.close_origin(p.origin, p.op_index, "superseded")
                    log.info("%s: applied %s #%d with %d signatures", self.name, p.origin, p.op_index, len(valid))
                    self._anchor()
                elif "needs" in str(res.get("reason", "")) or "signature" in str(res.get("reason", "")).lower():
                    # not enough signatures for the ledger's current rule (e.g. while M is being
                    # changed): keep the request open and resubmit when more signatures arrive
                    log.warning("%s: ledger wants more signatures for %s #%d: %s", self.name, p.origin, p.op_index, res)
                else:
                    self.store.close(p.digest, "rejected", res)
                    log.error("%s: ledger rejected %s #%d: %s", self.name, p.origin, p.op_index, res)
                continue
            if p.submitter not in valid and time.time() - p.created > self.cfg.retry_after:
                if not self.store.has_origin(p.origin, p.op_index, p.attempt + 1):
                    log.warning("%s: submitter %s silent for %s, retrying with next", self.name, p.submitter, p.origin)
                    self._sign_op(p.origin, p.seq, p.op_index, IndyOp(p.op, "retry"), p.attempt + 1)

    def _submit_rank(self, digest: str, signers: dict[str, str]) -> int:
        """Position of this agent in the request's submission order (rotated by the digest so the
        first submitter differs between requests); agents that did not sign go last."""
        order = sorted(signers, key=lambda d: hashlib.sha256(f"{digest}:{d}".encode()).digest())
        return order.index(self.key.did) if self.key.did in order else len(order)

    def _applied_on_ledger(self, op: dict) -> bool:
        """For role changes, whether the ledger already shows the requested role."""
        if op.get("type") != "1" or "role" not in op:
            return False
        try:
            cur = self.ledger.get_nym(op["dest"])
        except Exception:  # noqa: BLE001 - unknown: submit, the ledger deduplicates
            return False
        return cur is not None and (cur.get("role") or None) == (op["role"] or None)

    def _is_stale(self, op: dict) -> bool:
        """For role changes, compare the request with the role the registries prescribe now."""
        if op.get("type") != "1" or "role" not in op:
            return False
        desired = self.desired_roles()
        return op["dest"] in desired and desired[op["dest"]] != op["role"]

    # ================================================================== 6. reconciliation

    def desired_roles(self) -> dict[str, str | None]:
        """Indy roles that the registries say should be in force now."""
        mr = self.chain["MemberRegistry"]
        desired: dict[str, str | None] = {}
        for org_id in range(1, mr.functions.orgCount().call() + 1):
            o = mr.functions.getOrganization(org_id).call()
            if o[3]:
                desired[unqualify(o[3])] = "0" if int(o[5]) == 1 else None
        for i in range(mr.functions.roleCount().call()):
            k = mr.functions.roleKeys(i).call()
            r = mr.functions.getRole(k).call()
            eff = mr.functions.effectiveRole(k).call()
            desired[unqualify(r[1])] = INDY_ROLE[int(eff)]
        return desired

    def reconcile(self) -> list[str]:
        """Compare the ledger with the registries; sign a sync NYM for every role that differs.
        Only state the agent derives itself from the registries is signed, so a sync request cannot
        carry anything the DAO (or a still-running guardian freeze) has not decided."""
        self._last_reconcile = time.monotonic()
        if self.store.last_seq() < int(self.chain["GovernanceLog"].functions.seq().call()):
            # do not race ordinary processing; sync only when the agent is caught up
            self._ingest()
            self._process()
        head = self.chain.head()
        epoch = int(self.chain["GovernanceLog"].functions.seq().call(block_identifier=head))
        desired = self.desired_roles()
        current: dict[str, str | None] = {}
        mismatched = []
        for did, role in desired.items():
            cur = self.ledger.get_nym(did)
            cur_role = cur.get("role") if cur else None
            current[did] = cur_role
            if cur is None and role is None:
                continue
            if cur_role != role:
                mismatched.append(did)
                origin = f"sync:{did}:{role}:{epoch}"
                self._sign_op(origin, None, 0, nym(did, role, None, f"sync {did} -> {role}"), 0, at_block=head)
        if mismatched:
            log.info("%s: reconcile found %d mismatch(es)", self.name, len(mismatched))
        self._close_obsolete_syncs(desired, current)
        return mismatched

    def _close_obsolete_syncs(self, desired: dict[str, str | None], current: dict[str, str | None]) -> None:
        """A sync request signed while the ledger lagged (e.g. fewer than M agents running) stops
        collecting signatures once the regular change lands, because the other agents no longer see
        a mismatch. Close it when the ledger already holds its target role, or when the registries
        no longer want that role, so it neither stays open forever nor lingers as a stale request."""
        for p in self.store.open_pending():
            if not p.origin.startswith("sync:"):
                continue
            _, did, role_s, _epoch = p.origin.split(":", 3)
            target = None if role_s == "None" else role_s
            if did not in current:
                cur = self.ledger.get_nym(did)
                current[did] = cur.get("role") if cur else None
            if current[did] == target or desired.get(did) != target:
                self.store.close(p.digest, "superseded")
                log.info("%s: closed obsolete %s", self.name, p.origin)

    # ================================================================== 7. anchor

    def _anchor(self) -> None:
        if not self.cfg.anchor:
            return
        seq = self.store.last_seq()
        if seq <= int(self.store.get("anchored_seq", 0)):
            return
        raw = json.dumps({"vdrgov_anchor": {"seq": seq, "block": int(self.store.get("last_seq_block", 0)),
                                            "chain": self.chain.chain_id}})
        rid = int(time.time() * 1000)
        req = build_request(IndyOp({"type": "100", "dest": self.key.did, "raw": raw}, "anchor", governance=False),
                            self.key.did, rid)
        body = json.loads(req.body)
        body["signature"] = base58.b58encode(self.key.sign(req.signature_input)).decode()
        res = self.ledger.submit(body)
        if res.get("op") == "REPLY":
            self.store.put("anchored_seq", seq)
