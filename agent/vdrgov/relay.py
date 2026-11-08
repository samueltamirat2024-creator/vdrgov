"""Signature exchange between Governance Agents.

The relay is untrusted: it only stores (request digest -> {signer DID: signature}). Agents never
sign bytes they received from the relay; each agent derives the request itself and only reads
other agents' signatures, which the agent verifies before submitting, and the ledger verifies again.
"""

from __future__ import annotations

import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Protocol


class SignatureRelay(Protocol):
    def post(self, digest: str, did: str, signature: str) -> None: ...

    def get(self, digest: str) -> dict[str, str]: ...


class InMemoryRelay:
    def __init__(self) -> None:
        self._store: dict[str, dict[str, str]] = {}
        self._lock = threading.Lock()
        self.dropped: set[str] = set()  # fault injection: DIDs whose posts are lost

    def post(self, digest: str, did: str, signature: str) -> None:
        if did in self.dropped:
            return
        with self._lock:
            self._store.setdefault(digest, {})[did] = signature

    def get(self, digest: str) -> dict[str, str]:
        with self._lock:
            return dict(self._store.get(digest, {}))


class _Handler(BaseHTTPRequestHandler):
    relay: InMemoryRelay

    def log_message(self, *args):  # quiet
        pass

    def _send(self, code: int, payload: object) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        parts = self.path.strip("/").split("/")
        if len(parts) == 2 and parts[0] == "sig":
            return self._send(200, self.relay.get(parts[1]))
        return self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        if self.path.rstrip("/") != "/sig":
            return self._send(404, {"error": "not found"})
        n = int(self.headers.get("Content-Length", "0"))
        if n > 4096:
            return self._send(413, {"error": "too large"})
        try:
            d = json.loads(self.rfile.read(n))
            self.relay.post(str(d["digest"]), str(d["did"]), str(d["signature"]))
        except (ValueError, KeyError):
            return self._send(400, {"error": "bad request"})
        return self._send(200, {"ok": True})


def serve_relay(host: str = "0.0.0.0", port: int = 8710) -> ThreadingHTTPServer:
    handler = type("RelayHandler", (_Handler,), {"relay": InMemoryRelay()})
    server = ThreadingHTTPServer((host, port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class HttpRelay:
    def __init__(self, base_url: str, timeout: float = 5.0):
        self.base = base_url.rstrip("/")
        self.timeout = timeout

    def post(self, digest: str, did: str, signature: str) -> None:
        data = json.dumps({"digest": digest, "did": did, "signature": signature}).encode()
        req = urllib.request.Request(f"{self.base}/sig", data=data, headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=self.timeout).read()

    def get(self, digest: str) -> dict[str, str]:
        with urllib.request.urlopen(f"{self.base}/sig/{digest}", timeout=self.timeout) as r:
            return json.loads(r.read())
