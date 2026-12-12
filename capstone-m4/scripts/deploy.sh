#!/usr/bin/env bash
# Deploy M4 to the Learner Lab (ADR 0008; M4 changes in docs/adr/0016). The pipeline and a
# manual deploy from CloudShell run this same script, from the repository root, with lab
# credentials and region set.
#
#   capstone-m4/scripts/deploy.sh <version> [kvstore-ycsb.jar]   package this checkout as <version> and deploy it
#   ROLLBACK=1 capstone-m4/scripts/deploy.sh <older-version>     deploy a release that is already in the bucket
#
# Optional environment:
#   ALERT_EMAIL=you@example.com   alarm e-mails (stack parameter AlertEmail; kept on later deploys)
#   AGENT_CIDR=203.0.113.7/32     who may reach the agent gateway on port 8090 (parameter AgentCidr)
#   AGENT_TABLES=agent_notes      tables open to agents (comma-separated)
#   ALARM_GRACE=150               seconds between the end of the rollout and turning alarm e-mails on
#
# Steps: network stack (M1) -> artifacts stack -> upload release -> agent key: create it in
# SSM Parameter Store (/capstone/agent-key) if missing, put its SHA-256 and the open tables
# in s3://<bucket>/config/agent.json -> app stack with AppVersion=<version> (+ dashboard,
# alarms, e-mail topic) -> alarm e-mails off -> restart nodes that existed before -> wait
# until every node reports the version and all 6 replicas are registered -> alarm e-mails on
# (also when the deploy fails). Results also go to $GITHUB_STEP_SUMMARY when set.
#
# M4 updates the M3 stack in place: same instances, same launch template, so the
# replicas keep their logs (M3 log entries without timestamps count as timestamp 0).
set -euo pipefail
VERSION=${1:?usage: deploy.sh <version> [kvstore-ycsb.jar]}
JAR=${2:-}
M4=$(cd "$(dirname "$0")/.." && pwd)
ROOT=$(dirname "$M4")
SUMMARY=${GITHUB_STEP_SUMMARY:-/dev/null}
export AWS_DEFAULT_REGION=${AWS_DEFAULT_REGION:-${AWS_REGION:-us-east-1}}
note() { echo "$*"; echo "- $*" >> "$SUMMARY"; }
sha() { if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -c1-16; }
output() { aws cloudformation describe-stacks --stack-name capstone-app \
             --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }

deploy_stack() {  # stack template [Key=Value ...]
  local stack=$1 template=$2 out; shift 2
  if ! out=$(aws cloudformation deploy --stack-name "$stack" --template-file "$template" \
               --no-fail-on-empty-changeset ${1:+--parameter-overrides "$@"} 2>&1); then
    echo "$out"
    # All events, newest first: with --max-items the rollback events push the
    # original failure out of the page, and the table comes out empty.
    echo "Failed resources (newest first):"
    aws cloudformation describe-stack-events --stack-name "$stack" \
      --query "StackEvents[?contains(ResourceStatus,'FAILED')] | [:10].[Timestamp,LogicalResourceId,ResourceStatus,ResourceStatusReason]" \
      --output table || true
    exit 1
  fi
  note "\`$stack\`: $(echo "$out" | tail -n 1)"
}

