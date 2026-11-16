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
| `testbed/` | Docker testbed: 4 Besu QBFT validators, 4 Indy nodes, relay, 5 agents | test environment |
| `bench/` | Evaluation harness (E2 so far) and results | E1 to E8 |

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
cd contracts && forge build && forge test          # 27 contract tests
cd ../agent && pip install -e ".[test]" && pytest   # 22 agent tests (anvil + Indy simulator)
python ../bench/e2_lifecycle.py --orgs 5            # E2 gas per operation class
```

`foundry.toml` points `solc` at `/usr/local/bin/solc`; change it or remove the line to let Foundry
manage the compiler.

## Full testbed (Besu and Indy in Docker)

```bash
pip install -e agent
./testbed/up.sh 5
```

The script generates keys and configuration, starts a 4-validator QBFT network, deploys the
contracts, starts a 4-node Indy pool whose domain genesis makes each member agent a TRUSTEE,
sets the governance AUTH_RULEs to M agent signatures, removes the default test trustee and
starts the relay and five agents. Keys in `testbed/local` are development keys in plain text.

## Results so far

Run `python bench/run_all.py --out bench/results` (anvil and the Indy simulator; about 30 minutes).

- Tests: 27 contract tests, 22 agent tests (14 end-to-end).
- E1 deployment: 15.7M + 0.35M per founding member gas (17.5M for 5 members, 50.8M for 100).
- E2 lifecycle with 5 members: 0.76M to 1.47M gas per decision; about 70k gas per vote.
- E2s: with 100 members a decision costs 5.4M gas, 4.4M of it in 67 votes.
- AG: agent step 74 ms (5 agents) to 447 ms (50 agents) on a local node; about 6 RPC calls per member.
- E5: verifier historical check on a 30k-block chain, see `bench/results/e5_verifier.csv`.
- E8: nine fault scenarios (crash, lost events, forged request, invalid signatures, silent
  submitter, partitions, freeze expiry) behave as the correctness theorems predict.
- Slither: no high-severity findings; remaining medium and low findings are documented in the paper.

## Status and known limitations

- The Docker testbed files (`testbed/docker`) were written but not run in the build environment,
  which had no Docker daemon. Running `testbed/up.sh` against a real Indy pool is the first
  Gate 1 task; expect to adjust the Indy image and genesis steps.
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
