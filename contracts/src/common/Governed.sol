// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.24;

import {GovernanceLog} from "./GovernanceLog.sol";

/// @title Governed
/// @notice Base for every VDRGov registry. State changes are allowed only from the Governor
///         (after a successful vote and timelock) or, for bounded emergency suspensions, from the
///         GuardianModule. Both addresses are bound once at deployment and can afterwards be
///         changed only by governance itself.
abstract contract Governed {
    error NotGovernance(address caller);
    error NotGuardian(address caller);
    error AlreadyInitialised();
    error SuspensionTooLong(uint64 until, uint64 maxUntil);
    error ZeroAddress();

    /// @notice Default bound on emergency suspensions (proposal: 72 hours).
    uint64 public constant DEFAULT_MAX_EMERGENCY = 72 hours;

    GovernanceLog public immutable log;
    address public governance;
    address public guardian;
    uint64 public maxEmergencyDuration = DEFAULT_MAX_EMERGENCY;
    address internal _deployer;

    event GovernanceBound(address governance, address guardian);
    event GuardianChanged(uint256 indexed seq, address guardian);
    event MaxEmergencyDurationChanged(uint256 indexed seq, uint64 duration);

    constructor(GovernanceLog log_) {
        log = log_;
        _deployer = msg.sender;
    }

    modifier onlyGovernance() {
        if (msg.sender != governance) revert NotGovernance(msg.sender);
        _;
    }

    /// @notice Allowed only to the deployer before governance is bound (genesis bootstrapping).
    modifier onlyBootstrap() {
        if (msg.sender != _deployer || governance != address(0)) revert AlreadyInitialised();
        _;
    }

    modifier onlyGuardian() {
        if (msg.sender != guardian) revert NotGuardian(msg.sender);
        _;
    }

    /// @notice One-time binding of the Governor and Guardian. Called by the deployment script.
    function bind(address governance_, address guardian_) external {
        if (msg.sender != _deployer || governance != address(0)) revert AlreadyInitialised();
        // guardian_ may be zero for registries that have no emergency path
        if (governance_ == address(0)) revert ZeroAddress();
        governance = governance_;
        guardian = guardian_;
        _deployer = address(0);
        emit GovernanceBound(governance_, guardian_);
    }

    function setGuardian(address guardian_) external onlyGovernance {
        guardian = guardian_;
        emit GuardianChanged(log.next(), guardian_);
    }

    function setMaxEmergencyDuration(uint64 duration) external onlyGovernance {
        maxEmergencyDuration = duration;
        emit MaxEmergencyDurationChanged(log.next(), duration);
    }

    /// @notice Earliest time at which a target may be frozen again by the guardian. After a freeze
    ///         ending at `until`, the target cannot be frozen again before `until + maxEmergencyDuration`,
    ///         so the guardian can keep a target frozen for at most half of any period without a DAO
    ///         decision, and repeated freezes cannot extend one suspension.
    mapping(bytes32 => uint64) public freezeAllowedAfter;

    error FreezeCoolingDown(bytes32 target, uint64 allowedAfter);

    function _checkEmergencyBound(bytes32 target, uint64 until) internal {
        uint64 maxUntil = uint64(block.timestamp) + maxEmergencyDuration;
        if (until > maxUntil || until <= block.timestamp) revert SuspensionTooLong(until, maxUntil);
        uint64 allowed = freezeAllowedAfter[target];
        if (block.timestamp < allowed) revert FreezeCoolingDown(target, allowed);
        freezeAllowedAfter[target] = until + maxEmergencyDuration;
    }
}
