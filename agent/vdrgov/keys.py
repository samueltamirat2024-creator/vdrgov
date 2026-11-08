"""Indy key handling: ed25519 signing keys, DIDs and verkeys (base58), as used by indy-node."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import base58
import nacl.exceptions
import nacl.signing


@dataclass(frozen=True)
class IndyKey:
    seed: bytes
    did: str
    verkey: str

    @classmethod
    def from_seed(cls, seed: bytes | str) -> "IndyKey":
        if isinstance(seed, str):
            seed = seed.encode()
        if len(seed) != 32:
            raise ValueError("Indy seeds are 32 bytes")
        vk = nacl.signing.SigningKey(seed).verify_key.encode()
        return cls(seed=seed, did=base58.b58encode(vk[:16]).decode(), verkey=base58.b58encode(vk).decode())

    @classmethod
    def deterministic(cls, label: str) -> "IndyKey":
        """Test helper: a stable key derived from a label."""
        return cls.from_seed(hashlib.sha256(label.encode()).digest())

    def sign(self, message: bytes) -> bytes:
        return nacl.signing.SigningKey(self.seed).sign(message).signature


def full_verkey(did: str, verkey: str) -> bytes:
    """Expand an abbreviated verkey (~...) against its DID; return raw 32 bytes."""
    if verkey.startswith("~"):
        return base58.b58decode(did) + base58.b58decode(verkey[1:])
    return base58.b58decode(verkey)


def verify(did: str, verkey: str, message: bytes, signature: bytes) -> bool:
    try:
        nacl.signing.VerifyKey(full_verkey(did, verkey)).verify(message, signature)
        return True
    except (nacl.exceptions.BadSignatureError, ValueError):
        return False
