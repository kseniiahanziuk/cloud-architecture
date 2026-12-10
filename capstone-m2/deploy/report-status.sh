#!/bin/bash
# Every 30 s (kvstore-status.timer): publish this node's status and recent log
# lines to s3://$KV_BUCKET/status/<node>.json and .log. The pipeline reads the
# JSON to confirm a rollout (ADR 0008); the .log replaces SSH/Session Manager
# for the private nodes, which have neither.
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

OUT=$(mktemp)
python3 - "$HEALTH" "$JAVA" > "$OUT" <<'PY'
import json, os, platform, sys, time
health_raw, java = sys.argv[1], sys.argv[2]
try:
    health = json.loads(health_raw) if health_raw else None
except ValueError:
    health = None
role = os.environ["KV_ROLE"]
healthy = bool(java) if role == "bench" else bool(health and health.get("status") == "ok")
print(json.dumps({
    "node": os.environ["KV_NODE_NAME"], "role": role, "version": os.environ["KV_VERSION"],
    "instance_id": os.environ["KV_INSTANCE_ID"], "private_ip": os.environ["KV_PRIVATE_IP"],
    "reported_at": int(time.time()), "python_version": platform.python_version(),
    "java": java or None, "healthy": healthy, "health": health,
}, indent=1))
PY
aws s3 cp --only-show-errors --region "$KV_REGION" --content-type application/json \
  "$OUT" "s3://$KV_BUCKET/status/$KV_NODE_NAME.json"
journalctl -u kvstore-bootstrap -u kvstore-node -n 300 --no-pager -o short-iso 2>&1 \
  | aws s3 cp --only-show-errors --region "$KV_REGION" --content-type text/plain - \
      "s3://$KV_BUCKET/status/$KV_NODE_NAME.log"
rm -f "$OUT"
