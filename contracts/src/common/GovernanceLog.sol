// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.24;

/// @title GovernanceLog
/// @notice Issues one global, gap-free sequence number for every governance state change across all
///         VDRGov registries. Governance Agents use it to detect missed events (WP5).
contract GovernanceLog {
    error NotWriter(address caller);
    error NotAdmin(address caller);
    error Locked();

    uint256 public seq;
    address public admin;
    bool public locked;
    mapping(address => bool) public isWriter;

    event WriterSet(address indexed writer, bool allowed);
    event WritersLocked();

    constructor(address admin_) {
        require(admin_ != address(0), "zero admin");
        admin = admin_;
    }

    /// @notice Authorise a registry to draw sequence numbers. Only possible before the set is locked.
    function setWriter(address writer, bool allowed) external {
        if (msg.sender != admin) revert NotAdmin(msg.sender);
        if (locked) revert Locked();
        isWriter[writer] = allowed;
        emit WriterSet(writer, allowed);
    }

    /// @notice Freeze the writer set after deployment so no new contract can inject sequence numbers.
    function lock() external {
        if (msg.sender != admin) revert NotAdmin(msg.sender);
        locked = true;
        admin = address(0);
        emit WritersLocked();
    }

    /// @notice Returns the next sequence number. Called once per emitted governance event.
    function next() external returns (uint256) {
        if (!isWriter[msg.sender]) revert NotWriter(msg.sender);
        unchecked {
            return ++seq;
        }
    }
}
