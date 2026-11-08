"""Unit tests that need no chain: request determinism, simulator rules, relay, gap detection."""

from __future__ import annotations

import json

import base58

from vdrgov.events import find_gaps
from vdrgov.keys import IndyKey, verify
from vdrgov.ledger import SimulatedIndyLedger
from vdrgov.mapping import GOVERNANCE_RULES, build_request, nym, request_id
from vdrgov.relay import HttpRelay, serve_relay

TRUSTEES = [IndyKey.deterministic(f"t{i}") for i in range(4)]
LOG = "0x5FbDB2315678afecb367f032d93F642f64180aa3"


def signed(op, signers, rid=1, identifier=None):
    req = build_request(op, identifier or signers[0].did, rid)
    body = json.loads(req.body)
    body["signatures"] = {k.did: base58.b58encode(k.sign(req.signature_input)).decode() for k in signers}
    return body


def test_requests_are_byte_identical_across_agents():
    op = nym("did:indy:x:ABC", "101", "VK")
    rid = request_id(31337, LOG, 12, 0, 0)
    a = build_request(op, TRUSTEES[0].did, rid).signature_input
    b = build_request(nym("did:indy:x:ABC", "101", "VK"), TRUSTEES[0].did, rid).signature_input
    assert a == b
    assert request_id(31337, LOG, 12, 0, 1) != rid


def test_signature_roundtrip():
    k = TRUSTEES[0]
    assert verify(k.did, k.verkey, b"m", k.sign(b"m"))
    assert not verify(k.did, k.verkey, b"m2", k.sign(b"m"))


def test_simulator_enforces_threshold_and_replay():
    led = SimulatedIndyLedger({k.did: k.verkey for k in TRUSTEES}, threshold=3)
    target = IndyKey.deterministic("e")
    op = nym(target.did, "101", target.verkey)
    assert led.submit(signed(op, TRUSTEES[:2], rid=5))["op"] == "REJECT"
    ok = signed(op, TRUSTEES[:3], rid=6)
    assert led.submit(ok)["op"] == "REPLY"
    assert led.submit(ok)["op"] == "REPLY"  # replay returns the same reply, no second write
    assert len(led.txns) == 1
    assert led.role_of(target.did) == "101"


def test_simulator_rejects_forged_signature():
    led = SimulatedIndyLedger({k.did: k.verkey for k in TRUSTEES}, threshold=1)
    body = signed(nym("Zzz", "2"), TRUSTEES[:1])
    body["operation"]["role"] = "0"  # tamper after signing
    assert led.submit(body)["op"] == "REJECT"


def test_identifier_signature_required():
    led = SimulatedIndyLedger({k.did: k.verkey for k in TRUSTEES}, threshold=2)
    body = signed(nym("Zzz", "2"), TRUSTEES[1:3], identifier=TRUSTEES[0].did)
    assert led.submit(body)["op"] == "REJECT"


def test_governance_rules_cover_core_types():
    types = {t for t, *_ in GOVERNANCE_RULES}
    assert {"1", "0", "109", "111", "120", "4"} <= types


def test_find_gaps():
    assert find_gaps([7, 9, 10], after=6) == [8]
    assert find_gaps([], after=3) == []


def test_http_relay_roundtrip():
    server = serve_relay("127.0.0.1", 0)
    try:
        r = HttpRelay(f"http://127.0.0.1:{server.server_address[1]}")
        r.post("abc", "DID1", "SIG1")
        r.post("abc", "DID2", "SIG2")
        assert r.get("abc") == {"DID1": "SIG1", "DID2": "SIG2"}
        assert r.get("none") == {}
    finally:
        server.shutdown()
