#!/usr/bin/env bash
# Generate a 4-validator QBFT network and pre-fund the testbed accounts (admins, agents,
# guardians, deployer) listed in ../../<testbed>/vdrgov.json.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
TESTBED="${1:?usage: generate.sh <testbed dir>}"
BESU_IMAGE="${BESU_IMAGE:-hyperledger/besu:26.11.0}"
rm -rf "$HERE/networkFiles" "$HERE/config.json"
python3 - "$TESTBED" "$HERE/qbftConfigFile.json" "$HERE/config.json" <<'PY'
import json, sys
from eth_account import Account
cfg = json.load(open(sys.argv[1] + "/vdrgov.json"))
base = json.load(open(sys.argv[2]))
keys = [cfg["deployerKey"], *cfg["guardianKeys"]]
agents = json.load(open(sys.argv[1] + "/agents.json"))
keys += [a["adminKey"] for a in agents] + [a["agentKey"] for a in agents]
for k in keys:
    base["genesis"]["alloc"][Account.from_key(k).address] = {"balance": "0x56BC75E2D63100000"}
json.dump(base, open(sys.argv[3], "w"), indent=2)
PY
docker run --rm -v "$HERE:/data" "$BESU_IMAGE" operator generate-blockchain-config \
  --config-file=/data/config.json --to=/data/networkFiles --private-key-file-name=key \
  || [ -f "$HERE/networkFiles/genesis.json" ]   # Besu can report "Output directory already exists" after writing the files (seen on Docker Desktop for macOS)
i=1
for d in "$HERE"/networkFiles/keys/*/; do
  mkdir -p "$HERE/node$i"; cp "$d"/key "$d"/key.pub "$HERE/node$i/"; i=$((i+1))
done
cp "$HERE/networkFiles/genesis.json" "$HERE/genesis.json"
echo "BOOTNODE=enode://$(sed 's/^0x//' "$HERE/node1/key.pub")@172.16.239.11:30303" > "$HERE/../.env"
echo "QBFT network generated in $HERE"
