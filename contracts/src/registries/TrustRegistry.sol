// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.24;

import {Checkpoints} from "@openzeppelin/contracts/utils/structs/Checkpoints.sol";
import {Governed} from "../common/Governed.sol";
import {GovernanceLog} from "../common/GovernanceLog.sol";
import {StatusLib} from "../common/StatusLib.sol";

/// @title TrustRegistry
/// @notice Accredited issuers and approved shared schemas, with a block-indexed history so that a
///         verifier can check authorization as it stood when a credential was issued (WP4).
contract TrustRegistry is Governed {
    using Checkpoints for Checkpoints.Trace208;
    using StatusLib for Checkpoints.Trace208;

    error UnknownIssuer(bytes32 didHash);
    error UnknownSchema(bytes32 schemaHash);

    struct Issuer {
        string did;
        uint256 orgId;
        bytes32[] schemaScope; // empty = any approved schema
    }

    mapping(bytes32 => Issuer) internal _issuers;
    mapping(bytes32 => Checkpoints.Trace208) internal _issuerStatus;
    bytes32[] public issuerKeys;

    mapping(bytes32 => string) public schemaIdOf;
    mapping(bytes32 => Checkpoints.Trace208) internal _schemaStatus;
    bytes32[] public schemaKeys;

    event IssuerAccredited(uint256 indexed seq, bytes32 indexed didHash, string did, uint256 orgId);
    event IssuerStatusChanged(uint256 indexed seq, bytes32 indexed didHash, uint8 status);
    event IssuerFrozen(uint256 indexed seq, bytes32 indexed didHash, uint64 until);
    event SchemaApproved(uint256 indexed seq, bytes32 indexed schemaHash, string schemaId);
    event SchemaWithdrawn(uint256 indexed seq, bytes32 indexed schemaHash);

    constructor(GovernanceLog log_) Governed(log_) {}

    // ------------------------------------------------------------------ DAO

    function accreditIssuer(string calldata did, uint256 orgId, bytes32[] calldata schemaScope)
        external
        onlyGovernance
    {
        bytes32 k = keccak256(bytes(did));
        if (bytes(_issuers[k].did).length == 0) issuerKeys.push(k);
        _issuers[k] = Issuer(did, orgId, schemaScope);
        _issuerStatus[k].write(StatusLib.ACTIVE, 0);
        emit IssuerAccredited(log.next(), k, did, orgId);
    }

    /// @notice SUSPENDED (standing), REVOKED, or ACTIVE (lift / confirm-off).
    function setIssuerStatus(bytes32 didHash, uint8 status) external onlyGovernance {
        _issuerOrRevert(didHash);
        _issuerStatus[didHash].write(status, 0);
        emit IssuerStatusChanged(log.next(), didHash, status);
    }

    function approveSchema(string calldata schemaId) external onlyGovernance {
        bytes32 k = keccak256(bytes(schemaId));
        if (bytes(schemaIdOf[k]).length == 0) {
            schemaKeys.push(k);
            schemaIdOf[k] = schemaId;
        }
        _schemaStatus[k].write(StatusLib.ACTIVE, 0);
        emit SchemaApproved(log.next(), k, schemaId);
    }

    function withdrawSchema(bytes32 schemaHash) external onlyGovernance {
        if (bytes(schemaIdOf[schemaHash]).length == 0) revert UnknownSchema(schemaHash);
        _schemaStatus[schemaHash].write(StatusLib.REVOKED, 0);
        emit SchemaWithdrawn(log.next(), schemaHash);
    }

    // ------------------------------------------------------------------ emergency path

    function freezeIssuer(bytes32 didHash, uint64 until) external onlyGuardian {
        _issuerOrRevert(didHash);
        _checkEmergencyBound(didHash, until);
        (uint8 status,) = StatusLib.unpack(_issuerStatus[didHash].current());
        _issuerStatus[didHash].write(status, until);
        emit IssuerFrozen(log.next(), didHash, until);
    }

    // ------------------------------------------------------------------ views

    function getIssuer(bytes32 didHash) external view returns (Issuer memory) {
        return _issuers[didHash];
    }

    function issuerCount() external view returns (uint256) {
        return issuerKeys.length;
    }

    function schemaCount() external view returns (uint256) {
        return schemaKeys.length;
    }

    function isIssuerActive(bytes32 didHash) external view returns (bool) {
        return StatusLib.isEffective(_issuerStatus[didHash].current(), block.timestamp);
    }

    function issuerStatusAt(bytes32 didHash, uint256 blockNumber)
        external
        view
        returns (uint8 status, uint64 frozenUntil)
    {
        return StatusLib.unpack(_issuerStatus[didHash].at(blockNumber));
    }

    function schemaStatusAt(bytes32 schemaHash, uint256 blockNumber) external view returns (uint8 status) {
        (status,) = StatusLib.unpack(_schemaStatus[schemaHash].at(blockNumber));
    }

    /// @notice Was `issuer` authorized to issue under `schema` at block `blockNumber`, whose
    ///         timestamp is `blockTimestamp`? Pass schemaHash = 0 to skip the schema check.
    function isAuthorizedAt(bytes32 didHash, bytes32 schemaHash, uint256 blockNumber, uint256 blockTimestamp)
        external
        view
        returns (bool)
    {
        if (!StatusLib.isEffective(_issuerStatus[didHash].at(blockNumber), blockTimestamp)) return false;
        if (schemaHash == bytes32(0)) return true;
        (uint8 s,) = StatusLib.unpack(_schemaStatus[schemaHash].at(blockNumber));
        if (s != StatusLib.ACTIVE) return false;
        bytes32[] storage scope = _issuers[didHash].schemaScope;
        if (scope.length == 0) return true;
        for (uint256 i = 0; i < scope.length; ++i) {
            if (scope[i] == schemaHash) return true;
        }
        return false;
    }

    function _issuerOrRevert(bytes32 didHash) internal view {
        if (bytes(_issuers[didHash].did).length == 0) revert UnknownIssuer(didHash);
    }
}
