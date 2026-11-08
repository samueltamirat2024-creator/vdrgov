// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.24;

import {Checkpoints} from "@openzeppelin/contracts/utils/structs/Checkpoints.sol";

/// @title StatusLib
/// @notice Packs a status code and an emergency-freeze expiry into one checkpoint value so that
///         every registry keeps a full, block-indexed history (used by verifiers, WP4).
///
///         value = status (bits 0..7) | frozenUntil (bits 8..71)
///
///         A record is effective at time `ts` when status == ACTIVE and it is not frozen at `ts`.
///         A guardian freeze sets frozenUntil; it lapses by itself once `ts >= frozenUntil`.
library StatusLib {
    using Checkpoints for Checkpoints.Trace208;

    uint8 internal constant NONE = 0;
    uint8 internal constant ACTIVE = 1;
    uint8 internal constant SUSPENDED = 2; // suspended by a DAO decision, stays until lifted
    uint8 internal constant REVOKED = 3;

    function pack(uint8 status, uint64 frozenUntil) internal pure returns (uint208) {
        return uint208(status) | (uint208(frozenUntil) << 8);
    }

    function unpack(uint208 v) internal pure returns (uint8 status, uint64 frozenUntil) {
        status = uint8(v);
        frozenUntil = uint64(v >> 8);
    }

    function isEffective(uint208 v, uint256 ts) internal pure returns (bool) {
        (uint8 status, uint64 frozenUntil) = unpack(v);
        return status == ACTIVE && (frozenUntil == 0 || ts >= frozenUntil);
    }

    function write(Checkpoints.Trace208 storage t, uint8 status, uint64 frozenUntil) internal {
        t.push(uint48(block.number), pack(status, frozenUntil));
    }

    function current(Checkpoints.Trace208 storage t) internal view returns (uint208) {
        return t.latest();
    }

    /// @notice Value in force at the end of block `blockNumber`.
    function at(Checkpoints.Trace208 storage t, uint256 blockNumber) internal view returns (uint208) {
        return t.upperLookupRecent(uint48(blockNumber));
    }
}