package_release() {  # the archive every node downloads at boot (ADR 0007)
  local stage
  stage=$(mktemp -d)
  mkdir -p "$stage/app" "$stage/scripts" "$stage/bench" "$stage/mcp"
  cp -R "$M4/app/kvstore" "$stage/app/"
  cp -R "$M4/deploy" "$stage/"
  cp "$M4/scripts/smoke_test.sh" "$M4/scripts/kvctl.py" "$M4/scripts/trace.py" "$stage/scripts/"
  cp "$M4/mcp/kvstore_mcp.py" "$M4/mcp/selftest.py" "$stage/mcp/"
  cp "$M4/bench/run_ycsb.sh" "$M4/bench/workloada" "$stage/bench/"
  echo "$VERSION" > "$stage/VERSION"
  find "$stage" -name __pycache__ -type d -prune -exec rm -rf {} +
  # Nodes run as user kvstore: everything must be world-readable. mktemp -d makes the
  # staging directory 0700, and tar would carry that mode and our uid onto the node.
  chmod -R u=rwX,go=rX "$stage"
  chmod 0755 "$stage"/deploy/*.sh "$stage"/scripts/*.sh "$stage"/scripts/*.py "$stage"/bench/*.sh "$stage"/mcp/*.py
  if tar --version 2>/dev/null | grep -q GNU; then
    tar --owner=0 --group=0 --numeric-owner -czf "$1" -C "$stage" .
  else
    COPYFILE_DISABLE=1 tar --uid 0 --gid 0 -czf "$1" -C "$stage" .   # bsdtar on macOS
  fi
  rm -rf "$stage"
}

restart_old_nodes() {  # instances created by this deploy already booted into the new version
  local before=" $1 " id state reboot=() start=()
  for id in $(output NodeInstanceIds | tr ',' ' '); do
    [[ "$before" == *" $id "* ]] || continue
    state=$(aws ec2 describe-instances --instance-ids "$id" --query "Reservations[0].Instances[0].State.Name" --output text)
    case "$state" in
      running)  reboot+=("$id") ;;
      stopped)  start+=("$id") ;;
      stopping) aws ec2 wait instance-stopped --instance-ids "$id"; start+=("$id") ;;
    esac
  done
  if [ ${#reboot[@]} -gt 0 ]; then aws ec2 reboot-instances --instance-ids "${reboot[@]}"; note "rebooted ${reboot[*]}"; fi
  if [ ${#start[@]} -gt 0 ]; then aws ec2 start-instances --instance-ids "${start[@]}" >/dev/null; note "started ${start[*]} (were stopped)"; fi
}

agent_config() {  # ADR 0015: the raw key lives in SSM only; nodes get its SHA-256 through S3
  local key tables=${AGENT_TABLES:-agent_notes} hash
  if ! key=$(aws ssm get-parameter --name /capstone/agent-key --with-decryption --query Parameter.Value --output text 2>/dev/null); then
    key=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
    if aws ssm put-parameter --name /capstone/agent-key --type SecureString --value "$key" >/dev/null; then
      note "agent key created in SSM Parameter Store: /capstone/agent-key (SecureString)"
    else
      echo "cannot write SSM Parameter Store; agent key saved to s3://$BUCKET/secrets/agent-key.txt instead"
      printf '%s' "$key" | aws s3 cp --only-show-errors - "s3://$BUCKET/secrets/agent-key.txt"
    fi
  fi
  hash=$(printf '%s' "$key" | python3 -c 'import hashlib,sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())')
  python3 -c 'import json,sys; print(json.dumps({"key_sha256": sys.argv[1], "tables": [t for t in sys.argv[2].split(",") if t]}))' \
    "$hash" "$tables" | aws s3 cp --only-show-errors --content-type application/json - "s3://$BUCKET/config/agent.json"
  note "agent access: tables \`$tables\`, key hash \`${hash:0:12}...\` in s3://$BUCKET/config/agent.json"
}

ALARMS=""
alarms_mute() {
  ALARMS=$(output AlarmNames 2>/dev/null | tr ',' ' ' || true)
  [ -n "$ALARMS" ] && [ "$ALARMS" != None ] || { ALARMS=""; return 0; }
  aws cloudwatch disable-alarm-actions --alarm-names $ALARMS && note "alarm e-mails off while the nodes restart"
}
alarms_unmute() {  # after ALARM_GRACE seconds (default 150): the monitor needs two minutes for its first values
  [ -n "$ALARMS" ] || return 0
  echo "waiting ${ALARM_GRACE:-150} s before turning the alarm e-mails on (first monitor values)"
  sleep "${ALARM_GRACE:-150}"
  aws cloudwatch enable-alarm-actions --alarm-names $ALARMS && note "alarm e-mails on again" || true
}

echo "## Deploy \`$VERSION\`" >> "$SUMMARY"
note "caller \`$(aws sts get-caller-identity --query Arn --output text)\`"
deploy_stack capstone-network "$ROOT/capstone-m1/iac/network.yaml"
deploy_stack capstone-artifacts "$M4/iac/artifacts.yaml"
BUCKET=$(aws cloudformation list-exports --query "Exports[?Name=='capstone-ArtifactBucket'].Value" --output text)

if [ -n "${ROLLBACK:-}" ]; then
  aws s3 ls "s3://$BUCKET/releases/$VERSION/release.tar.gz" >/dev/null \
    || { echo "release $VERSION is not in s3://$BUCKET/releases/"; exit 1; }
  note "rollback to an existing release"
else
  TGZ=$(mktemp -d)/release.tar.gz
  package_release "$TGZ"
  aws s3 cp --only-show-errors "$TGZ" "s3://$BUCKET/releases/$VERSION/release.tar.gz"
  note "uploaded release, sha256 \`$(sha "$TGZ")\`"
  if [ -n "$JAR" ]; then
    aws s3 cp --only-show-errors "$JAR" "s3://$BUCKET/releases/$VERSION/kvstore-ycsb.jar"
    note "uploaded YCSB binding, sha256 \`$(sha "$JAR")\`"
  else
    PREV=$( (aws s3 ls "s3://$BUCKET/releases/" --recursive || true) | grep 'kvstore-ycsb.jar$' | sort | tail -n 1 | awk '{print $4}' || true)
    if [ -n "$PREV" ]; then
      aws s3 cp --only-show-errors "s3://$BUCKET/$PREV" "s3://$BUCKET/releases/$VERSION/kvstore-ycsb.jar"
      note "YCSB binding copied from \`$PREV\`"
    else
      note "no YCSB binding in the bucket: the benchmark will need one (deploy again with the jar)"
    fi
  fi
fi
agent_config

BEFORE=""
EXTRA=()
if aws cloudformation describe-stacks --stack-name capstone-app >/dev/null 2>&1; then
  MILESTONE=$(output Milestone)
  if [ "$MILESTONE" != m3 ] && [ "$MILESTONE" != m4 ]; then
    echo "capstone-app is the stack of another milestone (Milestone output: '${MILESTONE:-none}')."
    echo "M4 updates an M3 stack in place; an M2 stack must be deleted first (its data was in memory):"
    echo "  aws cloudformation delete-stack --stack-name capstone-app"
    echo "  aws cloudformation wait stack-delete-complete --stack-name capstone-app"
    exit 1
  fi
  BEFORE=$(output NodeInstanceIds | tr ',' ' ')
  [ "$MILESTONE" = m3 ] && note "upgrading the M3 stack in place (same instances, replicas keep their logs)"
else
  # AMI pinned at creation: re-resolving it on every update would replace all instances.
  AMI=$(aws ssm get-parameter --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 \
        --query Parameter.Value --output text)
  EXTRA=("AmiId=$AMI")
  note "first deploy of \`capstone-app\`, AMI \`$AMI\`"
fi
[ -n "${ALERT_EMAIL:-}" ] && EXTRA+=("AlertEmail=$ALERT_EMAIL")
[ -n "${AGENT_CIDR:-}" ] && EXTRA+=("AgentCidr=$AGENT_CIDR")
SINCE=$(date +%s)
deploy_stack capstone-app "$M4/iac/app.yaml" "AppVersion=$VERSION" ${EXTRA[@]+"${EXTRA[@]}"}
alarms_mute
trap alarms_unmute EXIT
restart_old_nodes "$BEFORE"
python3 "$M4/scripts/wait_for_rollout.py" --bucket "$BUCKET" --version "$VERSION" --since "$SINCE" \
  --nodes "$(output NodeNames)" --shards 2 --replicas 3 --timeout 900
note "coordinator (inside the VPC): \`$(output CoordinatorUrl)\`"
note "dashboard: $(output DashboardUrl)"
GW=$(output AgentGatewayUrl 2>/dev/null || true)
[ -n "$GW" ] && [ "$GW" != None ] && note "agent gateway (open to AgentCidr only): \`$GW\`"
