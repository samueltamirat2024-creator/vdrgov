# VDRGov

DAO-based governance of Verifiable Data Registries. Reference implementation for Paper 3
(PhD, Addis Ababa University), following the implementation plan of 8 November 2026.

This repository holds the core codebase of the plan: WP1 (governance contracts), WP2 (Hyperledger
Indy enforcement through Governance Agents), WP4 (governance-aware verification) and WP5
(reconciliation and failure handling). WP3 (EVM-native VDR) and the TLA+ model are extension
work and are not included yet.

## Layout

| Path | Content | Plan |
| --- | --- | --- |
| `contracts/src/governance/VDRGovernor.sol` | OpenZeppelin Governor with per-class thresholds, built-in timelock and on-chain proposal storage | WP1 |
| `contracts/src/governance/ThresholdPolicy.sol` | Operation classes, quorum, approval rule and delay per class | WP1 |
| `contracts/src/governance/GuardianModule.sol` | k-of-n emergency committee, freeze-only, rotated by the DAO | WP1 |
| `contracts/src/registries/MemberRegistry.sol` | Organizations, agents, validator nodes, DID roles; one-organization-one-vote source (IVotes) | WP1 |
| `contracts/src/registries/AuthRuleRegistry.sol` | Typed authorization rules (maps to Indy AUTH_RULE) | WP1 |
| `contracts/src/registries/TrustRegistry.sol` | Accredited issuers and approved schemas, block-indexed history | WP1, WP4 |
| `contracts/src/registries/LedgerConfigRegistry.sol` | Indy threshold M, pool config, TAA, upgrades | WP1 |
| `contracts/src/common/GovernanceLog.sol` | Global gap-free sequence number for every governance change | WP5 |
| `contracts/script/` | Deployment from a JSON configuration (generator role of IChainGov) | WP1 |
| `agent/vdrgov/agent.py` | Governance Agent | WP2, WP5 |
| `agent/vdrgov/authorization.py` | Finds the executed proposal or guardian action behind each event | WP2 |
| `agent/vdrgov/mapping.py` | Deterministic calldata to Indy request mapping | WP2 |
| `agent/vdrgov/ledger.py` | indy-vdr pool client and an Indy ledger simulator for tests | WP2 |
| `agent/vdrgov/relay.py` | Untrusted signature relay (HTTP and in-memory) | WP2 |
| `agent/vdrgov/verifier.py` | Issuance-time and current-time trust checks for credentials | WP4 |
| `agent/vdrgov/store.py` | Persistent agent state for exactly-once application | WP5 |
| `agent/vdrgov/dao.py`, `testbed.py`, `cli.py` | Member client, testbed generation and deployment, command line | tooling |
| `testbed/` | Docker testbed: 4 Besu QBFT validators, 4 Indy nodes, relay, N agents (`up.sh N`) | test environment |
| `bench/` | Evaluation harness (E2 gas, E3 live latency, E6 scale sweep) and results | E1 to E8 |

## Design properties and where they are enforced

| Property | Mechanism | Tested by |
| --- | --- | --- |
| No rule change without an executed proposal | Registries accept writes only from the Governor; agents build Indy requests from the executed proposal's stored calldata, never from the event alone | `test_registriesRejectDirectWrites`, `test_agent_refuses_event_without_executed_proposal` |
| Fewer than M agents cannot change ledger rules | Indy AUTH_RULE sig_count = M for every governance transaction type; each agent holds one trustee key | `test_fewer_than_m_agents_cannot_change_ledger`, `test_colluding_minority_is_rejected_by_ledger` |
| One organization, one vote, no transfer | MemberRegistry implements IVotes with one checkpointed unit per active organization; delegation reverts | `test_votesAreNotTransferable`, `test_suspendedOrganizationLosesVote` |
| A newly admitted member cannot vote on open proposals | Votes are read at the proposal snapshot block | `test_lateMemberHasNoVoteOnOpenProposal` |
| Thresholds per operation class, fixed at proposal time | ThresholdPolicy classifies by (target, selector); the Governor snapshots the parameters; mixed proposals take the strictest class | `test_authRuleNeedsTwoThirdsOfMembers`, `test_mixedProposalTakesStrictestClass`, `test_policyChangeDoesNotAffectOpenProposal` |
| Timelock cannot be skipped | Governor requires queueing and checks the class delay at execution | `test_timelockCannotBeSkipped` |
| Emergency path only suspends, for a bounded time | Guardian can call only freeze functions; freezes carry an expiry of at most 72 hours and lapse unless the DAO confirms | `test_guardianCannotGrant`, `test_guardianCannotExceedBound`, `test_guardianFreezeWithinBoundAndExpiry`, `test_guardian_freeze_then_lapse` |
| Verifier checks governance state at issuance | TrustRegistry keeps block-indexed status; verifier maps issuance time to a block | `test_historicalIssuerAuthorization`, `test_issuance_time_verification` |
| Missed events and agent crashes do not lose or repeat changes | Global sequence numbers, gap re-read, SQLite state, deterministic request ids, ledger replay protection | `test_missed_events_are_recovered`, `test_every_change_is_applied_exactly_once_after_restart` |
| No dependence on one submitter | Deterministic submitter order with retry to the next agent | `test_silent_submitter_is_replaced` |

