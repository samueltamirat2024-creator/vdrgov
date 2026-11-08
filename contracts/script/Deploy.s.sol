// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.24;

import {Script, console2} from "forge-std/Script.sol";
import {DeployLib} from "./DeployLib.sol";

/// @notice Deploys VDRGov from a JSON configuration (see config/vdrgov.example.json).
///   CONFIG=config/vdrgov.local.json forge script script/Deploy.s.sol --rpc-url $RPC --broadcast
/// Writes deployed addresses to deployments/<chainid>.json for the Governance Agents.
contract Deploy is Script, DeployLib {
    struct JsonMember {
        address admin;
        address agent;
        string agentDid;
        string agentVerkey;
        string did;
    }

    function run() external returns (Deployment memory d) {
        string memory json = vm.readFile(vm.envOr("CONFIG", string("config/vdrgov.example.json")));
        Config memory c;

        JsonMember[] memory jm = abi.decode(vm.parseJson(json, ".members"), (JsonMember[]));
        c.members = new GenesisMember[](jm.length);
        for (uint256 i = 0; i < jm.length; ++i) {
            c.members[i] = GenesisMember(jm[i].did, jm[i].admin, jm[i].agent, jm[i].agentDid, jm[i].agentVerkey);
        }
        c.guardians = vm.parseJsonAddressArray(json, ".guardian.members");
        c.guardianThreshold = uint32(vm.parseJsonUint(json, ".guardian.threshold"));
        c.indyThreshold = uint8(vm.parseJsonUint(json, ".indyThreshold"));
        c.votingDelay = uint48(vm.parseJsonUint(json, ".votingDelayBlocks"));
        c.votingPeriod = uint32(vm.parseJsonUint(json, ".votingPeriodBlocks"));
        uint256[] memory delays = vm.parseJsonUintArray(json, ".timelockSeconds");
        require(delays.length == 7, "timelockSeconds needs 7 entries");
        for (uint256 i = 0; i < 7; ++i) {
            c.delays[i] = uint32(delays[i]);
        }

        vm.startBroadcast();
        (, address operator,) = vm.readCallers();
        d = _deploy(c, operator);
        vm.stopBroadcast();

        string memory o = "deployment";
        vm.serializeAddress(o, "GovernanceLog", address(d.log));
        vm.serializeAddress(o, "MemberRegistry", address(d.members));
        vm.serializeAddress(o, "AuthRuleRegistry", address(d.rules));
        vm.serializeAddress(o, "TrustRegistry", address(d.trust));
        vm.serializeAddress(o, "LedgerConfigRegistry", address(d.ledger));
        vm.serializeAddress(o, "ThresholdPolicy", address(d.policy));
        vm.serializeAddress(o, "GuardianModule", address(d.guardian));
        vm.serializeUint(o, "deployBlock", block.number);
        vm.serializeUint(o, "genesisSeq", d.log.seq());
        string memory out = vm.serializeAddress(o, "VDRGovernor", address(d.governor));
        string memory path = string.concat("deployments/", vm.toString(block.chainid), ".json");
        vm.writeJson(out, path);
        console2.log("VDRGovernor", address(d.governor));
        console2.log("written", path);
    }
}
