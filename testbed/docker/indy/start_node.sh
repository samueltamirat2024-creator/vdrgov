#!/usr/bin/env bash
# Start Indy node $NODE_NUM of a $NODE_COUNT-node pool. Genesis files are generated once by the
# first node into /shared (test seeds from generate_indy_pool_transactions), and the VDRGov agent
# trustees from /testbed/vdrgov_trustees.jsonl are appended to the domain genesis.
set -euo pipefail
NET=vdrgov
: "${NODE_NUM:?}" "${NODE_COUNT:=4}" "${NODE_IPS:?comma separated IPs of all nodes}"
# The image's indy_config.py defines LEDGER_DIR, KEYS_DIR, GENESIS_DIR etc.; only set the network.
mkdir -p /etc/indy && touch /etc/indy/indy_config.py
grep -q "^NETWORK_NAME = '$NET'" /etc/indy/indy_config.py || echo "NETWORK_NAME = '$NET'" >> /etc/indy/indy_config.py
if [ ! -f /shared/pool_transactions_genesis ]; then
  if [ "$NODE_NUM" = "1" ]; then
    generate_indy_pool_transactions --nodes "$NODE_COUNT" --clients 0 --nodeNum $(seq -s ' ' 1 "$NODE_COUNT") --ips "$NODE_IPS" --network "$NET"
    cp /var/lib/indy/$NET/pool_transactions_genesis /shared/
    cat /testbed/vdrgov_trustees.jsonl >> /var/lib/indy/$NET/domain_transactions_genesis
    cp /var/lib/indy/$NET/domain_transactions_genesis /shared/
  else
    while [ ! -f /shared/domain_transactions_genesis ]; do sleep 1; done
  fi
fi
generate_indy_pool_transactions --nodes "$NODE_COUNT" --clients 0 --nodeNum "$NODE_NUM" --ips "$NODE_IPS" --network "$NET" >/dev/null
cp /shared/pool_transactions_genesis /shared/domain_transactions_genesis /var/lib/indy/$NET/
# generate_indy_pool_transactions assigns NodeN the ports 9699+2N (node) and 9700+2N (client)
# in the pool genesis, even when every node has its own IP; listen on exactly those.
NODE_PORT=$((9699 + 2 * NODE_NUM))
CLIENT_PORT=$((NODE_PORT + 1))
exec start_indy_node "Node$NODE_NUM" 0.0.0.0 "$NODE_PORT" 0.0.0.0 "$CLIENT_PORT"
