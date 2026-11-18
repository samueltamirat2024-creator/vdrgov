// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.24;

import {VDRGovTestBase} from "./Base.t.sol";
import {MemberRegistry} from "../src/registries/MemberRegistry.sol";
import {TrustRegistry} from "../src/registries/TrustRegistry.sol";
import {GuardianModule} from "../src/governance/GuardianModule.sol";
import {Governed} from "../src/common/Governed.sol";
import {StatusLib} from "../src/common/StatusLib.sol";

contract EmergencyTest is VDRGovTestBase {
    string internal constant ENDORSER = "did:indy:vdrgov:endorser1";
    string internal constant ISSUER = "did:indy:vdrgov:issuer1";
    bytes32 internal endorserHash = keccak256(bytes(ENDORSER));
    bytes32 internal issuerHash = keccak256(bytes(ISSUER));
    bytes32 internal schemaHash = keccak256(bytes("schema:degree:1.0"));

    function setUp() public override {
        super.setUp();
        _pass(address(d.members), abi.encodeCall(MemberRegistry.grantRole, (ENDORSER, "vk", 3, 1)), "grant");
        _pass(address(d.trust), abi.encodeCall(TrustRegistry.approveSchema, ("schema:degree:1.0")), "schema");
        _pass(
            address(d.trust),
            abi.encodeCall(TrustRegistry.accreditIssuer, (ISSUER, 1, new bytes32[](0))),
            "accredit"
        );
    }

    function _guardianRun(address target, bytes memory data) internal returns (bytes32 id) {
        vm.prank(guardians[0]);
        id = d.guardian.propose(target, data);
        vm.prank(guardians[1]);
        d.guardian.approve(id);
        vm.prank(guardians[2]);
        d.guardian.approve(id);
        vm.prank(guardians[0]);
        d.guardian.execute(id);
    }

    function test_guardianFreezeWithinBoundAndExpiry() public {
        uint64 until = uint64(vm.getBlockTimestamp() + 72 hours);
        _guardianRun(address(d.members), abi.encodeCall(MemberRegistry.freezeDid, (endorserHash, until)));
        assertEq(d.members.effectiveRole(endorserHash), 0);
        vm.warp(until);
        assertEq(d.members.effectiveRole(endorserHash), 3, "freeze must lapse without DAO confirmation");
    }

    function test_guardianCannotExceedBound() public {
        uint64 until = uint64(vm.getBlockTimestamp() + 72 hours + 1);
        vm.prank(guardians[0]);
        bytes32 id = d.guardian.propose(address(d.members), abi.encodeCall(MemberRegistry.freezeDid, (endorserHash, until)));
        vm.prank(guardians[1]);
        d.guardian.approve(id);
        vm.prank(guardians[2]);
        d.guardian.approve(id);
        vm.prank(guardians[0]);
        vm.expectRevert(); // SuspensionTooLong bubbles up through CallFailed
        d.guardian.execute(id);
    }

    function test_guardianCannotGrant() public {
        vm.prank(guardians[0]);
        vm.expectRevert(
            abi.encodeWithSelector(
                GuardianModule.ActionNotAllowed.selector, address(d.members), MemberRegistry.grantRole.selector
            )
        );
        d.guardian.propose(address(d.members), abi.encodeCall(MemberRegistry.grantRole, ("did:x", "vk", 3, 1)));
    }

    function test_guardianNeedsThreshold() public {
        vm.prank(guardians[0]);
        bytes32 id = d.guardian.propose(
            address(d.members), abi.encodeCall(MemberRegistry.freezeDid, (endorserHash, uint64(vm.getBlockTimestamp() + 1 hours)))
        );
        vm.prank(guardians[1]);
        d.guardian.approve(id);
        vm.prank(guardians[0]);
        vm.expectRevert(abi.encodeWithSelector(GuardianModule.NotEnoughApprovals.selector, 2, 3));
        d.guardian.execute(id);
    }

    function test_singleGuardianCannotCallRegistryDirectly() public {
        vm.prank(guardians[0]);
        vm.expectRevert(abi.encodeWithSelector(Governed.NotGuardian.selector, guardians[0]));
        d.members.freezeDid(endorserHash, uint64(vm.getBlockTimestamp() + 1 hours));
    }

    function test_daoConfirmsSuspension() public {
        _guardianRun(
            address(d.members),
            abi.encodeCall(MemberRegistry.freezeDid, (endorserHash, uint64(vm.getBlockTimestamp() + 72 hours)))
        );
        _pass(address(d.members), abi.encodeCall(MemberRegistry.confirmDidSuspension, (endorserHash)), "confirm");
        vm.warp(vm.getBlockTimestamp() + 30 days);
        assertEq(d.members.effectiveRole(endorserHash), 0, "confirmed suspension must not lapse");
        _pass(address(d.members), abi.encodeCall(MemberRegistry.liftDidSuspension, (endorserHash)), "lift");
        assertEq(d.members.effectiveRole(endorserHash), 3);
    }

    function test_rotationVoidsPendingActions() public {
        vm.prank(guardians[0]);
        bytes32 id = d.guardian.propose(
            address(d.members), abi.encodeCall(MemberRegistry.freezeDid, (endorserHash, uint64(vm.getBlockTimestamp() + 1 hours)))
        );
        address[] memory fresh = new address[](3);
        fresh[0] = guardians[0];
        fresh[1] = guardians[1];
        fresh[2] = guardians[2];
        _pass(address(d.guardian), abi.encodeCall(GuardianModule.setCommittee, (fresh, 2)), "rotate");
        vm.prank(guardians[1]);
        vm.expectRevert(abi.encodeWithSelector(GuardianModule.UnknownAction.selector, id));
        d.guardian.approve(id);
    }

    // ------------------------------------------------------------------ verifier history (WP4)

    function test_historicalIssuerAuthorization() public {
        vm.roll(vm.getBlockNumber() + 1);
        uint256 b1 = vm.getBlockNumber();
        uint256 t1 = vm.getBlockTimestamp();
        vm.roll(vm.getBlockNumber() + 1);

        uint64 until = uint64(vm.getBlockTimestamp() + 48 hours);
        _guardianRun(address(d.trust), abi.encodeCall(TrustRegistry.freezeIssuer, (issuerHash, until)));
        uint256 b2 = vm.getBlockNumber();
        uint256 t2 = vm.getBlockTimestamp();
        vm.roll(vm.getBlockNumber() + 1);

        assertTrue(d.trust.isAuthorizedAt(issuerHash, schemaHash, b1, t1), "authorized before freeze");
        assertFalse(d.trust.isAuthorizedAt(issuerHash, schemaHash, b2, t2), "not authorized while frozen");

        vm.warp(until + 1);
        vm.roll(vm.getBlockNumber() + 1);
        assertTrue(d.trust.isAuthorizedAt(issuerHash, schemaHash, vm.getBlockNumber() - 1, vm.getBlockTimestamp()));

        _pass(address(d.trust), abi.encodeCall(TrustRegistry.setIssuerStatus, (issuerHash, StatusLib.REVOKED)), "revoke");
        vm.roll(vm.getBlockNumber() + 1);
        assertFalse(d.trust.isAuthorizedAt(issuerHash, schemaHash, vm.getBlockNumber() - 1, vm.getBlockTimestamp()));
        // history before revocation is unchanged
        assertTrue(d.trust.isAuthorizedAt(issuerHash, schemaHash, b1, t1));
    }

    function test_withdrawnSchemaFailsCheck() public {
        _pass(address(d.trust), abi.encodeCall(TrustRegistry.withdrawSchema, (schemaHash)), "withdraw");
        vm.roll(vm.getBlockNumber() + 1);
        assertFalse(d.trust.isAuthorizedAt(issuerHash, schemaHash, vm.getBlockNumber() - 1, vm.getBlockTimestamp()));
        assertTrue(d.trust.isAuthorizedAt(issuerHash, bytes32(0), vm.getBlockNumber() - 1, vm.getBlockTimestamp()));
    }

    function test_roleHistory() public {
        vm.roll(vm.getBlockNumber() + 1);
        uint256 b1 = vm.getBlockNumber() - 1;
        _pass(address(d.members), abi.encodeCall(MemberRegistry.revokeRole, (ENDORSER)), "revoke");
        vm.roll(vm.getBlockNumber() + 1);
        (uint8 r1,,) = d.members.roleAt(endorserHash, b1);
        (uint8 r2, uint8 s2,) = d.members.roleAt(endorserHash, vm.getBlockNumber() - 1);
        assertEq(r1, 3);
        assertEq(r2, 0);
        assertEq(s2, StatusLib.REVOKED);
    }

    function test_guardianCannotChainFreezes() public {
        uint64 until = uint64(vm.getBlockTimestamp() + 72 hours);
        _guardianRun(address(d.members), abi.encodeCall(MemberRegistry.freezeDid, (endorserHash, until)));
        // a second freeze before the cooling period has passed is refused
        vm.warp(until - 1);
        vm.prank(guardians[0]);
        bytes32 id = d.guardian.propose(
            address(d.members), abi.encodeCall(MemberRegistry.freezeDid, (endorserHash, uint64(until + 72 hours)))
        );
        vm.prank(guardians[1]);
        d.guardian.approve(id);
        vm.prank(guardians[2]);
        d.guardian.approve(id);
        vm.prank(guardians[0]);
        vm.expectRevert(); // FreezeCoolingDown, wrapped in CallFailed
        d.guardian.execute(id);
        // allowed again once the cooling period (one more emergency bound) has passed
        vm.warp(until + 72 hours);
        _guardianRun(
            address(d.members),
            abi.encodeCall(MemberRegistry.freezeDid, (endorserHash, uint64(vm.getBlockTimestamp() + 1 hours)))
        );
        assertEq(d.members.effectiveRole(endorserHash), 0);
    }
}
