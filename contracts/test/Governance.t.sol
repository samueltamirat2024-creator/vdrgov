// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.24;

import {IGovernor} from "@openzeppelin/contracts/governance/IGovernor.sol";
import {VDRGovTestBase} from "./Base.t.sol";
import {MemberRegistry} from "../src/registries/MemberRegistry.sol";
import {AuthRuleRegistry} from "../src/registries/AuthRuleRegistry.sol";
import {TrustRegistry} from "../src/registries/TrustRegistry.sol";
import {ThresholdPolicy} from "../src/governance/ThresholdPolicy.sol";
import {LedgerConfigRegistry} from "../src/registries/LedgerConfigRegistry.sol";
import {VDRGovernor} from "../src/governance/VDRGovernor.sol";
import {Governed} from "../src/common/Governed.sol";

contract GovernanceTest is VDRGovTestBase {
    function _admitData(string memory did, address admin) internal pure returns (bytes memory) {
        return abi.encodeCall(MemberRegistry.admitOrganization, (did, admin, address(0xA6), "NewAgentDid", "NewVerkey"));
    }

    function test_genesis() public view {
        assertEq(d.members.activeOrganizationCount(), N);
        assertEq(d.members.getVotes(admins[0]), 1);
        assertEq(d.members.getPastTotalSupply(vm.getBlockNumber() - 1), N);
        assertEq(d.ledger.indyThreshold(), 4);
        assertEq(d.log.seq(), N); // one sequence number per genesis admission
        assertTrue(d.log.locked());
    }

    function test_admitOrganizationThroughDao() public {
        address newAdmin = makeAddr("newAdmin");
        _pass(address(d.members), _admitData("did:indy:vdrgov:org5", newAdmin), "admit org5");
        assertEq(d.members.orgOfAdmin(newAdmin), N + 1);
        assertEq(d.members.getVotes(newAdmin), 1);
        assertEq(d.members.activeOrganizationCount(), N + 1);
    }

    /// A member admitted while a proposal is open holds no vote on that proposal.
    function test_lateMemberHasNoVoteOnOpenProposal() public {
        address newAdmin = makeAddr("newAdmin");
        (address[] memory t, uint256[] memory v, bytes[] memory c) =
            _one(address(d.members), _admitData("did:indy:vdrgov:org5", newAdmin));
        uint256 admitId = _propose(t, v, c, "admit org5");
        _vote(admitId, 4, 0);
        bytes32 dh = keccak256(bytes("admit org5"));
        uint256 qid = d.governor.queue(t, v, c, dh);

        // A second proposal is created while the admission waits in the timelock.
        (address[] memory t2, uint256[] memory v2, bytes[] memory c2) =
            _one(address(d.trust), abi.encodeCall(TrustRegistry.approveSchema, ("schema:1")));
        uint256 openId = _propose(t2, v2, c2, "approve schema");

        // Admission executes after the open proposal's snapshot block.
        vm.roll(d.governor.proposalSnapshot(openId) + 1);
        vm.warp(d.governor.proposalEta(qid));
        d.governor.execute(t, v, c, dh);
        assertEq(d.members.getVotes(newAdmin), 1);

        assertEq(d.governor.getVotes(newAdmin, d.governor.proposalSnapshot(openId)), 0);
        vm.prank(newAdmin);
        d.governor.castVote(openId, 1);
        (, uint256 forVotes,) = d.governor.proposalVotes(openId);
        assertEq(forVotes, 0, "late member's vote must weigh zero");
    }

    function test_rolesUseSimpleMajorityOfVotesCast() public {
        bytes memory data = abi.encodeCall(MemberRegistry.grantRole, ("did:indy:vdrgov:e1", "vk", 3, 1));
        (address[] memory t, uint256[] memory v, bytes[] memory c) = _one(address(d.members), data);
        uint256 id = _propose(t, v, c, "grant endorser");
        _vote(id, 3, 2);
        assertEq(uint8(d.governor.state(id)), uint8(IGovernor.ProposalState.Succeeded));
        assertEq(d.governor.proposalSnapshotParams(id).cls, d.policy.ROLES());
    }

    function test_authRuleNeedsTwoThirdsOfMembers() public {
        bytes memory data =
            abi.encodeCall(AuthRuleRegistry.setRule, ("101", "ADD", "*", "", "*", 3, 1, false));
        (address[] memory t, uint256[] memory v, bytes[] memory c) = _one(address(d.rules), data);
        uint256 id = _propose(t, v, c, "schema writes need endorser");
        _vote(id, 3, 0); // 3/5 = 60% < 66.67%
        assertEq(uint8(d.governor.state(id)), uint8(IGovernor.ProposalState.Defeated));

        uint256 id2 = _propose(t, v, c, "schema writes need endorser (2)");
        _vote(id2, 4, 0);
        assertEq(uint8(d.governor.state(id2)), uint8(IGovernor.ProposalState.Succeeded));
    }

    function test_quorumIsEnforced() public {
        (address[] memory t, uint256[] memory v, bytes[] memory c) =
            _one(address(d.trust), abi.encodeCall(TrustRegistry.approveSchema, ("schema:1")));
        uint256 id = _propose(t, v, c, "approve schema");
        _vote(id, 2, 0); // 40% participation < 50%
        assertEq(uint8(d.governor.state(id)), uint8(IGovernor.ProposalState.Defeated));
    }

    function test_timelockCannotBeSkipped() public {
        (address[] memory t, uint256[] memory v, bytes[] memory c) =
            _one(address(d.trust), abi.encodeCall(TrustRegistry.approveSchema, ("schema:1")));
        uint256 id = _propose(t, v, c, "approve schema");
        _vote(id, 4, 0);
        bytes32 dh = keccak256(bytes("approve schema"));

        vm.expectRevert(abi.encodeWithSelector(VDRGovernor.NotQueued.selector, id));
        d.governor.execute(t, v, c, dh);

        d.governor.queue(t, v, c, dh);
        uint256 eta = d.governor.proposalEta(id);
        assertEq(eta, vm.getBlockTimestamp() + D_TRUST);
        vm.expectRevert(abi.encodeWithSelector(VDRGovernor.TimelockNotElapsed.selector, id, eta));
        d.governor.execute(t, v, c, dh);

        vm.warp(eta);
        d.governor.execute(t, v, c, dh);
    }

    function test_mixedProposalTakesStrictestClass() public {
        address[] memory t = new address[](2);
        uint256[] memory v = new uint256[](2);
        bytes[] memory c = new bytes[](2);
        t[0] = address(d.trust);
        c[0] = abi.encodeCall(TrustRegistry.approveSchema, ("schema:1"));
        t[1] = address(d.rules);
        c[1] = abi.encodeCall(AuthRuleRegistry.setRule, ("101", "ADD", "*", "", "*", 3, 1, false));
        uint256 id = _propose(t, v, c, "mixed");
        VDRGovernor.Snapshot memory s = d.governor.proposalSnapshotParams(id);
        assertEq(s.cls, d.policy.AUTH_RULES());
        assertEq(s.delay, D_AUTH);
    }

    function test_unknownActionIsMetaClass() public {
        (address[] memory t, uint256[] memory v, bytes[] memory c) =
            _one(address(d.members), abi.encodeCall(Governed.setMaxEmergencyDuration, (1 days)));
        uint256 id = _propose(t, v, c, "shorten emergency bound");
        assertEq(d.governor.proposalSnapshotParams(id).cls, d.policy.META());
    }

    function test_policyChangeDoesNotAffectOpenProposal() public {
        (address[] memory t, uint256[] memory v, bytes[] memory c) =
            _one(address(d.trust), abi.encodeCall(TrustRegistry.approveSchema, ("schema:1")));
        uint256 open = _propose(t, v, c, "approve schema");

        ThresholdPolicy.ClassParams memory strict = ThresholdPolicy.ClassParams(10_000, 10_000, true, 30 days, 0, true);
        _pass(address(d.policy), abi.encodeCall(ThresholdPolicy.setClassParams, (d.policy.TRUST(), strict)), "strict");

        assertEq(d.governor.proposalSnapshotParams(open).delay, D_TRUST);
        assertEq(d.policy.params(d.policy.TRUST()).delay, 30 days);
    }

    function test_registriesRejectDirectWrites() public {
        vm.prank(admins[0]);
        vm.expectRevert(abi.encodeWithSelector(Governed.NotGovernance.selector, admins[0]));
        d.members.grantRole("did:x", "vk", 3, 1);

        vm.expectRevert(abi.encodeWithSelector(Governed.NotGovernance.selector, address(this)));
        d.trust.approveSchema("schema:1");

        vm.expectRevert(abi.encodeWithSelector(Governed.NotGovernance.selector, address(this)));
        d.rules.setRule("1", "ADD", "role", "", "101", 0, 1, false);
    }

    function test_bootstrapClosedAfterBind() public {
        vm.expectRevert(Governed.AlreadyInitialised.selector);
        d.members.bootstrapOrganization("did:x", address(1), address(2), "a", "b");
    }

    function test_votesAreNotTransferable() public {
        vm.prank(admins[0]);
        vm.expectRevert(MemberRegistry.NotTransferable.selector);
        d.members.delegate(admins[1]);
        assertEq(d.members.delegates(admins[0]), admins[0]);
    }

    function test_trusteeRoleOnlyThroughAdmission() public {
        vm.prank(address(d.governor));
        vm.expectRevert(abi.encodeWithSelector(MemberRegistry.InvalidRole.selector, uint8(1)));
        d.members.grantRole("did:x", "vk", 1, 1);
    }

    function test_suspendedOrganizationLosesVote() public {
        _pass(address(d.members), abi.encodeCall(MemberRegistry.setOrganizationStatus, (5, 2)), "suspend org5");
        assertEq(d.members.getVotes(admins[4]), 0);
        assertEq(d.members.activeOrganizationCount(), N - 1);
    }

    function test_sequenceNumbersAreGapFree() public {
        uint256 before = d.log.seq();
        _pass(address(d.trust), abi.encodeCall(TrustRegistry.approveSchema, ("schema:1")), "s1");
        _pass(
            address(d.members), abi.encodeCall(MemberRegistry.grantRole, ("did:e", "vk", 3, 1)), "grant"
        );
        assertEq(d.log.seq(), before + 2);
    }

    function test_proposalActionsStoredForAgents() public {
        bytes memory data = abi.encodeCall(MemberRegistry.grantRole, ("did:e", "vk", 3, 1));
        uint256 id = _pass(address(d.members), data, "grant");
        (address[] memory t,, bytes[] memory c,) = d.governor.proposalDetails(id);
        assertEq(t[0], address(d.members));
        assertEq(keccak256(c[0]), keccak256(data));
    }

    function test_indyThresholdBoundedByActiveMembers() public {
        (address[] memory t, uint256[] memory v, bytes[] memory c) =
            _one(address(d.ledger), abi.encodeCall(LedgerConfigRegistry.setIndyThreshold, (6)));
        uint256 id = _propose(t, v, c, "M=6");
        _vote(id, 4, 0);
        bytes32 dh = keccak256(bytes("M=6"));
        d.governor.queue(t, v, c, dh);
        vm.warp(d.governor.proposalEta(id));
        vm.expectRevert(); // 6 > 5 active members
        d.governor.execute(t, v, c, dh);
        _pass(address(d.ledger), abi.encodeCall(LedgerConfigRegistry.setIndyThreshold, (5)), "M=5");
        assertEq(d.ledger.indyThreshold(), 5);
    }
}
