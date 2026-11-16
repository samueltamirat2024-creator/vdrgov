// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.24;

import {Governed} from "../common/Governed.sol";
import {GovernanceLog} from "../common/GovernanceLog.sol";

interface IMemberCount {
    function activeOrganizationCount() external view returns (uint256);
}

/// @title LedgerConfigRegistry
/// @notice Ledger parameters and upgrades decided by the DAO: the Indy multi-signature threshold
///         M used by Governance Agents, pool write freeze, transaction author agreement and
///         scheduled upgrades.
contract LedgerConfigRegistry is Governed {
    error InvalidThreshold(uint8 m);

    uint8 public indyThreshold; // M of N agent signatures for governance transactions
    bool public poolWrites = true;
    string public taaVersion;
    bytes32 public taaHash;

    struct Upgrade {
        string name;
        string version;
        string sha256;
        string scheduleJson; // {"<node dest>": "<ISO time>", ...}
        string packageName;
        bool cancel;
    }

    Upgrade[] internal _upgrades;

    event IndyThresholdSet(uint256 indexed seq, uint8 m);
    event PoolConfigSet(uint256 indexed seq, bool writes, bool force);
    event TaaSet(uint256 indexed seq, string version, bytes32 textHash, uint64 ratificationTs);
    event UpgradeScheduled(uint256 indexed seq, uint256 indexed index, string version, bool cancel);

    IMemberCount public immutable members;

    constructor(GovernanceLog log_, uint8 initialThreshold, IMemberCount members_) Governed(log_) {
        if (initialThreshold == 0) revert InvalidThreshold(initialThreshold);
        indyThreshold = initialThreshold;
        members = members_;
    }

    /// @notice M must stay between 1 and the number of active members, otherwise the agents could
    ///         never collect enough signatures again (including for a later change of M).
    function setIndyThreshold(uint8 m) external onlyGovernance {
        if (m == 0 || m > members.activeOrganizationCount()) revert InvalidThreshold(m);
        indyThreshold = m;
        emit IndyThresholdSet(log.next(), m);
    }

    function setPoolConfig(bool writes, bool force) external onlyGovernance {
        poolWrites = writes;
        emit PoolConfigSet(log.next(), writes, force);
    }

    function setTaa(string calldata text, string calldata version, uint64 ratificationTs) external onlyGovernance {
        taaVersion = version;
        taaHash = keccak256(bytes(text));
        emit TaaSet(log.next(), version, taaHash, ratificationTs);
    }

    function scheduleUpgrade(
        string calldata name,
        string calldata version,
        string calldata sha256_,
        string calldata scheduleJson,
        string calldata packageName,
        bool cancel
    ) external onlyGovernance {
        _upgrades.push(Upgrade(name, version, sha256_, scheduleJson, packageName, cancel));
        emit UpgradeScheduled(log.next(), _upgrades.length - 1, version, cancel);
    }

    function getUpgrade(uint256 index) external view returns (Upgrade memory) {
        return _upgrades[index];
    }

    function upgradeCount() external view returns (uint256) {
        return _upgrades.length;
    }
}
