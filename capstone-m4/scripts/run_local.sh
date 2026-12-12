#!/usr/bin/env bash
# Bring up the M4 cluster on this machine, no Docker: a coordinator (sharded),
# two shards of three replicas each (leader + two followers), the agent gateway
# and the monitor in dry-run mode (prints what it would send to CloudWatch).
#   ./scripts/run_local.sh            start, Ctrl-C stops everything
#   ./scripts/run_local.sh single     coordinator only, single-node mode
#   KV_DATA=/some/dir ./scripts/run_local.sh   keep logs and data in that directory
#   KV_AGENT_KEY=secret ./scripts/run_local.sh agent key (default: local-agent-key)
# Ports: coordinator 8080; shard-a-1..3 on 8081..8083; shard-b-1..3 on 8084..8086; gateway 8090.
# Every node writes JSON log lines to $KV_DATA/logs/<node>.jsonl (scripts/trace.py --dir reads them).
set -euo pipefail
cd "$(dirname "$0")/../app"
MODE=${1:-sharded}
DIR=${KV_DATA:-$(mktemp -d "${TMPDIR:-/tmp}/kvstore-local.XXXX")}
AGENT_KEY=${KV_AGENT_KEY:-local-agent-key}
mkdir -p "$DIR/logs"
PIDS=()
cleanup() { kill "${PIDS[@]}" 2>/dev/null || true; wait 2>/dev/null || true; }
trap cleanup EXIT INT TERM
C=http://127.0.0.1:8080

python3 -m kvstore coordinator --mode "$MODE" --port 8080 --state-dir "$DIR/coordinator" --version local \
  --heartbeat-seconds 1 --log-file "$DIR/logs/coordinator.jsonl" --plain-logs \
  --agent-key "$AGENT_KEY" --agent-tables agent_notes > "$DIR/coordinator.log" 2>&1 &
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
        --log-file "$DIR/logs/shard-$s-$i.jsonl" --plain-logs > "$DIR/shard-$s-$i.log" 2>&1 &
      PIDS+=($!)
      port=$((port + 1))
    done
  done
fi
python3 -m kvstore gateway --port 8090 --coordinator-url "$C" --log-file "$DIR/logs/gateway.jsonl" \
  > "$DIR/gateway.log" 2>&1 &
PIDS+=($!)
python3 -m kvstore monitor --coordinator-url "$C" --interval "${KV_MONITOR_INTERVAL:-60}" --dry-run \
  --state-file "$DIR/monitor.json" > "$DIR/monitor.out" 2> "$DIR/monitor.log" &
PIDS+=($!)
sleep 2
curl -s "$C/health" | head -c 300 || true   # head closes the pipe early; must not end the script (set -e, pipefail)
echo
echo "running ($MODE). data and logs: $DIR"
echo "smoke test: capstone-m4/scripts/smoke_test.sh $C     status: python3 capstone-m4/scripts/kvctl.py --url $C status"
echo "MCP check:  python3 capstone-m4/mcp/selftest.py --url http://127.0.0.1:8090 --key $AGENT_KEY --create-table $C"
echo "trace:      python3 capstone-m4/scripts/trace.py --dir $DIR/logs <trace-id>"
wait
