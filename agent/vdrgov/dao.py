"""Client for member organizations: propose, vote, queue, execute; guardian actions.
Also used by the test harness and the evaluation scripts (E2 lifecycle measurements)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Sequence

from eth_account import Account
from eth_account.signers.local import LocalAccount
from web3 import Web3

from .chain import Chain

ANVIL_MNEMONIC = "test test test test test test test test test test test junk"


def anvil_accounts(n: int, mnemonic: str = ANVIL_MNEMONIC) -> list[LocalAccount]:
    Account.enable_unaudited_hdwallet_features()
    return [Account.from_mnemonic(mnemonic, account_path=f"m/44'/60'/0'/0/{i}") for i in range(n)]


@dataclass
class Timing:
    stages: dict[str, float] = field(default_factory=dict)
    gas: dict[str, int] = field(default_factory=dict)


class Dao:
    def __init__(self, chain: Chain, dev: bool = True):
        self.chain = chain
        self.w3 = chain.w3
        self.dev = dev  # anvil: mine blocks and move time on demand

    # ------------------------------------------------------------------ tx plumbing
    def send(self, acct: LocalAccount, fn: Any, gas: int | None = None) -> Any:
        tx = fn.build_transaction({
            "from": acct.address,
            "nonce": self.w3.eth.get_transaction_count(acct.address, "pending"),
            "chainId": self.chain.chain_id,
            **({"gas": gas} if gas else {}),
        })
        signed = acct.sign_transaction(tx)
        h = self.w3.eth.send_raw_transaction(signed.raw_transaction)
        r = self.w3.eth.wait_for_transaction_receipt(h, timeout=120)
        if r["status"] != 1:
            raise RuntimeError(f"transaction reverted: {fn.fn_name}")
        return r

    def mine(self, n: int = 1) -> None:
        if self.dev:
            self.w3.provider.make_request("anvil_mine", [hex(n)])
        else:
            target = self.chain.head() + n
            while self.chain.head() < target:
                time.sleep(0.5)

    def advance(self, seconds: int) -> None:
        if self.dev:
            self.w3.provider.make_request("evm_increaseTime", [seconds])
            self.mine(1)
        else:
            time.sleep(seconds)

    # ------------------------------------------------------------------ proposals
    def encode(self, contract: str, fn: str, args: Sequence[Any]) -> tuple[str, bytes]:
        c = self.chain[contract]
        return c.address, bytes.fromhex(c.encode_abi(fn, args=list(args))[2:])

    def propose(self, proposer: LocalAccount, actions: list[tuple[str, str, Sequence[Any]]], description: str):
        targets, datas = zip(*(self.encode(c, f, a) for c, f, a in actions))
        gov = self.chain["VDRGovernor"]
        r = self.send(proposer, gov.functions.propose(list(targets), [0] * len(targets), list(datas), description))
        pid = gov.events.ProposalCreated().process_receipt(r)[0]["args"]["proposalId"]
        return pid, list(targets), list(datas), r

    def vote(self, pid: int, voters: list[LocalAccount], support: int = 1, parallel: bool = False) -> list[Any]:
        """Cast one vote per voter. parallel=True submits all votes before waiting for receipts, as
        independent organizations would; sequential votes take one block each, so on a real chain
        more than votingPeriod voters would not fit in the voting window."""
        gov = self.chain["VDRGovernor"]
        snap = gov.functions.proposalSnapshot(pid).call()
        if self.chain.head() <= snap:
            self.mine(snap - self.chain.head() + 1)
        if not parallel:
            return [self.send(v, gov.functions.castVote(pid, support)) for v in voters]
        from concurrent.futures import ThreadPoolExecutor

        def cast(v: LocalAccount):
            # fixed gas (a vote uses ~70k): estimating each vote costs a call per voter on a busy node
            tx = gov.functions.castVote(pid, support).build_transaction({
                "from": v.address, "nonce": self.w3.eth.get_transaction_count(v.address, "pending"),
                "chainId": self.chain.chain_id, "gas": 200_000})
            return self.w3.eth.send_raw_transaction(v.sign_transaction(tx).raw_transaction)

        with ThreadPoolExecutor(max_workers=16) as ex:
            hashes = list(ex.map(cast, voters))
        rs = [self.w3.eth.wait_for_transaction_receipt(h, timeout=120) for h in hashes]
        if any(r["status"] != 1 for r in rs):
            raise RuntimeError("transaction reverted: castVote")
        return rs

    def finish_voting(self, pid: int) -> None:
        deadline = self.chain["VDRGovernor"].functions.proposalDeadline(pid).call()
        if self.chain.head() <= deadline:
            self.mine(deadline - self.chain.head() + 1)

    def queue_and_execute(self, sender: LocalAccount, targets, datas, description: str) -> tuple[Any, Any]:
        gov = self.chain["VDRGovernor"]
        dh = Web3.keccak(text=description)
        rq = self.send(sender, gov.functions.queue(targets, [0] * len(targets), datas, dh))
        pid = gov.functions.hashProposal(targets, [0] * len(targets), datas, dh).call()
        eta = gov.functions.proposalEta(pid).call()
        now = self.chain.block_timestamp(self.chain.head())
        if eta > now:
            self.advance(eta - now)
        re = self.send(sender, gov.functions.execute(targets, [0] * len(targets), datas, dh))
        return rq, re

    def pass_proposal(self, proposer: LocalAccount, voters: list[LocalAccount],
                      actions: list[tuple[str, str, Sequence[Any]]], description: str) -> tuple[int, Timing]:
        t = Timing()
        t0 = time.perf_counter()
        pid, targets, datas, rp = self.propose(proposer, actions, description)
        t.stages["propose"] = time.perf_counter() - t0
        t.gas["propose"] = rp["gasUsed"]
        t0 = time.perf_counter()
        rv = self.vote(pid, voters)
        t.stages["vote"] = time.perf_counter() - t0
        t.gas["vote"] = sum(r["gasUsed"] for r in rv)
        self.finish_voting(pid)
        t0 = time.perf_counter()
        rq, re = self.queue_and_execute(proposer, targets, datas, description)
        t.stages["queue+execute"] = time.perf_counter() - t0
        t.gas["queue"] = rq["gasUsed"]
        t.gas["execute"] = re["gasUsed"]
        t.stages["executed_at"] = time.time()
        return pid, t

    # ------------------------------------------------------------------ guardian
    def guardian_action(self, members: list[LocalAccount], contract: str, fn: str, args: Sequence[Any]) -> Any:
        g = self.chain["GuardianModule"]
        target, data = self.encode(contract, fn, args)
        r = self.send(members[0], g.functions.propose(target, data))
        aid = g.events.ActionProposed().process_receipt(r)[0]["args"]["actionId"]
        for m in members[1:]:
            self.send(m, g.functions.approve(aid))
        return self.send(members[0], g.functions.execute(aid))
