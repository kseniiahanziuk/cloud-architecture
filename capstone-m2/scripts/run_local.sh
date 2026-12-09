#!/usr/bin/env bash
# Bring up a coordinator (sharded) and two shards on this machine, no Docker.
#   ./scripts/run_local.sh          start, then Ctrl-C to stop all three
#   ./scripts/run_local.sh single   coordinator only, single-node mode
# Ports: coordinator 8080, shard-a 8081, shard-b 8082. Logs and the table catalog
# go to a temporary directory, printed at start.
set -euo pipefail
cd "$(dirname "$0")/../app"
MODE=${1:-sharded}
DIR=$(mktemp -d "${TMPDIR:-/tmp}/kvstore-local.XXXX")
PIDS=()
cleanup() { kill "${PIDS[@]}" 2>/dev/null || true; wait 2>/dev/null || true; }
trap cleanup EXIT INT TERM

python3 -m kvstore coordinator --mode "$MODE" --port 8080 --state-dir "$DIR/state" --version local \
  > "$DIR/coordinator.log" 2>&1 &
PIDS+=($!)
if [ "$MODE" = sharded ]; then
  for s in a b; do
    port=$([ $s = a ] && echo 8081 || echo 8082)
    python3 -m kvstore shard --shard-id "shard-$s" --port "$port" --version local \
      --advertise-url "http://127.0.0.1:$port" --coordinator-url http://127.0.0.1:8080 \
      > "$DIR/shard-$s.log" 2>&1 &
    PIDS+=($!)
  done
fi
sleep 1
curl -s http://127.0.0.1:8080/health; echo
echo "running ($MODE). logs: $DIR   smoke test: capstone-m2/scripts/smoke_test.sh http://127.0.0.1:8080"
wait
