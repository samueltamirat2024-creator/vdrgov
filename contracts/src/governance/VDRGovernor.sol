// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.24;

import {Governor} from "@openzeppelin/contracts/governance/Governor.sol";
import {GovernorSettings} from "@openzeppelin/contracts/governance/extensions/GovernorSettings.sol";
import {GovernorCountingSimple} from "@openzeppelin/contracts/governance/extensions/GovernorCountingSimple.sol";
import {GovernorVotes} from "@openzeppelin/contracts/governance/extensions/GovernorVotes.sol";
import {GovernorStorage} from "@openzeppelin/contracts/governance/extensions/GovernorStorage.sol";
import {IVotes} from "@openzeppelin/contracts/governance/utils/IVotes.sol";
import {ThresholdPolicy} from "./ThresholdPolicy.sol";

/// @title VDRGovernor
/// @notice OpenZeppelin Governor with:
///         - votes from MemberRegistry (one organization, one vote, no transfer, no delegation);
///         - per-operation-class quorum, approval rule and timelock delay (ThresholdPolicy),
///           snapshotted when the proposal is created so later policy changes cannot affect it;
///         - a built-in timelock: every proposal must be queued and wait its class delay;
///         - on-chain storage of proposal actions (GovernorStorage), so Governance Agents can
///           rebuild the ledger transaction from the approved calldata.
///         The Governor is itself the executor and the governance address of every registry.
contract VDRGovernor is Governor, GovernorSettings, GovernorCountingSimple, GovernorVotes, GovernorStorage {
    error TimelockNotElapsed(uint256 proposalId, uint256 eta);
    error NotQueued(uint256 proposalId);

    ThresholdPolicy public immutable policy;

    struct Snapshot {
        uint8 cls;
        uint16 quorumBps;
        uint16 approvalBps;
        bool approvalOfMembers;
        uint32 delay;
    }

    mapping(uint256 => Snapshot) internal _snap;

    event ProposalClassified(uint256 indexed proposalId, uint8 cls, uint16 quorumBps, uint16 approvalBps, uint32 delay);

    constructor(IVotes token_, ThresholdPolicy policy_, uint48 votingDelay_, uint32 votingPeriod_)
        Governor("VDRGov")
        GovernorSettings(votingDelay_, votingPeriod_, 1)
        GovernorVotes(token_)
    {
        policy = policy_;
    }

    // ------------------------------------------------------------------ class snapshot

    function proposalSnapshotParams(uint256 proposalId) external view returns (Snapshot memory) {
        return _snap[proposalId];
    }

    function _propose(
        address[] memory targets,
        uint256[] memory values,
        bytes[] memory calldatas,
        string memory description,
        address proposer
    ) internal override(Governor, GovernorStorage) returns (uint256 proposalId) {
        proposalId = super._propose(targets, values, calldatas, description, proposer);
        uint8 cls = policy.classify(targets, calldatas);
        ThresholdPolicy.ClassParams memory p = policy.params(cls);
        _snap[proposalId] = Snapshot(cls, p.quorumBps, p.approvalBps, p.approvalOfMembers, p.delay);
        emit ProposalClassified(proposalId, cls, p.quorumBps, p.approvalBps, p.delay);
    }

    // ------------------------------------------------------------------ counting

    function _members(uint256 proposalId) internal view returns (uint256) {
        return token().getPastTotalSupply(proposalSnapshot(proposalId));
    }

    function _quorumReached(uint256 proposalId)
        internal
        view
        override(Governor, GovernorCountingSimple)
        returns (bool)
    {
        (uint256 againstVotes, uint256 forVotes, uint256 abstainVotes) = proposalVotes(proposalId);
        uint256 total = _members(proposalId);
        if (total == 0) return false;
        return (againstVotes + forVotes + abstainVotes) * 10_000 >= total * _snap[proposalId].quorumBps;
    }

    function _voteSucceeded(uint256 proposalId)
        internal
        view
        override(Governor, GovernorCountingSimple)
        returns (bool)
    {
        (uint256 againstVotes, uint256 forVotes,) = proposalVotes(proposalId);
        Snapshot storage s = _snap[proposalId];
        uint256 base = s.approvalOfMembers ? _members(proposalId) : forVotes + againstVotes;
        if (base == 0) return false;
        return forVotes * 10_000 >= base * s.approvalBps;
    }

    /// @notice Required by Governor; the effective quorum is class-specific (see _quorumReached).
    ///         This returns the META-class quorum, the strictest one, for interfaces that ask.
    function quorum(uint256 timepoint) public view override returns (uint256) {
        ThresholdPolicy.ClassParams memory p = policy.params(policy.META());
        return (token().getPastTotalSupply(timepoint) * p.quorumBps + 9_999) / 10_000;
    }

    // ------------------------------------------------------------------ built-in timelock

    function proposalNeedsQueuing(uint256) public pure override returns (bool) {
        return true;
    }

    function _queueOperations(uint256 proposalId, address[] memory, uint256[] memory, bytes[] memory, bytes32)
        internal
        view
        override
        returns (uint48)
    {
        return uint48(block.timestamp + _snap[proposalId].delay);
    }

    function _executeOperations(
        uint256 proposalId,
        address[] memory targets,
        uint256[] memory values,
        bytes[] memory calldatas,
        bytes32 descriptionHash
    ) internal override {
        uint256 eta = proposalEta(proposalId);
        if (eta == 0) revert NotQueued(proposalId);
        if (block.timestamp < eta) revert TimelockNotElapsed(proposalId, eta);
        super._executeOperations(proposalId, targets, values, calldatas, descriptionHash);
    }

    // ------------------------------------------------------------------ required overrides

    function votingDelay() public view override(Governor, GovernorSettings) returns (uint256) {
        return super.votingDelay();
    }

    function votingPeriod() public view override(Governor, GovernorSettings) returns (uint256) {
        return super.votingPeriod();
    }

    function proposalThreshold() public view override(Governor, GovernorSettings) returns (uint256) {
        return super.proposalThreshold();
    }
}
