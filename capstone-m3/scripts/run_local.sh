#!/usr/bin/env bash
# Bring up the M3 cluster on this machine, no Docker: a coordinator (sharded)
# and two shards of three replicas each (leader + two followers).
#   ./scripts/run_local.sh            start, Ctrl-C stops everything
#   ./scripts/run_local.sh single     coordinator only, single-node mode
#   KV_DATA=/some/dir ./scripts/run_local.sh   keep the replicas' logs in that directory
#                                              (start again with the same KV_DATA: data is still there)
# Ports: coordinator 8080; shard-a-1..3 on 8081..8083; shard-b-1..3 on 8084..8086.
set -euo pipefail
cd "$(dirname "$0")/../app"
MODE=${1:-sharded}
DIR=${KV_DATA:-$(mktemp -d "${TMPDIR:-/tmp}/kvstore-local.XXXX")}
mkdir -p "$DIR"
PIDS=()
cleanup() { kill "${PIDS[@]}" 2>/dev/null || true; wait 2>/dev/null || true; }
trap cleanup EXIT INT TERM
C=http://127.0.0.1:8080

python3 -m kvstore coordinator --mode "$MODE" --port 8080 --state-dir "$DIR/coordinator" --version local \
  --heartbeat-seconds 1 > "$DIR/coordinator.log" 2>&1 &
PIDS+=($!)
if [ "$MODE" = sharded ]; then
  port=8081
  for s in a b; do
    leader_port=$port
    for i in 1 2 3; do
      role=follower; [ "$i" = 1 ] && role=leader
      python3 -m kvstore shard --shard-id "shard-$s" --replica-id "shard-$s-$i" --role "$role" \
        --leader-url "http://127.0.0.1:$leader_port" --data-dir "$DIR/shard-$s-$i" --port "$port" \
        --version local --heartbeat-seconds 1 --advertise-url "http://127.0.0.1:$port" --coordinator-url "$C" \
        > "$DIR/shard-$s-$i.log" 2>&1 &
      PIDS+=($!)
      port=$((port + 1))
    done
  done
fi
sleep 2
curl -s "$C/health" | head -c 300 || true   # head closes the pipe early; must not end the script (set -e, pipefail)
echo
echo "running ($MODE). data and logs: $DIR"
echo "smoke test: capstone-m3/scripts/smoke_test.sh $C     status: python3 capstone-m3/scripts/kvctl.py --url $C status"
wait
