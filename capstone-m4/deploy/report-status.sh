#!/bin/bash
# Every 30 s (kvstore-status.timer): publish this node's status and recent log
# lines to s3://$KV_BUCKET/status/<node>.json and .log. The pipeline reads the
# JSON to confirm a rollout (ADR 0008); the .log replaces SSH/Session Manager
# for the private nodes, which have neither.
# M4: also the last JSON log lines (requests and node calls with trace IDs, ADR 0018)
# as status/<node>.jsonl.gz, which scripts/trace.py reads; on the bench host the
# monitor's last cycle (monitor.json) goes into the status file.
set -uo pipefail
set -a; . /etc/kvstore/node.env; set +a
case "$KV_ROLE" in
  coordinator) PORT=8080 ;;
  shard)       PORT=8081 ;;
  *)           PORT="" ;;
esac
HEALTH=""
[ -n "$PORT" ] && HEALTH=$(curl -s -m 3 "http://127.0.0.1:$PORT/health" || true)
JAVA=$(command -v java >/dev/null && java -version 2>&1 | grep -m1 " version" || echo "")
MONITOR=$(cat /var/lib/kvstore/monitor.json 2>/dev/null || true)
GATEWAY=""
[ "$KV_ROLE" = bench ] && GATEWAY=$(curl -s -m 3 "http://127.0.0.1:8090/gateway/health" || true)

OUT=$(mktemp)
python3 - "$HEALTH" "$JAVA" "$MONITOR" "$GATEWAY" > "$OUT" <<'PY'
import json, os, platform, sys, time
health_raw, java, monitor_raw, gateway_raw = sys.argv[1:5]
def parse(raw):
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None
health, monitor, gateway = parse(health_raw), parse(monitor_raw), parse(gateway_raw)
role = os.environ["KV_ROLE"]
healthy = bool(java) if role == "bench" else bool(health and health.get("status") == "ok")
print(json.dumps({
    "node": os.environ["KV_NODE_NAME"], "role": role, "version": os.environ["KV_VERSION"],
    "instance_id": os.environ["KV_INSTANCE_ID"], "private_ip": os.environ["KV_PRIVATE_IP"],
    "reported_at": int(time.time()), "python_version": platform.python_version(),
    "java": java or None, "healthy": healthy, "health": health,
    "monitor": monitor, "gateway": gateway,
}, indent=1))
PY
aws s3 cp --only-show-errors --region "$KV_REGION" --content-type application/json \
  "$OUT" "s3://$KV_BUCKET/status/$KV_NODE_NAME.json"
journalctl -u kvstore-bootstrap -u kvstore-node -n 300 --no-pager -o short-iso 2>&1 \
  | aws s3 cp --only-show-errors --region "$KV_REGION" --content-type text/plain - \
      "s3://$KV_BUCKET/status/$KV_NODE_NAME.log"
LOG=/var/lib/kvstore/logs/node.jsonl
[ "$KV_ROLE" = bench ] && LOG=/var/lib/kvstore/logs/gateway.jsonl
if [ -f "$LOG" ]; then
  tail -n 20000 "$LOG" | gzip -c | aws s3 cp --only-show-errors --region "$KV_REGION" \
    --content-type application/gzip - "s3://$KV_BUCKET/status/$KV_NODE_NAME.jsonl.gz"
fi
rm -f "$OUT"
