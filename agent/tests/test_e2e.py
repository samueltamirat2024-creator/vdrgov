"""End-to-end tests of the Indy enforcement path (WP2), reconciliation (WP5) and verifier (WP4).

Each test deploys a fresh VDRGov instance with 5 member organizations (M = 4) on anvil."""

from __future__ import annotations

import time

import json

import base58
import pytest
from web3 import Web3

from vdrgov.authorization import Unauthorized
from vdrgov.events import GovernanceEvent
from vdrgov.keys import IndyKey
from vdrgov.mapping import build_request, nym
from vdrgov.store import Store
from vdrgov.verifier import GovernanceVerifier, anchor_of

ENDORSER = IndyKey.deterministic("endorser-1")
ENDORSER_DID = f"did:indy:vdrgov:{ENDORSER.did}"


def grant_endorser(tb, desc="grant endorser"):
    return tb.dao.pass_proposal(
        tb.admins[0], tb.admins[:4],
        [("MemberRegistry", "grantRole", [ENDORSER_DID, ENDORSER.verkey, 3, 1])], desc,
    )


# --------------------------------------------------------------------------- core path


def test_dao_decision_becomes_indy_role(tb):
    grant_endorser(tb)
    assert tb.ledger.role_of(ENDORSER.did) is None
    tb.run()
    assert tb.ledger.role_of(ENDORSER.did) == "101"
    txn = [t for t in tb.ledger.txns if t["operation"].get("dest") == ENDORSER.did][0]
    assert len(txn["signers"]) >= tb.cfg["indyThreshold"]


def test_fewer_than_m_agents_cannot_change_ledger(tb):
    grant_endorser(tb)
    tb.run(which=[0, 1, 2])  # 3 of 5 agents, M = 4
    assert tb.ledger.role_of(ENDORSER.did) is None
    tb.run(which=[3])
    tb.run(which=[0])
    assert tb.ledger.role_of(ENDORSER.did) == "101"


def test_colluding_minority_is_rejected_by_ledger(tb):
    attacker = IndyKey.deterministic("attacker")
    keys = [IndyKey.from_seed(bytes.fromhex(a["seed"])) for a in tb.agents_cfg[:3]]
    req = build_request(nym(attacker.did, "2", attacker.verkey), keys[0].did, 77)
    body = json.loads(req.body)
    body["signatures"] = {k.did: base58.b58encode(k.sign(req.signature_input)).decode() for k in keys}
    res = tb.ledger.submit(body)
    assert res["op"] == "REJECT"
    assert tb.ledger.role_of(attacker.did) is None


def test_agent_refuses_event_without_executed_proposal(tb):
    _pid, timing = grant_endorser(tb)
    # A forged log claiming a role grant, attached to a transaction that executed nothing.
    vote_tx = tb.dao.send(tb.admins[0], tb.chain["MemberRegistry"].functions.getVotes(tb.admins[0].address))
    fake = GovernanceEvent(
        seq=999, contract="MemberRegistry", event="RoleGranted",
        args={"seq": 999, "did": "did:indy:vdrgov:Evil", "role": 2}, block=vote_tx["blockNumber"],
        tx_hash=vote_tx["transactionHash"].hex(), log_index=0, address=tb.chain["MemberRegistry"].address,
    )
    with pytest.raises(Unauthorized):
        tb.agents[0].authorizer.authorize(fake)


def test_every_change_is_applied_exactly_once_after_restart(tb, tmp_path):
    db = str(tmp_path / "agent0.sqlite")
    tb.agents[0] = tb.make_agent(0, Store(db))
    grant_endorser(tb)
    tb.agents[0].step()  # signs, then "crashes"
    tb.agents[0] = tb.make_agent(0, Store(db))  # restart from disk
    tb.run(rounds=4)
    writes = [t for t in tb.ledger.txns if t["operation"]["type"] == "1" and t["operation"]["dest"] == ENDORSER.did]
    assert len(writes) == 1
    assert tb.agents[0].store.counts().get("done", 0) + tb.agents[0].store.counts().get("superseded", 0) >= 1


def test_missed_events_are_recovered(tb):
    grant_endorser(tb, "grant 1")
    first_block = tb.chain.head()
    other = IndyKey.deterministic("steward-1")
    tb.dao.pass_proposal(tb.admins[0], tb.admins[:4],
                         [("MemberRegistry", "grantRole", [f"did:indy:x:{other.did}", other.verkey, 2, 2])], "grant 2")
    # agent 4 "loses" the logs of the first proposal
    tb.agents[4].store.put("scanned_block", first_block)
    tb.agents[4].step()
    assert [s for s, *_ in tb.agents[4].store.processed()][-2:] == [tb.chain.genesis_seq + 1, tb.chain.genesis_seq + 2]
    tb.run()
    assert tb.ledger.role_of(ENDORSER.did) == "101"
    assert tb.ledger.role_of(other.did) == "2"