## Quick start (development)

Requirements: Foundry (forge, anvil), solc 0.8.24, Python 3.10 or later.

```bash
git clone --recursive <repo>     # or, from the zip: git submodule update --init --recursive
cd contracts && forge build && forge test          # 29 contract tests
cd ../agent && pip install -e ".[test]" && pytest   # 26 agent tests (anvil + Indy simulator)
python ../bench/e2_lifecycle.py --orgs 5            # E2 gas per operation class
```

Foundry downloads solc 0.8.24 on first build (`solc_version` in `foundry.toml`).

## Full testbed (Besu and Indy in Docker)

```bash
pip install -e agent
./testbed/up.sh 5
```

The script generates keys and configuration, starts a 4-validator QBFT network, deploys the
contracts, starts a 4-node Indy pool whose domain genesis makes each member agent a TRUSTEE,
sets the governance AUTH_RULEs to M agent signatures, removes the default test trustee and
starts the relay and five agents. Keys in `testbed/local` are development keys in plain text.
To start again from scratch: `./testbed/down.sh && rm -rf testbed/local && ./testbed/up.sh 5`.
`up.sh N` generates one agent service per organization into `testbed/docker/agents.yml`, and
`testbed/docker/.env` lists both compose files, so plain `docker compose` commands see all agents.
`./testbed/up.sh N K` starts K Indy nodes (default 4); `AGENT_POLL` sets the agent poll interval.
`python bench/e6_scale.py --orgs 4 7 10 13 25 50 --indy-nodes 4` rebuilds the testbed for each
(N, K) and runs E3 on it.

## Results so far

Run `python bench/run_all.py --out bench/results` (anvil and the Indy simulator; about 30 minutes).

- Tests: 29 contract tests, 26 agent tests (18 end-to-end).
- E1 deployment: 15.9M + 0.35M per founding member gas (17.7M for 5 members, 51.0M for 100).
- E2 lifecycle with 5 members: 0.76M to 1.47M gas per decision; about 70k gas per vote.
- E2s: with 100 members a decision costs 5.4M gas, 4.4M of it in 67 votes.
- AG: agent signing step 90 ms (5 agents) to 483 ms (50 agents) on a local node; about 6 RPC calls per member.
- E5: verifier check on a 30k-block chain: 35 ms median uncached, 15 ms cached (local node).
- E8: ten fault scenarios (crash, lost events, forged request, invalid signatures, silent or late
  submitter, partitions, freeze expiry) behave as the correctness theorems predict.
- Slither: no high-severity findings; remaining medium and low findings are documented in the paper.

Testbed results (Docker on one 5-vCPU Xeon host: 4 Besu 26.11.0 QBFT validators with 2 s blocks,
4-node indy-node 1.13.2 pool, voting period 10 blocks, no timelock; commit 55cf765):

- Bootstrap: all 38 governance AUTH_RULE keys accepted by indy-node 1.13.2. Validation found that
  LEDGERS_FREEZE is authorized as `9--EDIT--*--*--*` (default 3 Trustees), not `9--ADD`.
- M-1/M probe (`bench/e8_live_threshold.py`, `e8_live_threshold.csv`, M = 4): NYM role grant,
  AUTH_RULE, POOL_CONFIG and LEDGERS_FREEZE signed by 3 agents are rejected by the pool, by 4
  accepted.
- E3 (`bench/e3_live.py`, `e3_live_5orgs.csv`, 5 runs, ROLES grant of ENDORSER, N = 5, M = 4,
  commit 8fb46cb): governance on Besu median 28.9 s (propose 1.0 s, four votes 12.0 s, rest of
  voting period 12.2 s, queue and execute 3.9 s); enforcement on Indy after execution median 3.1 s
  (2.6 to 3.7 s); end to end median 32.0 s; 5 agent signatures per write. (Before staggered
  submission: 2.1 s, commit 55cf765, but duplicate submitters blocked for ~30 s.)
- Fewer than M agents (`e3_minority.csv`): with org4 and org5 stopped the executed proposal did not
  reach Indy within 120 s; 3.2 s after they were restarted it was applied once, with 4 signatures.
