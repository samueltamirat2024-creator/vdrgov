#!/usr/bin/env bash
# Bring up the full VDRGov testbed on one Docker host.
#   ./up.sh [n_orgs]       (default 5; the compose file defines 5 agent services)
# Requires: docker compose, forge, python3 with ../agent installed (pip install -e ../agent).
set -euo pipefail
cd "$(dirname "$0")"
N="${1:-5}"
TB="$PWD/local"
export PYTHONPATH="$PWD/../agent${PYTHONPATH:+:$PYTHONPATH}"

echo "== 1. testbed configuration ($N organizations)"
python3 -m vdrgov.testbed generate --orgs "$N" --out "$TB"
python3 -m vdrgov.cli indy-genesis-domain --testbed "$TB" > "$TB/vdrgov_trustees.jsonl"

echo "== 2. Besu QBFT network"
./docker/besu/generate.sh "$TB"
(cd docker && docker compose up -d besu1 besu2 besu3 besu4)
until curl -sf -X POST -H 'Content-Type: application/json' \
  --data '{"jsonrpc":"2.0","method":"eth_blockNumber","params":[],"id":1}' http://127.0.0.1:8545 >/dev/null; do sleep 2; done

echo "== 3. deploy VDRGov contracts"
(cd ../contracts && forge build -q)
python3 -m vdrgov.testbed deploy --config "$TB" --rpc http://127.0.0.1:8545

echo "== 4. Indy pool"
(cd docker && docker compose up -d --build indy1 indy2 indy3 indy4)
sleep 20

echo "== 5. Indy bootstrap: governance AUTH_RULEs = M agent signatures, demote default trustee"
(cd docker && docker compose run --rm agent-org1 bootstrap-indy --testbed /testbed --genesis /shared/pool_transactions_genesis)

echo "== 6. relay and Governance Agents"
(cd docker && docker compose up -d --build relay agent-org1 agent-org2 agent-org3 agent-org4 agent-org5)
echo "Testbed up. Governance chain RPC: http://127.0.0.1:8545  Relay: http://127.0.0.1:8710"