def test_sync_signed_during_outage_is_closed_after_change_lands(tb):
    # Fewer than M agents (3 of 5, M = 4): the change stalls and reconciliation signs a sync request.
    grant_endorser(tb)
    tb.run(which=[0, 1, 2])
    for i in (0, 1, 2):
        tb.agents[i].reconcile()
    assert tb.ledger.role_of(ENDORSER.did) is None

    def open_syncs(i):
        return [p for p in tb.agents[i].store.open_pending() if p.origin.startswith("sync:")]

    assert len(open_syncs(0)) == 1
    tb.agents[0].reconcile()  # still needed: kept open, not signed twice
    assert len(open_syncs(0)) == 1

    # Quorum returns: the regular change lands once; the sync request never reaches M signatures.
    tb.run()
    assert tb.ledger.role_of(ENDORSER.did) == "101"
    writes = [t for t in tb.ledger.txns if t["operation"]["type"] == "1" and t["operation"]["dest"] == ENDORSER.did]
    assert len(writes) == 1
    assert len(open_syncs(0)) == 1

    for i in (0, 1, 2):
        tb.agents[i].reconcile()
        assert open_syncs(i) == [], f"agent {i} kept an obsolete sync request open"
    assert tb.agents[0].store.counts().get("superseded", 0) >= 1


def test_silent_submitter_is_replaced(tb):
    for a in tb.agents:
        a.cfg.retry_after = 0
    grant_endorser(tb)
    tb.run(which=[1, 2, 3, 4], rounds=4)  # org1's agent (designated submitter) is offline
    assert tb.ledger.role_of(ENDORSER.did) == "101"
    txn = [t for t in tb.ledger.txns if t["operation"].get("dest") == ENDORSER.did][0]
    assert txn["identifier"] == tb.agents_cfg[1]["indyDid"]


# --------------------------------------------------------------------------- operation classes


def test_admission_makes_new_agent_a_trustee(tb):
    new = IndyKey.deterministic("org6-agent")
    acct = tb.dao.w3.eth.account.create()
    tb.dao.pass_proposal(tb.admins[0], tb.admins[:4], [(
        "MemberRegistry", "admitOrganization", ["did:indy:vdrgov:org6", acct.address, acct.address, new.did, new.verkey]
    )], "admit org6")
    tb.run()
    assert tb.ledger.role_of(new.did) == "0"


def test_threshold_change_updates_auth_rules(tb):
    tb.dao.pass_proposal(tb.admins[0], tb.admins[:4], [("LedgerConfigRegistry", "setIndyThreshold", [5])], "M=5")
    tb.run()
    assert tb.ledger.rules[("1", "ADD", "role", "", "101")]["sig_count"] == 5
    grant_endorser(tb)
    tb.run(which=[0, 1, 2, 3])
    assert tb.ledger.role_of(ENDORSER.did) is None  # now needs all 5
    tb.run()
    assert tb.ledger.role_of(ENDORSER.did) == "101"


def test_dao_auth_rule(tb):
    tb.dao.pass_proposal(tb.admins[0], tb.admins[:4], [
        ("AuthRuleRegistry", "setRule", ["101", "ADD", "*", "", "*", 3, 1, False])
    ], "schemas need one endorser")
    tb.run()
    c = tb.ledger.rules[("101", "ADD", "*", "", "*")]
    assert c["role"] == "101" and c["sig_count"] == 1


def test_validator_node_added(tb):
    node = IndyKey.deterministic("node-5")
    tb.dao.pass_proposal(tb.admins[0], tb.admins[:4], [
        ("MemberRegistry", "addNode", [1, ("Node5", node.verkey, "10.0.0.5", 9701, "10.0.0.5", 9702, "bls", "pop")])
    ], "add node 5")
    tb.run()
    assert tb.ledger.nodes[node.verkey]["services"] == ["VALIDATOR"]


# --------------------------------------------------------------------------- emergency path


def test_guardian_freeze_then_lapse(tb):
    grant_endorser(tb)
    tb.run()
    now = tb.chain.block_timestamp(tb.chain.head())
    h = Web3.keccak(text=ENDORSER_DID)
    tb.dao.guardian_action(tb.guardians[:3], "MemberRegistry", "freezeDid", [h, now + 3600])
    tb.run()
    assert tb.ledger.role_of(ENDORSER.did) is None
    tb.dao.advance(3601)
    for a in tb.agents:
        a.reconcile()
    tb.run()
    assert tb.ledger.role_of(ENDORSER.did) == "101", "freeze must lapse unless the DAO confirms it"


