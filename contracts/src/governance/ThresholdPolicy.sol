// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.24;

import {Governed} from "../common/Governed.sol";
import {GovernanceLog} from "../common/GovernanceLog.sol";

/// @title ThresholdPolicy
/// @notice Classifies each proposal by the (target, selector) of its actions and returns the
///         quorum, approval rule and timelock delay of its operation class. A proposal with
///         several actions takes the strictest class among them (highest rank). Unknown actions
///         fall into the META class, which is the strictest.
contract ThresholdPolicy is Governed {
    error UnknownClass(uint8 cls);
    error InvalidParams();

    uint8 public constant MEMBERSHIP = 0;
    uint8 public constant VALIDATOR = 1;
    uint8 public constant ROLES = 2;
    uint8 public constant AUTH_RULES = 3;
    uint8 public constant TRUST = 4;
    uint8 public constant LEDGER = 5;
    uint8 public constant META = 6;
    uint8 public constant CLASS_COUNT = 7;

    struct ClassParams {
        uint16 quorumBps; // participation (for + against + abstain) / members at snapshot
        uint16 approvalBps; // required share of `for`
        bool approvalOfMembers; // true: share of all members; false: share of votes cast (for+against)
        uint32 delay; // timelock, seconds
        uint8 rank; // strictness for mixed proposals
        bool set;
    }

    ClassParams[7] internal _params;
    mapping(address => mapping(bytes4 => uint8)) internal _classOf; // stored as class + 1

    event ClassParamsSet(uint256 indexed seq, uint8 indexed cls, ClassParams params);
    event SelectorClassSet(uint256 indexed seq, address indexed target, bytes4 selector, uint8 cls);

    constructor(GovernanceLog log_) Governed(log_) {}

    // ------------------------------------------------------------------ configuration

    function bootstrapClassParams(uint8 cls, ClassParams calldata p) external onlyBootstrap {
        _setParams(cls, p, 0);
    }

    function bootstrapSelectors(address target, bytes4[] calldata selectors, uint8 cls) external onlyBootstrap {
        for (uint256 i = 0; i < selectors.length; ++i) {
            _setSelector(target, selectors[i], cls, 0);
        }
    }

    function setClassParams(uint8 cls, ClassParams calldata p) external onlyGovernance {
        _setParams(cls, p, log.next());
    }

    function setSelectorClass(address target, bytes4 selector, uint8 cls) external onlyGovernance {
        _setSelector(target, selector, cls, log.next());
    }

    // ------------------------------------------------------------------ views

    function classOf(address target, bytes4 selector) public view returns (uint8) {
        uint8 c = _classOf[target][selector];
        return c == 0 ? META : c - 1;
    }

    function params(uint8 cls) public view returns (ClassParams memory) {
        if (cls >= CLASS_COUNT) revert UnknownClass(cls);
        return _params[cls];
    }

    function classify(address[] calldata targets, bytes[] calldata calldatas) external view returns (uint8 cls) {
        uint8 bestRank = 0;
        bool first = true;
        for (uint256 i = 0; i < targets.length; ++i) {
            bytes4 sel = calldatas[i].length >= 4 ? bytes4(calldatas[i][:4]) : bytes4(0);
            uint8 c = classOf(targets[i], sel);
            uint8 r = _params[c].rank;
            if (first || r > bestRank) {
                cls = c;
                bestRank = r;
                first = false;
            }
        }
        if (first) cls = META;
    }

    // ------------------------------------------------------------------ internal

    function _setParams(uint8 cls, ClassParams calldata p, uint256 seq) internal {
        if (cls >= CLASS_COUNT) revert UnknownClass(cls);
        if (p.quorumBps > 10_000 || p.approvalBps > 10_000 || p.approvalBps < 5_001) revert InvalidParams();
        _params[cls] = ClassParams(p.quorumBps, p.approvalBps, p.approvalOfMembers, p.delay, p.rank, true);
        emit ClassParamsSet(seq, cls, _params[cls]);
    }

    function _setSelector(address target, bytes4 selector, uint8 cls, uint256 seq) internal {
        if (cls >= CLASS_COUNT) revert UnknownClass(cls);
        _classOf[target][selector] = cls + 1;
        emit SelectorClassSet(seq, target, selector, cls);
    }
}
