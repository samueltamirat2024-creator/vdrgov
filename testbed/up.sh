#!/usr/bin/env bash
# Bring up the full VDRGov testbed on one Docker host.
#   ./up.sh [n_orgs]       (default 5; the compose file defines 5 agent services)
# Requires: docker compose, forge, python3 with ../agent installed (pip install -e ../agent).
# Start from a clean state: ./down.sh && rm -rf local
set -euo pipefail
cd "$(dirname "$0")"
N="${1:-5}"
TB="$PWD/local"
export PYTHONPATH="$PWD/../agent${PYTHONPATH:+:$PYTHONPATH}"
compose() { (cd docker && docker compose "$@"); }

if [ -n "$(compose ps -aq 2>/dev/null)" ]; then
  echo "A testbed is already running (new keys would not match it). Run ./down.sh first." >&2
  exit 1
fi

echo "== 1. testbed configuration ($N organizations)"
python3 -m vdrgov.testbed generate --orgs "$N" --out "$TB"
python3 -m vdrgov.cli indy-genesis-domain --testbed "$TB" > "$TB/vdrgov_trustees.jsonl"

echo "== 2. Besu QBFT network"
./docker/besu/generate.sh "$TB"
compose up -d besu1 besu2 besu3 besu4
until curl -sf -X POST -H 'Content-Type: application/json' \
  --data '{"jsonrpc":"2.0","method":"eth_blockNumber","params":[],"id":1}' http://127.0.0.1:8545 >/dev/null; do sleep 2; done

echo "== 3. deploy VDRGov contracts"
(cd ../contracts && forge build -q)
python3 -m vdrgov.testbed deploy --config "$TB" --rpc http://127.0.0.1:8545

echo "== 4. Indy pool"
# Rebuild the agent image now: `compose run` below would otherwise reuse a stale image from an
# earlier checkout (it does not build images that already exist).
compose build -q relay agent-org1 agent-org2 agent-org3 agent-org4 agent-org5
compose up -d --build indy1 indy2 indy3 indy4
compose run --rm agent-org1 wait-pool --testbed /testbed --genesis /shared/pool_transactions_genesis --timeout 300
compose cp indy1:/shared/pool_transactions_genesis "$TB/pool_transactions_genesis"   # for bench/ on the host

echo "== 5. Indy bootstrap: governance AUTH_RULEs = M agent signatures, demote default trustee"
compose run --rm agent-org1 bootstrap-indy --testbed /testbed --genesis /shared/pool_transactions_genesis \
  | tee "$TB/bootstrap.log"
if grep -qE "REJECT|REQNACK" "$TB/bootstrap.log" || ! grep -q " REPLY" "$TB/bootstrap.log"; then
  echo "Bootstrap: some operations were not accepted (see $TB/bootstrap.log)." >&2
  exit 1
fi

echo "== 6. relay and Governance Agents"
compose up -d --build relay agent-org1 agent-org2 agent-org3 agent-org4 agent-org5
for i in $(seq 1 30); do
  up=$(compose logs agent-org1 agent-org2 agent-org3 agent-org4 agent-org5 2>/dev/null | grep -c "starting as" || true)
  [ "$up" -ge 5 ] && break
  sleep 2
done
compose logs agent-org1 agent-org2 agent-org3 agent-org4 agent-org5 | grep "starting as" || true
if [ "${up:-0}" -lt 5 ]; then
  echo "Only $up of 5 agents started; check: (cd docker && docker compose logs agent-orgN)" >&2
  exit 1
fi
echo "Testbed up. Governance chain RPC: http://127.0.0.1:8545  Relay: http://127.0.0.1:8710"
echo "Pool genesis for bench/: $TB/pool_transactions_genesis"
