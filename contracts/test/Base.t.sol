// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {IGovernor} from "@openzeppelin/contracts/governance/IGovernor.sol";
import {DeployLib} from "../script/DeployLib.sol";

abstract contract VDRGovTestBase is Test, DeployLib {
    uint256 internal constant N = 5;
    Deployment internal d;
    address[] internal admins;
    address[] internal guardians;

    uint32 internal constant D_MEMBERSHIP = 1 days;
    uint32 internal constant D_VALIDATOR = 1 days;
    uint32 internal constant D_ROLES = 1 days;
    uint32 internal constant D_AUTH = 3 days;
    uint32 internal constant D_TRUST = 1 hours;
    uint32 internal constant D_LEDGER = 2 days;
    uint32 internal constant D_META = 3 days;

    function setUp() public virtual {
        vm.warp(1_700_000_000);
        vm.roll(100);
        Config memory c;
        c.members = new GenesisMember[](N);
        for (uint256 i = 0; i < N; ++i) {
            address a = makeAddr(string.concat("admin", vm.toString(i)));
            admins.push(a);
            c.members[i] = GenesisMember(
                string.concat("did:indy:vdrgov:org", vm.toString(i)),
                a,
                makeAddr(string.concat("agent", vm.toString(i))),
                string.concat("AgentDid", vm.toString(i)),
                string.concat("AgentVerkey", vm.toString(i))
            );
        }
        for (uint256 i = 0; i < 5; ++i) {
            guardians.push(makeAddr(string.concat("guardian", vm.toString(i))));
        }
        c.guardians = guardians;
        c.guardianThreshold = 3;
        c.indyThreshold = 4; // ceil(2N/3)
        c.votingDelay = 1;
        c.votingPeriod = 20;
        c.delays = [D_MEMBERSHIP, D_VALIDATOR, D_ROLES, D_AUTH, D_TRUST, D_LEDGER, D_META];
        d = _deploy(c, address(this));
        vm.roll(vm.getBlockNumber() + 1); // genesis votes become "past" for the first proposal
    }

    // ------------------------------------------------------------------ helpers

    function _one(address target, bytes memory data)
        internal
        pure
        returns (address[] memory t, uint256[] memory v, bytes[] memory c)
    {
        t = new address[](1);
        v = new uint256[](1);
        c = new bytes[](1);
        t[0] = target;
        c[0] = data;
    }

    function _propose(address[] memory t, uint256[] memory v, bytes[] memory c, string memory desc)
        internal
        returns (uint256 id)
    {
        vm.prank(admins[0]);
        id = d.governor.propose(t, v, c, desc);
    }

    /// @param forCount number of admins (from index 0) voting for
    /// @param againstCount number of following admins voting against
    function _vote(uint256 id, uint256 forCount, uint256 againstCount) internal {
        vm.roll(vm.getBlockNumber() + d.governor.votingDelay() + 1);
        for (uint256 i = 0; i < forCount; ++i) {
            vm.prank(admins[i]);
            d.governor.castVote(id, 1);
        }
        for (uint256 i = forCount; i < forCount + againstCount; ++i) {
            vm.prank(admins[i]);
            d.governor.castVote(id, 0);
        }
        vm.roll(vm.getBlockNumber() + d.governor.votingPeriod() + 1);
    }

    function _queueAndExecute(address[] memory t, uint256[] memory v, bytes[] memory c, string memory desc)
        internal
    {
        bytes32 dh = keccak256(bytes(desc));
        uint256 id = d.governor.queue(t, v, c, dh);
        vm.warp(d.governor.proposalEta(id));
        d.governor.execute(t, v, c, dh);
    }

    /// Full lifecycle with 4 of 5 in favour.
    function _pass(address target, bytes memory data, string memory desc) internal returns (uint256 id) {
        (address[] memory t, uint256[] memory v, bytes[] memory c) = _one(target, data);
        id = _propose(t, v, c, desc);
        _vote(id, 4, 0);
        assertEq(uint8(d.governor.state(id)), uint8(IGovernor.ProposalState.Succeeded), "not succeeded");
        _queueAndExecute(t, v, c, desc);
        assertEq(uint8(d.governor.state(id)), uint8(IGovernor.ProposalState.Executed), "not executed");
    }
}