- E3, emergency path (`bench/e3_freeze.py`, `e3_freeze_5orgs.csv`, 5 runs, N = 5, guardians 3 of
  5, 60 s freeze): guardian propose, two approvals and execute on Besu median 6.9 s; freeze
  executed to role removed on Indy median 3.3 s (2.7 to 3.3 s); after expiry the role is restored
  by reconciliation, median 27.9 s (bounded by the 60 s reconciliation interval).
- E4 (`bench/e4_overhead.py`, `e4_overhead.csv`): the same pool before VDRGov takes it over
  (default trustee, default rules, no agents) and with VDRGov running; the writer is an ENDORSER.
  Sequential writes (100 each): NYM 3010 ms vs 3012 ms median, SCHEMA 3011 ms vs 3011 ms, set by
  indy-node's 3 s batch interval. Throughput with 100 requests in flight (1500 writes): NYM 31.4 vs
  30.8 tx/s, SCHEMA 29.8 vs 28.9 tx/s. With 300 in flight: NYM 81.5 vs 70.1 tx/s, SCHEMA 72.1 vs
  64.5 tx/s; at that load the five idle agents share the host's 5 vCPUs with the pool and the load
  generator. VDRGov adds no step to these writes.
- E6 (`bench/e6_scale.py`, `e6_scale.csv`, runs in `e6/`; fresh testbed per N, 5 runs each, all
  30 applied with >= M signatures; commit 03bec52, votes submitted in parallel):

  | N | M | enforcement median (range) | governance median | gas, all votes | testbed up |
  | --- | --- | --- | --- | --- | --- |
  | 4 | 3 | 3.12 s (2.61 to 3.17) | 29.4 s | 0.21M | 293 s |
  | 7 | 5 | 3.63 s (2.61 to 3.66) | 28.9 s | 0.34M | 269 s |
  | 10 | 7 | 3.67 s (3.65 to 4.78) | 29.2 s | 0.47M | 281 s |
  | 13 | 9 | 4.68 s (4.17 to 5.74) | 29.3 s | 0.61M | 293 s |
  | 25 | 17 | 8.41 s (6.30 to 14.71) | 29.2 s | 1.13M | 339 s |
  | 50 | 34 | 25.77 s (23.27 to 28.49) | 29.5 s | 2.24M | 434 s |

  Vote gas grows linearly (66k to 71k per voter). From N = 25 all agents, validators and Indy
  nodes compete for the single host's 5 vCPUs; N = 100 could not be measured on it (load average
  above 50, Besu RPC errors, agents needed minutes to sign; `history/up_N100_failed.log`).
- E6, Indy pool size (`e6_nodes.csv`, N = 5, 5 runs each): enforcement median 3.67 s with 7 nodes,
  3.71 s with 13, 6.55 s with 25; governance unchanged (28.7 to 29.7 s).
- Agent fixes found by these runs (earlier numbers in `history/`): agents submit a quorum request
  in a staggered per-request order (indy-node does not answer a second copy of a request still
  being ordered, and indy-vdr then blocked the agent for ~30 s; a guardian freeze right after a
  grant took 24 s instead of 3 s), and read M and the trustee keys only when the governance log
  advances (re-reading every member each poll saturated the host at N = 50).

## Status and known limitations

- The Docker testbed runs (`testbed/up.sh 5` on an Ubuntu x86_64 host; the Indy image is amd64
  only). Fixes found on the first runs: Indy nodes must listen on the ports the pool genesis
  assigns (9699+2N, 9700+2N); indy-node has no wildcard AUTH_RULE for NYM role edits, so each
  transition is set explicitly; LEDGERS_FREEZE is an EDIT key; web3 needs the POA extraData
  middleware for QBFT blocks.
  `up.sh` waits for the Indy pool (`vdrgov wait-pool`), stops on any rejected bootstrap
  operation, and refuses to run over an existing testbed. Besu is pinned to 26.11.0
  (`BESU_IMAGE` overrides).
- While fewer than M agents run, reconciliation signs a sync request for the stalled role. Once the
  regular change lands, reconciliation closes that request as superseded
  (`test_sync_signed_during_outage_is_closed_after_change_lands`).
- End-to-end tests use `SimulatedIndyLedger`, which applies indy-node's request serialization,
  ed25519 multi-signature checks, AUTH_RULE role and sig_count constraints and reqId replay
  protection. It does not reproduce consensus, catch-up or every default AUTH_RULE of indy-node.
- Indy has no AUTH_RULE deletion. `removeRule` maps to the most restrictive rule (M trustees).
- `TrustRegistry.isAuthorizedAt` checks an issuer's schema scope as it is now, not as it was;
  status and schema approval are historical.
- Reconciliation covers NYM roles (trustees, stewards, endorsers). Other transaction types rely
  on event replay.
- Contracts are unaudited. Slither runs in CI; findings are to be fixed or justified before Gate 2.

## Licence

Apache-2.0.
