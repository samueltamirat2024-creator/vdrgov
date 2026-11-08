"""Collection of sequenced governance events, with gap detection (WP5)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from web3 import Web3

from .chain import SEQUENCED, Chain


@dataclass(frozen=True, order=True)
class GovernanceEvent:
    seq: int
    contract: str = field(compare=False)
    event: str = field(compare=False)
    args: dict[str, Any] = field(compare=False)
    block: int = field(compare=False)
    tx_hash: str = field(compare=False)
    log_index: int = field(compare=False)
    address: str = field(compare=False)


class EventReader:
    """Reads every governance event (those with a `seq` argument) from the registries."""

    def __init__(self, chain: Chain, batch_blocks: int = 2_000):
        self.chain = chain
        self.batch = batch_blocks
        self._topics: dict[bytes, tuple[str, Any]] = {}
        for name in SEQUENCED:
            c = chain[name]
            for item in c.abi:
                if item.get("type") != "event":
                    continue
                if not item["inputs"] or item["inputs"][0]["name"] != "seq":
                    continue
                sig = f"{item['name']}({','.join(_canonical(i) for i in item['inputs'])})"
                topic = Web3.keccak(text=sig)
                self._topics[bytes(topic)] = (name, getattr(c.events, item["name"]))

    def read(self, from_block: int, to_block: int) -> list[GovernanceEvent]:
        out: list[GovernanceEvent] = []
        addresses = [self.chain[n].address for n in SEQUENCED]
        start = from_block
        while start <= to_block:
            end = min(start + self.batch - 1, to_block)
            logs = self.chain.w3.eth.get_logs({"address": addresses, "fromBlock": start, "toBlock": end})
            for lg in logs:
                ev = self.decode(lg)
                if ev is not None:
                    out.append(ev)
            start = end + 1
        out.sort()
        return out

    def decode(self, lg: Any) -> GovernanceEvent | None:
        if not lg["topics"]:
            return None
        hit = self._topics.get(bytes(lg["topics"][0]))
        if hit is None:
            return None
        if Web3.to_checksum_address(lg["address"]) != self.chain[hit[0]].address:
            return None
        name, ev = hit
        decoded = ev().process_log(lg)
        args = dict(decoded["args"])
        if int(args["seq"]) == 0:  # constructor-time records carry no sequence number
            return None
        return GovernanceEvent(
            seq=int(args["seq"]),
            contract=name,
            event=decoded["event"],
            args=args,
            block=int(lg["blockNumber"]),
            tx_hash=_hex(lg["transactionHash"]),
            log_index=int(lg["logIndex"]),
            address=Web3.to_checksum_address(lg["address"]),
        )

    def decode_receipt(self, receipt: Any) -> list[GovernanceEvent]:
        return sorted((e for e in (self.decode(lg) for lg in receipt["logs"]) if e), key=lambda e: e.log_index)


def find_gaps(seqs: Iterable[int], after: int) -> list[int]:
    """Sequence numbers missing between `after` and the highest seen."""
    s = sorted(set(seqs))
    if not s:
        return []
    have = set(s)
    return [n for n in range(after + 1, s[-1] + 1) if n not in have]


def _canonical(inp: dict[str, Any]) -> str:
    t = inp["type"]
    if t.startswith("tuple"):
        inner = ",".join(_canonical(c) for c in inp["components"])
        return f"({inner}){t[5:]}"
    return t


def _hex(h: Any) -> str:
    x = h.hex() if hasattr(h, "hex") else str(h)
    return x if x.startswith("0x") else "0x" + x
