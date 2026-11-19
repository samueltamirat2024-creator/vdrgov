#!/usr/bin/env bash
# Bring up the full VDRGov testbed on one Docker host.
#   ./up.sh [n_orgs [indy_nodes]]   (default 5 4): 4 Besu validators, the Indy pool, relay, n_orgs agents
# Environment: AGENT_POLL (agent poll interval in s, default 1); BEFORE_BOOTSTRAP (shell command run
# from the repository root once the Indy pool is up, before VDRGov takes it over: the E4 baseline).
# Requires: docker compose, forge, python3 with ../agent installed (pip install -e ../agent).
# Start from a clean state: ./down.sh && rm -rf local
set -euo pipefail
cd "$(dirname "$0")"
N="${1:-5}"
K="${2:-4}"
TB="$PWD/local"
export PYTHONPATH="$PWD/../agent${PYTHONPATH:+:$PYTHONPATH}"
# foundryup installs to ~/.foundry/bin and adds it to PATH only in ~/.bashrc, which non-interactive
# shells (ssh host cmd, cron, bench/e6_scale.py) do not read.
if ! command -v forge >/dev/null && [ -x "$HOME/.foundry/bin/forge" ]; then export PATH="$HOME/.foundry/bin:$PATH"; fi
command -v forge >/dev/null || { echo "forge not found (install Foundry: foundryup)" >&2; exit 1; }
compose() { (cd docker && docker compose "$@"); }
AGENTS=$(for i in $(seq 1 "$N"); do printf 'agent-org%s ' "$i"; done)
INDY=$(for i in $(seq 1 "$K"); do printf 'indy%s ' "$i"; done)

# Compose project "docker" (the directory name); checked without compose files, which may be stale.
if [ -n "$(docker ps -aq --filter label=com.docker.compose.project=docker)" ]; then
  echo "A testbed is already running (new keys would not match it). Run ./down.sh first." >&2
  exit 1
fi

echo "== 1. testbed configuration ($N organizations, $K Indy nodes)"
python3 -m vdrgov.testbed generate --orgs "$N" --out "$TB"
python3 -m vdrgov.cli indy-genesis-domain --testbed "$TB" > "$TB/vdrgov_trustees.jsonl"
python3 -m vdrgov.testbed compose-agents --orgs "$N" --indy-nodes "$K" --poll "${AGENT_POLL:-1}" --out docker/agents.yml

echo "== 2. Besu QBFT network"
./docker/besu/generate.sh "$TB"                      # writes docker/.env (BOOTNODE)
echo "COMPOSE_FILE=docker-compose.yml:agents.yml" >> docker/.env
compose up -d besu1 besu2 besu3 besu4
until curl -sf -X POST -H 'Content-Type: application/json' \
  --data '{"jsonrpc":"2.0","method":"eth_blockNumber","params":[],"id":1}' http://127.0.0.1:8545 >/dev/null; do sleep 2; done

echo "== 3. deploy VDRGov contracts"
(cd ../contracts && forge build -q)
python3 -m vdrgov.testbed deploy --config "$TB" --rpc http://127.0.0.1:8545

echo "== 4. Indy pool"
# Rebuild the agent image now: `compose run` below would otherwise reuse a stale image from an
# earlier checkout (it does not build images that already exist).
compose build -q relay $AGENTS
compose up -d --build $INDY
compose run --rm agent-org1 wait-pool --testbed /testbed --genesis /shared/pool_transactions_genesis --timeout 900
compose cp indy1:/shared/pool_transactions_genesis "$TB/pool_transactions_genesis"   # for bench/ on the host

if [ -n "${BEFORE_BOOTSTRAP:-}" ]; then
  echo "== 4b. before bootstrap: $BEFORE_BOOTSTRAP"
  (cd .. && bash -c "$BEFORE_BOOTSTRAP")
fi

echo "== 5. Indy bootstrap: governance AUTH_RULEs = M agent signatures, demote default trustee"
compose run --rm agent-org1 bootstrap-indy --testbed /testbed --genesis /shared/pool_transactions_genesis \
  | tee "$TB/bootstrap.log"
if grep -qE "REJECT|REQNACK" "$TB/bootstrap.log" || ! grep -q " REPLY" "$TB/bootstrap.log"; then
  echo "Bootstrap: some operations were not accepted (see $TB/bootstrap.log)." >&2
  exit 1
fi

echo "== 6. relay and $N Governance Agents"
compose up -d relay $AGENTS
up=0
for i in $(seq 1 $((60 + 3 * N))); do
  up=$(compose logs $AGENTS 2>/dev/null | grep -c "starting as" || true)
  [ "$up" -ge "$N" ] && break
  sleep 2
done
compose logs $AGENTS | grep "starting as" || true
if [ "$up" -lt "$N" ]; then
  echo "Only $up of $N agents started; check: (cd docker && docker compose logs agent-orgN)" >&2
  exit 1
fi
echo "Testbed up ($N organizations, $K Indy nodes). Governance chain RPC: http://127.0.0.1:8545  Relay: http://127.0.0.1:8710"
echo "Pool genesis for bench/: $TB/pool_transactions_genesis"