# --------------------------------------------------------------------------- verifier (WP4)


def test_issuance_time_verification(tb):
    issuer = "did:indy:vdrgov:Issuer1"
    schema = "Issuer1:2:degree:1.0"
    tb.dao.pass_proposal(tb.admins[0], tb.admins[:4], [
        ("TrustRegistry", "approveSchema", [schema]),
        ("TrustRegistry", "accreditIssuer", [issuer, 1, []]),
    ], "accredit issuer")
    tb.dao.advance(10)
    t_ok = tb.chain.block_timestamp(tb.chain.head())
    tb.dao.advance(10)
    tb.dao.guardian_action(tb.guardians[:3], "TrustRegistry", "freezeIssuer",
                           [Web3.keccak(text=issuer), tb.chain.block_timestamp(tb.chain.head()) + 3600])
    tb.dao.advance(10)
    t_frozen = tb.chain.block_timestamp(tb.chain.head())

    v = GovernanceVerifier(tb.chain)
    vc = {"issuer": {"id": issuer}, "credentialSchema": {"id": schema},
          "validFrom": __import__("datetime").datetime.fromtimestamp(t_ok, __import__("datetime").timezone.utc).isoformat()}
    r1 = v.check_credential(vc)
    assert r1.valid_at_issuance and not r1.valid_now  # frozen now
    r2 = v.check(issuer, schema, t_frozen)
    assert not r2.valid_at_issuance and r2.frozen_until_at_issuance > t_frozen

    tb.dao.advance(3700)  # freeze lapses
    assert v.check(issuer, schema, t_ok).verdict == "valid"
    tb.dao.pass_proposal(tb.admins[0], tb.admins[:4], [
        ("TrustRegistry", "setIssuerStatus", [Web3.keccak(text=issuer), 3])], "revoke issuer")
    assert v.check(issuer, schema, t_ok).verdict == "valid-at-issuance-only"


def test_agents_anchor_progress_on_indy(tb):
    grant_endorser(tb)
    tb.run()
    anchored = [anchor_of(tb.ledger, a["indyDid"]) for a in tb.agents_cfg]
    assert any(x and x["seq"] >= tb.chain.genesis_seq + 1 for x in anchored)


def test_late_submitter_does_not_replay_outdated_request(tb):
    for a in tb.agents:
        a.cfg.retry_after = 0
    grant_endorser(tb)
    tb.run(which=[1, 2, 3, 4], rounds=4)  # org1 (submitter of attempt 0) is away; attempt 1 applies
    assert tb.ledger.role_of(ENDORSER.did) == "101"
    tb.dao.pass_proposal(tb.admins[0], tb.admins[:4], [("MemberRegistry", "revokeRole", [ENDORSER_DID])], "revoke")
    tb.run(which=[1, 2, 3, 4], rounds=4)
    assert tb.ledger.role_of(ENDORSER.did) is None
    tb.run(rounds=4)  # org1 returns with the old grant (attempt 0) still pending
    assert tb.ledger.role_of(ENDORSER.did) is None, "an outdated grant must not undo the revocation"


def test_single_trustee_cannot_change_any_role(tb):
    victim = tb.agents_cfg[1]["indyDid"]
    k = IndyKey.from_seed(bytes.fromhex(tb.agents_cfg[0]["seed"]))
    for role in (None, "2", "101", "201"):
        req = build_request(nym(victim, role), k.did, 9000 + (int(role) if role else 0))
        body = json.loads(req.body)
        body["signatures"] = {k.did: base58.b58encode(k.sign(req.signature_input)).decode()}
        assert tb.ledger.submit(body)["op"] == "REJECT"
    assert tb.ledger.role_of(victim) == "0"


def test_staggered_submission_one_copy_per_change(tb):
    """With a submission stagger only the first signer in the request's order submits; the others
    find the change on the ledger and close their copy instead of resubmitting it."""
    tb.agents = [tb.make_agent(i, submit_stagger=1.0) for i in range(len(tb.agents))]
    def nyms():
        return sum(t["operation"]["type"] == "1" for t in tb.ledger.txns)

    n0 = nyms()
    grant_endorser(tb, "staggered grant")
    tb.run()
    assert tb.ledger.role_of(ENDORSER.did) == "101"
    assert nyms() == n0 + 1, "exactly one NYM write for the decision"
    time.sleep(len(tb.agents) * 1.0)
    tb.run()
    assert nyms() == n0 + 1, "later signers must not write again"
    assert all(not a.store.open_pending() for a in tb.agents)
