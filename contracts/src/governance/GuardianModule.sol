// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.24;

import {Governed} from "../common/Governed.sol";
import {GovernanceLog} from "../common/GovernanceLog.sol";

/// @title GuardianModule
/// @notice k-of-n emergency committee, rotated by the DAO. It can call only the freeze functions
///         listed at deployment (e.g. MemberRegistry.freezeDid, TrustRegistry.freezeIssuer).
///         Those functions only suspend, for a bounded time, so the fast path can never grant,
///         delete or extend power (lesson from the Beanstalk case).
contract GuardianModule is Governed {
    error NotCommitteeMember(address caller);
    error ActionNotAllowed(address target, bytes4 selector);
    error UnknownAction(bytes32 actionId);
    error AlreadyApproved(bytes32 actionId, address member);
    error AlreadyExecuted(bytes32 actionId);
    error NotEnoughApprovals(uint256 have, uint256 need);
    error InvalidCommittee();
    error CallFailed(bytes reason);

    struct Action {
        address target;
        bytes data;
        uint64 epoch;
        uint32 approvals;
        bool executed;
    }

    address[] internal _members;
    mapping(address => bool) public isMember;
    uint32 public threshold;
    uint64 public epoch; // bumped on rotation; pending approvals from an old committee are void

    mapping(address => mapping(bytes4 => bool)) public allowed;
    mapping(bytes32 => Action) internal _actions;
    mapping(bytes32 => mapping(address => bool)) public approvedBy;
    uint256 public nonce;

    event CommitteeSet(uint256 indexed seq, uint64 epoch, address[] members, uint32 threshold);
    event ActionProposed(bytes32 indexed actionId, address indexed target, bytes4 selector, address proposer);
    event ActionApproved(bytes32 indexed actionId, address indexed member, uint32 approvals);
    event ActionExecuted(bytes32 indexed actionId, address indexed target, bytes data);

    constructor(
        GovernanceLog log_,
        address[] memory members,
        uint32 threshold_,
        address[] memory targets,
        bytes4[] memory selectors
    ) Governed(log_) {
        if (targets.length != selectors.length) revert InvalidCommittee();
        for (uint256 i = 0; i < targets.length; ++i) {
            allowed[targets[i]][selectors[i]] = true;
        }
        _setCommittee(members, threshold_, 0);
    }

    modifier onlyCommittee() {
        if (!isMember[msg.sender]) revert NotCommitteeMember(msg.sender);
        _;
    }

    /// @notice DAO rotates the committee.
    function setCommittee(address[] calldata members, uint32 threshold_) external onlyGovernance {
        _setCommittee(members, threshold_, log.next());
    }

    function propose(address target, bytes calldata data) external onlyCommittee returns (bytes32 id) {
        bytes4 sel = bytes4(data[:4]);
        if (!allowed[target][sel]) revert ActionNotAllowed(target, sel);
        id = keccak256(abi.encode(target, data, epoch, nonce++));
        _actions[id] = Action(target, data, epoch, 0, false);
        emit ActionProposed(id, target, sel, msg.sender);
        _approve(id);
    }

    function approve(bytes32 id) external onlyCommittee {
        _approve(id);
    }

    function execute(bytes32 id) external onlyCommittee {
        Action storage a = _actions[id];
        if (a.target == address(0) || a.epoch != epoch) revert UnknownAction(id);
        if (a.executed) revert AlreadyExecuted(id);
        if (a.approvals < threshold) revert NotEnoughApprovals(a.approvals, threshold);
        a.executed = true;
        (bool ok, bytes memory ret) = a.target.call(a.data);
        if (!ok) revert CallFailed(ret);
        emit ActionExecuted(id, a.target, a.data);
    }

    function committee() external view returns (address[] memory) {
        return _members;
    }

    function getAction(bytes32 id) external view returns (Action memory) {
        return _actions[id];
    }

    function _approve(bytes32 id) internal {
        Action storage a = _actions[id];
        if (a.target == address(0) || a.epoch != epoch) revert UnknownAction(id);
        if (a.executed) revert AlreadyExecuted(id);
        if (approvedBy[id][msg.sender]) revert AlreadyApproved(id, msg.sender);
        approvedBy[id][msg.sender] = true;
        a.approvals += 1;
        emit ActionApproved(id, msg.sender, a.approvals);
    }

    function _setCommittee(address[] memory members_, uint32 threshold_, uint256 seq) internal {
        if (threshold_ == 0 || threshold_ > members_.length) revert InvalidCommittee();
        for (uint256 i = 0; i < _members.length; ++i) {
            isMember[_members[i]] = false;
        }
        delete _members;
        for (uint256 i = 0; i < members_.length; ++i) {
            if (isMember[members_[i]] || members_[i] == address(0)) revert InvalidCommittee();
            isMember[members_[i]] = true;
            _members.push(members_[i]);
        }
        threshold = threshold_;
        epoch += 1;
        emit CommitteeSet(seq, epoch, members_, threshold_);
    }
}
