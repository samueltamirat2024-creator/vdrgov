// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.24;

import {Governed} from "../common/Governed.sol";
import {GovernanceLog} from "../common/GovernanceLog.sol";

/// @title AuthRuleRegistry
/// @notice Typed authorization rules: who may perform which VDR operation. Ledger-independent:
///         on Indy each rule maps to an AUTH_RULE transaction; on an EVM-native VDR the registry
///         contracts read `isAllowed` at write time.
contract AuthRuleRegistry is Governed {
    error RuleNotFound(bytes32 ruleId);
    error InvalidRule();

    /// @dev role uses MemberRegistry role codes; ROLE_ANY (255) means any DID (Indy role "*").
    uint8 public constant ROLE_ANY = 255;

    struct Rule {
        string txnType; // Indy txn type code, e.g. "1" NYM, "101" SCHEMA, "102" CLAIM_DEF
        string action; // "ADD" or "EDIT"
        string field; // e.g. "role", or "*"
        string oldValue; // "*" or value; empty for ADD
        string newValue; // "*" or value
        uint8 role;
        uint8 sigCount;
        bool needToBeOwner;
        bool exists;
    }

    mapping(bytes32 => Rule) internal _rules;
    bytes32[] public ruleIds;

    event RuleSet(uint256 indexed seq, bytes32 indexed ruleId, string txnType, string action, uint8 role, uint8 sigCount);
    event RuleRemoved(uint256 indexed seq, bytes32 indexed ruleId);

    constructor(GovernanceLog log_) Governed(log_) {}

    function ruleId(
        string memory txnType,
        string memory action,
        string memory field,
        string memory oldValue,
        string memory newValue
    ) public pure returns (bytes32) {
        return keccak256(abi.encode(txnType, action, field, oldValue, newValue));
    }

    function setRule(
        string calldata txnType,
        string calldata action,
        string calldata field,
        string calldata oldValue,
        string calldata newValue,
        uint8 role,
        uint8 sigCount,
        bool needToBeOwner
    ) external onlyGovernance {
        if (bytes(txnType).length == 0 || bytes(action).length == 0) revert InvalidRule();
        if (sigCount == 0 && role != ROLE_ANY) revert InvalidRule();
        bytes32 id = ruleId(txnType, action, field, oldValue, newValue);
        if (!_rules[id].exists) ruleIds.push(id);
        _rules[id] = Rule(txnType, action, field, oldValue, newValue, role, sigCount, needToBeOwner, true);
        emit RuleSet(log.next(), id, txnType, action, role, sigCount);
    }

    function removeRule(bytes32 id) external onlyGovernance {
        if (!_rules[id].exists) revert RuleNotFound(id);
        delete _rules[id];
        emit RuleRemoved(log.next(), id);
    }

    function getRule(bytes32 id) external view returns (Rule memory) {
        return _rules[id];
    }

    function ruleCount() external view returns (uint256) {
        return ruleIds.length;
    }

    /// @notice Write-time check used by EVM-native VDR registries (WP3).
    function isAllowed(bytes32 id, uint8 callerRole, uint8 signatures, bool isOwner) external view returns (bool) {
        Rule storage r = _rules[id];
        if (!r.exists) return false;
        if (r.needToBeOwner && !isOwner) return false;
        if (r.role == ROLE_ANY) return true;
        return callerRole == r.role && signatures >= r.sigCount;
    }
}
