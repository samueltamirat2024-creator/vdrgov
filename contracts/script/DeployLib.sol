// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.24;

import {GovernanceLog} from "../src/common/GovernanceLog.sol";
import {MemberRegistry} from "../src/registries/MemberRegistry.sol";
import {AuthRuleRegistry} from "../src/registries/AuthRuleRegistry.sol";
import {TrustRegistry} from "../src/registries/TrustRegistry.sol";
import {LedgerConfigRegistry, IMemberCount} from "../src/registries/LedgerConfigRegistry.sol";
import {ThresholdPolicy} from "../src/governance/ThresholdPolicy.sol";
import {GuardianModule} from "../src/governance/GuardianModule.sol";
import {VDRGovernor} from "../src/governance/VDRGovernor.sol";

/// @notice Shared deployment logic for the Foundry script and the test suite.
abstract contract DeployLib {
    struct GenesisMember {
        string did;
        address admin;
        address agent;
        string agentDid;
        string agentVerkey;
    }

    struct Config {
        GenesisMember[] members;
        address[] guardians;
        uint32 guardianThreshold;
        uint8 indyThreshold;
        uint48 votingDelay; // blocks
        uint32 votingPeriod; // blocks
        uint32[7] delays; // seconds per class: MEMBERSHIP..META
    }

    struct Deployment {
        GovernanceLog log;
        MemberRegistry members;
        AuthRuleRegistry rules;
        TrustRegistry trust;
        LedgerConfigRegistry ledger;
        ThresholdPolicy policy;
        GuardianModule guardian;
        VDRGovernor governor;
    }

    /// @param operator the account that sends the deployment calls (test contract or broadcaster).
    function _deploy(Config memory c, address operator) internal returns (Deployment memory d) {
        d.log = new GovernanceLog(operator);
        d.members = new MemberRegistry(d.log);
        d.rules = new AuthRuleRegistry(d.log);
        d.trust = new TrustRegistry(d.log);
        d.ledger = new LedgerConfigRegistry(d.log, c.indyThreshold, IMemberCount(address(d.members)));
        d.policy = new ThresholdPolicy(d.log);

        address[] memory gTargets = new address[](2);
        bytes4[] memory gSelectors = new bytes4[](2);
        gTargets[0] = address(d.members);
        gSelectors[0] = MemberRegistry.freezeDid.selector;
        gTargets[1] = address(d.trust);
        gSelectors[1] = TrustRegistry.freezeIssuer.selector;
        d.guardian = new GuardianModule(d.log, c.guardians, c.guardianThreshold, gTargets, gSelectors);

        d.log.setWriter(address(d.members), true);
        d.log.setWriter(address(d.rules), true);
        d.log.setWriter(address(d.trust), true);
        d.log.setWriter(address(d.ledger), true);
        d.log.setWriter(address(d.policy), true);
        d.log.setWriter(address(d.guardian), true);

        for (uint256 i = 0; i < c.members.length; ++i) {
            GenesisMember memory m = c.members[i];
            d.members.bootstrapOrganization(m.did, m.admin, m.agent, m.agentDid, m.agentVerkey);
        }

        _configurePolicy(d, c);

        d.governor = new VDRGovernor(d.members, d.policy, c.votingDelay, c.votingPeriod);

        d.members.bind(address(d.governor), address(d.guardian));
        d.trust.bind(address(d.governor), address(d.guardian));
        d.rules.bind(address(d.governor), address(0));
        d.ledger.bind(address(d.governor), address(0));
        d.policy.bind(address(d.governor), address(0));
        d.guardian.bind(address(d.governor), address(0));
        d.log.lock();
    }

    function _configurePolicy(Deployment memory d, Config memory c) internal {
        ThresholdPolicy p = d.policy;
        // quorum 50% everywhere; two-thirds of members for structural changes (6666 bps equals
        // ceil(2N/3) votes for every N below 5000), simple majority
        // of votes cast for roles and trust registry. Ranks order strictness for mixed proposals.
        p.bootstrapClassParams(p.MEMBERSHIP(), _cp(5000, 6666, true, c.delays[0], 3));
        p.bootstrapClassParams(p.VALIDATOR(), _cp(5000, 6666, true, c.delays[1], 3));
        p.bootstrapClassParams(p.ROLES(), _cp(5000, 5001, false, c.delays[2], 1));
        p.bootstrapClassParams(p.AUTH_RULES(), _cp(5000, 6666, true, c.delays[3], 5));
        p.bootstrapClassParams(p.TRUST(), _cp(5000, 5001, false, c.delays[4], 0));
        p.bootstrapClassParams(p.LEDGER(), _cp(5000, 6666, true, c.delays[5], 4));
        p.bootstrapClassParams(p.META(), _cp(5000, 6666, true, c.delays[6], 6));

        bytes4[] memory s = new bytes4[](4);
        s[0] = MemberRegistry.admitOrganization.selector;
        s[1] = MemberRegistry.setOrganizationStatus.selector;
        s[2] = MemberRegistry.setOrganizationAdmin.selector;
        s[3] = MemberRegistry.setAgent.selector;
        p.bootstrapSelectors(address(d.members), s, p.MEMBERSHIP());

        s = new bytes4[](2);
        s[0] = MemberRegistry.addNode.selector;
        s[1] = MemberRegistry.removeNode.selector;
        p.bootstrapSelectors(address(d.members), s, p.VALIDATOR());

        s = new bytes4[](4);
        s[0] = MemberRegistry.grantRole.selector;
        s[1] = MemberRegistry.revokeRole.selector;
        s[2] = MemberRegistry.confirmDidSuspension.selector;
        s[3] = MemberRegistry.liftDidSuspension.selector;
        p.bootstrapSelectors(address(d.members), s, p.ROLES());

        s = new bytes4[](2);
        s[0] = AuthRuleRegistry.setRule.selector;
        s[1] = AuthRuleRegistry.removeRule.selector;
        p.bootstrapSelectors(address(d.rules), s, p.AUTH_RULES());

        s = new bytes4[](4);
        s[0] = TrustRegistry.accreditIssuer.selector;
        s[1] = TrustRegistry.setIssuerStatus.selector;
        s[2] = TrustRegistry.approveSchema.selector;
        s[3] = TrustRegistry.withdrawSchema.selector;
        p.bootstrapSelectors(address(d.trust), s, p.TRUST());

        s = new bytes4[](4);
        s[0] = LedgerConfigRegistry.setIndyThreshold.selector;
        s[1] = LedgerConfigRegistry.setPoolConfig.selector;
        s[2] = LedgerConfigRegistry.setTaa.selector;
        s[3] = LedgerConfigRegistry.scheduleUpgrade.selector;
        p.bootstrapSelectors(address(d.ledger), s, p.LEDGER());
        // Everything else (policy, guardian rotation, emergency bound, governor settings) is META.
    }

    function _cp(uint16 q, uint16 a, bool ofMembers, uint32 delay, uint8 rank)
        internal
        pure
        returns (ThresholdPolicy.ClassParams memory)
    {
        return ThresholdPolicy.ClassParams(q, a, ofMembers, delay, rank, true);
    }
}
