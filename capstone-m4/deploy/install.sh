#!/bin/bash
# Called by /opt/kvstore/bootstrap.sh on every boot, from the release just
# selected (/opt/kvstore/current). Writes the systemd units for this node's role
# and starts them (ADR 0007):
#   kvstore-node.service    the coordinator or a replica, as the unprivileged user kvstore;
#                           a replica keeps its replication log in /var/lib/kvstore (M3),
#                           on the instance's EBS volume, so it survives reboots and stop/start;
#                           M4: JSON log lines in /var/lib/kvstore/logs/node.jsonl (ADR 0018)
#   kvstore-monitor.service bench host only (M4, ADR 0016): cluster metrics to CloudWatch every minute
#   kvstore-gateway.service bench host only (M4, ADR 0015): the agents' way in, port 8090
#   kvstore-status.timer    every 30 s, report-status.sh publishes status and log tail to S3
#
# The bootstrap in the launch template only knows the M3 tags, and changing it would
# replace every instance (and lose the replicas' logs), so the M4 settings below are
# fixed here or come from S3 (config/agent.json), not from new tags.
set -euo pipefail
set -a; . /etc/kvstore/node.env; set +a
say() { echo "kvstore-install: $*" | tee /dev/console; }
NAMESPACE=CapstoneKV                 # must match MetricNamespace in iac/app.yaml
LOGS=/var/lib/kvstore/logs
id kvstore >/dev/null 2>&1 || useradd --system --no-create-home --shell /sbin/nologin kvstore

case "$KV_ROLE" in
  coordinator)
    ARGS="coordinator --mode sharded --port 8080 --vnodes ${KV_VNODES:-128} --state-dir /var/lib/kvstore --version $KV_VERSION"
    ARGS="$ARGS --replication-factor ${KV_REPLICATION_FACTOR:-3} --write-quorum ${KV_WRITE_QUORUM:-2} --read-quorum ${KV_READ_QUORUM:-2}"
    # Agent key (hash only) and open tables, written by deploy.sh (ADR 0015). Without it agents get 401.
    if aws s3 cp --only-show-errors --region "$KV_REGION" "s3://$KV_BUCKET/config/agent.json" /etc/kvstore/agent.json.new; then
      install -m 0640 -o root -g kvstore /etc/kvstore/agent.json.new /etc/kvstore/agent.json
      rm -f /etc/kvstore/agent.json.new
      say "agent configuration loaded"
    else
      say "no s3://$KV_BUCKET/config/agent.json: agent access disabled"
    fi
    ARGS="$ARGS --agent-config /etc/kvstore/agent.json --log-file $LOGS/node.jsonl" ;;
  shard)
    ARGS="shard --port 8081 --shard-id $KV_SHARD_ID --replica-id ${KV_REPLICA_ID:-$KV_SHARD_ID-1} --role ${KV_REPLICA_ROLE:-leader}"
    ARGS="$ARGS --data-dir /var/lib/kvstore --advertise-url http://$KV_PRIVATE_IP:8081 --coordinator-url $KV_COORDINATOR_URL --version $KV_VERSION"
    ARGS="$ARGS --replication-factor ${KV_REPLICATION_FACTOR:-3} --write-quorum ${KV_WRITE_QUORUM:-2} --read-quorum ${KV_READ_QUORUM:-2}"
    if [ -n "${KV_LEADER_URL:-}" ]; then ARGS="$ARGS --leader-url $KV_LEADER_URL"; fi
    ARGS="$ARGS --log-file $LOGS/node.jsonl" ;;
  bench)
    ARGS="" ;;
  *)
    say "unknown role '$KV_ROLE'"; exit 1 ;;
esac

if [ -n "$ARGS" ]; then
  cat > /etc/systemd/system/kvstore-node.service <<UNIT
[Unit]
Description=kvstore $KV_ROLE
Wants=network-online.target
After=network-online.target kvstore-bootstrap.service

[Service]
WorkingDirectory=/opt/kvstore/current/app
Environment=PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 -m kvstore $ARGS
User=kvstore
StateDirectory=kvstore
Restart=always
RestartSec=2
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
UNIT
fi

cat > /etc/systemd/system/kvstore-status.service <<UNIT
[Unit]
Description=Publish kvstore node status and log tail to S3

[Service]
Type=oneshot
ExecStart=/opt/kvstore/current/deploy/report-status.sh
UNIT
cat > /etc/systemd/system/kvstore-status.timer <<UNIT
[Unit]
Description=Publish kvstore node status every 30 seconds

[Timer]
OnActiveSec=15
OnUnitActiveSec=30
AccuracySec=5

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload

# --no-block everywhere: this script runs inside kvstore-bootstrap.service, and
# kvstore-node is ordered after it, so a blocking restart would wait for itself.
if [ -n "$ARGS" ]; then
  systemctl enable kvstore-node.service
  systemctl restart --no-block kvstore-node.service
  say "started $KV_NODE_NAME, release $KV_VERSION"
else
  if ! command -v java >/dev/null; then
    dnf install -y -q java-21-amazon-corretto-headless && say "installed Java" || say "Java install failed"
  fi
  # Coordinator URL and bucket for interactive shells (Session Manager, sudo -i).
  cat > /etc/profile.d/kvstore.sh <<PROFILE
export KV_COORDINATOR_URL=$KV_COORDINATOR_URL KV_BUCKET=$KV_BUCKET KV_VERSION=$KV_VERSION KV_REGION=$KV_REGION
export AWS_DEFAULT_REGION=$KV_REGION
PROFILE
  # M4: monitor and agent gateway, as user kvstore (the AWS CLI uses the instance role, LabRole)
  for svc in monitor gateway; do
    if [ $svc = monitor ]; then
      CMD="monitor --coordinator-url $KV_COORDINATOR_URL --namespace $NAMESPACE --region $KV_REGION --state-file /var/lib/kvstore/monitor.json"
      DESC="kvstore monitor: cluster metrics to CloudWatch"
    else
      CMD="gateway --port 8090 --coordinator-url $KV_COORDINATOR_URL --log-file $LOGS/gateway.jsonl"
      DESC="kvstore agent gateway (port 8090)"
    fi
    cat > /etc/systemd/system/kvstore-$svc.service <<UNIT
[Unit]
Description=$DESC
Wants=network-online.target
After=network-online.target kvstore-bootstrap.service

[Service]
WorkingDirectory=/opt/kvstore/current/app
Environment=PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/var/lib/kvstore AWS_DEFAULT_REGION=$KV_REGION
ExecStart=/usr/bin/python3 -m kvstore $CMD
User=kvstore
StateDirectory=kvstore
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
  done
  systemctl daemon-reload
  systemctl enable kvstore-monitor.service kvstore-gateway.service
  systemctl restart --no-block kvstore-monitor.service kvstore-gateway.service
  say "bench host ready, coordinator $KV_COORDINATOR_URL, release $KV_VERSION, monitor and gateway started"
fi
systemctl enable kvstore-status.timer
systemctl restart --no-block kvstore-status.timer
