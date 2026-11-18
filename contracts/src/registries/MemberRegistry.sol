// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.24;

import {IVotes} from "@openzeppelin/contracts/governance/utils/IVotes.sol";
import {IERC6372} from "@openzeppelin/contracts/interfaces/IERC6372.sol";
import {Checkpoints} from "@openzeppelin/contracts/utils/structs/Checkpoints.sol";
import {Governed} from "../common/Governed.sol";
import {GovernanceLog} from "../common/GovernanceLog.sol";
import {StatusLib} from "../common/StatusLib.sol";

/// @title MemberRegistry
/// @notice Member organizations, their Governance Agents (Indy trustees), validator nodes and the
///         roles held by DIDs on the VDR. It is also the vote source of the Governor:
///         one active organization = one vote, non-transferable, checkpointed by block.
///         A member admitted by a proposal gets its vote at the admission block, so it can never
///         vote on that proposal (whose snapshot is earlier).
contract MemberRegistry is Governed, IVotes, IERC6372 {
    using Checkpoints for Checkpoints.Trace208;
    using StatusLib for Checkpoints.Trace208;

    // VDR roles held by DIDs. TRUSTEE is reserved for member Governance Agents and can only be
    // granted through organization admission.
    uint8 public constant ROLE_NONE = 0;
    uint8 public constant ROLE_TRUSTEE = 1;
    uint8 public constant ROLE_STEWARD = 2;
    uint8 public constant ROLE_ENDORSER = 3;
    uint8 public constant ROLE_NETWORK_MONITOR = 4;

    error UnknownOrganization(uint256 orgId);
    error AdminAlreadyMember(address admin);
    error DidAlreadyRegistered(string did);
    error InvalidRole(uint8 role);
    error UnknownDid(bytes32 didHash);
    error UnknownNode(string alias_);
    error NodeAliasTaken(string alias_);
    error NotTransferable();
    error FutureLookup(uint256 timepoint, uint48 clock);

    struct Organization {
        string did; // organization DID
        address admin; // voting address
        address agent; // Governance Agent EVM address (reporting only)
        string agentDid; // agent's TRUSTEE DID on the Indy ledger
        string agentVerkey; // base58 verkey of that DID
        uint8 status; // StatusLib code
    }

    struct Node {
        uint256 orgId;
        string alias_;
        string dest; // base58 node verkey (Indy NODE dest)
        string nodeIp;
        uint16 nodePort;
        string clientIp;
        uint16 clientPort;
        string blsKey;
        string blsKeyPop;
        bool active;
    }

    struct DidRole {
        uint256 orgId;
        string did;
        string verkey;
        uint8 role;
    }

    uint256 public orgCount;
    mapping(uint256 => Organization) internal _orgs;
    mapping(address => uint256) public orgOfAdmin;
    mapping(bytes32 => uint256) public orgOfDid;

    mapping(bytes32 => Node) internal _nodes; // keyed by keccak256(alias)
    bytes32[] public nodeKeys;

    mapping(bytes32 => DidRole) internal _roles; // keyed by keccak256(did)
    mapping(bytes32 => Checkpoints.Trace208) internal _roleHistory; // value = role
    mapping(bytes32 => Checkpoints.Trace208) internal _didStatus; // StatusLib value
    bytes32[] public roleKeys;

    mapping(address => Checkpoints.Trace208) internal _votes;
    Checkpoints.Trace208 internal _totalVotes;

    event OrganizationAdmitted(uint256 indexed seq, uint256 indexed orgId, string did, address admin, string agentDid);
    event OrganizationStatusChanged(uint256 indexed seq, uint256 indexed orgId, uint8 status);
    event OrganizationAdminChanged(uint256 indexed seq, uint256 indexed orgId, address admin);
    event AgentChanged(uint256 indexed seq, uint256 indexed orgId, address agent, string agentDid);
    event NodeAdded(uint256 indexed seq, uint256 indexed orgId, bytes32 indexed aliasHash, string alias_);
    event NodeRemoved(uint256 indexed seq, uint256 indexed orgId, bytes32 indexed aliasHash, string alias_);
    event RoleGranted(uint256 indexed seq, bytes32 indexed didHash, string did, uint8 role, uint256 orgId);
    event RoleRevoked(uint256 indexed seq, bytes32 indexed didHash, string did, uint8 previousRole);
    event DidFrozen(uint256 indexed seq, bytes32 indexed didHash, uint64 until);
    event DidSuspensionConfirmed(uint256 indexed seq, bytes32 indexed didHash);
    event DidSuspensionLifted(uint256 indexed seq, bytes32 indexed didHash);

    constructor(GovernanceLog log_) Governed(log_) {}

    // ------------------------------------------------------------------ bootstrapping

    /// @notice Genesis members, admitted by the deployer before governance is bound.
    function bootstrapOrganization(
        string calldata did,
        address admin,
        address agent,
        string calldata agentDid,
        string calldata agentVerkey
    ) external onlyBootstrap returns (uint256) {
        return _admit(did, admin, agent, agentDid, agentVerkey);
    }

    // ------------------------------------------------------------------ membership (DAO)

    function admitOrganization(
        string calldata did,
        address admin,
        address agent,
        string calldata agentDid,
        string calldata agentVerkey
    ) external onlyGovernance returns (uint256) {
        return _admit(did, admin, agent, agentDid, agentVerkey);
    }

    function setOrganizationStatus(uint256 orgId, uint8 status) external onlyGovernance {
        Organization storage o = _org(orgId);
        bool wasActive = o.status == StatusLib.ACTIVE;
        bool isActive = status == StatusLib.ACTIVE;
        o.status = status;
        if (wasActive != isActive) _setVote(o.admin, isActive);
        emit OrganizationStatusChanged(log.next(), orgId, status);
    }

    function setOrganizationAdmin(uint256 orgId, address newAdmin) external onlyGovernance {
        Organization storage o = _org(orgId);
        if (orgOfAdmin[newAdmin] != 0) revert AdminAlreadyMember(newAdmin);
        bool active = o.status == StatusLib.ACTIVE;
        if (active) _setVote(o.admin, false);
        delete orgOfAdmin[o.admin];
        o.admin = newAdmin;
        orgOfAdmin[newAdmin] = orgId;
        if (active) _setVote(newAdmin, true);
        emit OrganizationAdminChanged(log.next(), orgId, newAdmin);
    }

    function setAgent(uint256 orgId, address agent, string calldata agentDid, string calldata agentVerkey)
        external
        onlyGovernance
    {
        Organization storage o = _org(orgId);
        o.agent = agent;
        o.agentDid = agentDid;
        o.agentVerkey = agentVerkey;
        emit AgentChanged(log.next(), orgId, agent, agentDid);
    }

    // ------------------------------------------------------------------ validator set (DAO)

    struct NodeInput {
        string alias_;
        string dest;
        string nodeIp;
        uint16 nodePort;
        string clientIp;
        uint16 clientPort;
        string blsKey;
        string blsKeyPop;
    }

    function addNode(uint256 orgId, NodeInput calldata n) external onlyGovernance {
        _org(orgId);
        bytes32 k = keccak256(bytes(n.alias_));
        if (_nodes[k].active) revert NodeAliasTaken(n.alias_);
        if (bytes(_nodes[k].alias_).length == 0) nodeKeys.push(k);
        _nodes[k] = Node(
            orgId, n.alias_, n.dest, n.nodeIp, n.nodePort, n.clientIp, n.clientPort, n.blsKey, n.blsKeyPop, true
        );
        emit NodeAdded(log.next(), orgId, k, n.alias_);
    }

    function removeNode(string calldata alias_) external onlyGovernance {
        bytes32 k = keccak256(bytes(alias_));
        Node storage n = _nodes[k];
        if (!n.active) revert UnknownNode(alias_);
        n.active = false;
        emit NodeRemoved(log.next(), n.orgId, k, alias_);
    }

    // ------------------------------------------------------------------ roles (DAO)

    function grantRole(string calldata did, string calldata verkey, uint8 role, uint256 orgId)
        external
        onlyGovernance
    {
        if (role == ROLE_NONE || role == ROLE_TRUSTEE || role > ROLE_NETWORK_MONITOR) revert InvalidRole(role);
        _org(orgId);
        bytes32 k = keccak256(bytes(did));
        if (bytes(_roles[k].did).length == 0) roleKeys.push(k);
        _roles[k] = DidRole(orgId, did, verkey, role);
        _roleHistory[k].push(uint48(block.number), role);
        _didStatus[k].write(StatusLib.ACTIVE, 0);
        emit RoleGranted(log.next(), k, did, role, orgId);
    }

    function revokeRole(string calldata did) external onlyGovernance {
        bytes32 k = keccak256(bytes(did));
        DidRole storage r = _roles[k];
        if (r.role == ROLE_NONE) revert UnknownDid(k);
        uint8 prev = r.role;
        r.role = ROLE_NONE;
        _roleHistory[k].push(uint48(block.number), ROLE_NONE);
        _didStatus[k].write(StatusLib.REVOKED, 0);
        emit RoleRevoked(log.next(), k, did, prev);
    }

    // ------------------------------------------------------------------ emergency path

    /// @notice Guardian may only freeze, for a bounded time. The freeze lapses automatically.
    function freezeDid(bytes32 didHash, uint64 until) external onlyGuardian {
        if (_roles[didHash].role == ROLE_NONE) revert UnknownDid(didHash);
        _checkEmergencyBound(didHash, until);
        (uint8 status,) = StatusLib.unpack(_didStatus[didHash].current());
        _didStatus[didHash].write(status, until);
        emit DidFrozen(log.next(), didHash, until);
    }

    /// @notice DAO turns a freeze into a standing suspension.
    function confirmDidSuspension(bytes32 didHash) external onlyGovernance {
        if (_roles[didHash].role == ROLE_NONE) revert UnknownDid(didHash);
        _didStatus[didHash].write(StatusLib.SUSPENDED, 0);
        emit DidSuspensionConfirmed(log.next(), didHash);
    }

    function liftDidSuspension(bytes32 didHash) external onlyGovernance {
        if (_roles[didHash].role == ROLE_NONE) revert UnknownDid(didHash);
        _didStatus[didHash].write(StatusLib.ACTIVE, 0);
        emit DidSuspensionLifted(log.next(), didHash);
    }

    // ------------------------------------------------------------------ views

    function getOrganization(uint256 orgId) external view returns (Organization memory) {
        return _org(orgId);
    }

    function getNode(string calldata alias_) external view returns (Node memory) {
        return _nodes[keccak256(bytes(alias_))];
    }

    function nodeCount() external view returns (uint256) {
        return nodeKeys.length;
    }

    function getNodeByKey(bytes32 k) external view returns (Node memory) {
        return _nodes[k];
    }

    function getRole(bytes32 didHash) external view returns (DidRole memory) {
        return _roles[didHash];
    }

    function roleCount() external view returns (uint256) {
        return roleKeys.length;
    }

    /// @notice Role currently in force for a DID, taking freezes and suspensions into account.
    function effectiveRole(bytes32 didHash) external view returns (uint8) {
        if (!StatusLib.isEffective(_didStatus[didHash].current(), block.timestamp)) return ROLE_NONE;
        return _roles[didHash].role;
    }

    /// @notice Historical role and status of a DID at the end of `blockNumber` (WP4).
    function roleAt(bytes32 didHash, uint256 blockNumber)
        external
        view
        returns (uint8 role, uint8 status, uint64 frozenUntil)
    {
        role = uint8(_roleHistory[didHash].upperLookupRecent(uint48(blockNumber)));
        (status, frozenUntil) = StatusLib.unpack(_didStatus[didHash].at(blockNumber));
    }

    function activeOrganizationCount() external view returns (uint256) {
        return _totalVotes.latest();
    }

    // ------------------------------------------------------------------ IVotes / ERC-6372

    function clock() public view returns (uint48) {
        return uint48(block.number);
    }

    // solhint-disable-next-line func-name-mixedcase
    function CLOCK_MODE() external pure returns (string memory) {
        return "mode=blocknumber&from=default";
    }

    function getVotes(address account) external view returns (uint256) {
        return _votes[account].latest();
    }

    function getPastVotes(address account, uint256 timepoint) external view returns (uint256) {
        uint48 c = clock();
        if (timepoint >= c) revert FutureLookup(timepoint, c);
        return _votes[account].upperLookupRecent(uint48(timepoint));
    }

    function getPastTotalSupply(uint256 timepoint) external view returns (uint256) {
        uint48 c = clock();
        if (timepoint >= c) revert FutureLookup(timepoint, c);
        return _totalVotes.upperLookupRecent(uint48(timepoint));
    }

    /// @notice Every member votes for itself; there is no delegation.
    function delegates(address account) external view returns (address) {
        return orgOfAdmin[account] == 0 ? address(0) : account;
    }

    function delegate(address) external pure {
        revert NotTransferable();
    }

    function delegateBySig(address, uint256, uint256, uint8, bytes32, bytes32) external pure {
        revert NotTransferable();
    }

    // ------------------------------------------------------------------ internal

    function _admit(
        string calldata did,
        address admin,
        address agent,
        string calldata agentDid,
        string calldata agentVerkey
    ) internal returns (uint256 orgId) {
        if (orgOfAdmin[admin] != 0) revert AdminAlreadyMember(admin);
        bytes32 dh = keccak256(bytes(did));
        if (orgOfDid[dh] != 0) revert DidAlreadyRegistered(did);
        orgId = ++orgCount;
        _orgs[orgId] = Organization(did, admin, agent, agentDid, agentVerkey, StatusLib.ACTIVE);
        orgOfAdmin[admin] = orgId;
        orgOfDid[dh] = orgId;
        _setVote(admin, true);
        emit OrganizationAdmitted(log.next(), orgId, did, admin, agentDid);
    }

    function _setVote(address account, bool on) internal {
        uint208 prev = _votes[account].latest();
        uint208 next = on ? 1 : 0;
        if (prev == next) return;
        _votes[account].push(uint48(block.number), next);
        uint208 total = _totalVotes.latest();
        _totalVotes.push(uint48(block.number), on ? total + 1 : total - 1);
        emit DelegateVotesChanged(account, prev, next);
    }

    function _org(uint256 orgId) internal view returns (Organization storage o) {
        o = _orgs[orgId];
        if (bytes(o.did).length == 0) revert UnknownOrganization(orgId);
    }
}
