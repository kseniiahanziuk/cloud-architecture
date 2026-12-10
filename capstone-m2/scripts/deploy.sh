#!/usr/bin/env bash
# Deploy M2 to the Learner Lab (ADR 0008). The pipeline and a manual deploy run
# this same script, from the repository root, with lab credentials and region set.
#
#   capstone-m2/scripts/deploy.sh <version> [kvstore-ycsb.jar]   package this checkout as <version> and deploy it
#   ROLLBACK=1 capstone-m2/scripts/deploy.sh <older-version>     deploy a release that is already in the bucket
#
# Steps: network stack (M1) -> artifacts stack -> upload release -> app stack with
# AppVersion=<version> -> restart nodes that existed before -> wait until every
# node reports the version (scripts/wait_for_rollout.py). Results also go to
# $GITHUB_STEP_SUMMARY when it is set.
set -euo pipefail
VERSION=${1:?usage: deploy.sh <version> [kvstore-ycsb.jar]}
JAR=${2:-}
M2=$(cd "$(dirname "$0")/.." && pwd)
ROOT=$(dirname "$M2")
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
    aws cloudformation describe-stack-events --stack-name "$stack" --max-items 15 \
      --query "StackEvents[?contains(ResourceStatus,'FAILED')].[LogicalResourceId,ResourceStatusReason]" \
      --output table || true
    exit 1
  fi
  note "\`$stack\`: $(echo "$out" | tail -n 1)"
}

package_release() {  # the archive every node downloads at boot (ADR 0007)
  local stage
  stage=$(mktemp -d)
  mkdir -p "$stage/app" "$stage/scripts" "$stage/bench"
  cp -R "$M2/app/kvstore" "$stage/app/"
  cp -R "$M2/deploy" "$stage/"
  cp "$M2/scripts/smoke_test.sh" "$stage/scripts/"
  cp "$M2/bench/run_ycsb.sh" "$M2/bench/workloada" "$stage/bench/"
  echo "$VERSION" > "$stage/VERSION"
  find "$stage" -name __pycache__ -type d -prune -exec rm -rf {} +
  # Nodes run as user kvstore: everything must be world-readable. mktemp -d makes the
  # staging directory 0700, and tar would carry that mode and our uid onto the node.
  chmod -R u=rwX,go=rX "$stage"
  chmod 0755 "$stage"/deploy/*.sh "$stage"/scripts/*.sh "$stage"/bench/*.sh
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

echo "## Deploy \`$VERSION\`" >> "$SUMMARY"
note "caller \`$(aws sts get-caller-identity --query Arn --output text)\`"
deploy_stack capstone-network "$ROOT/capstone-m1/iac/network.yaml"
deploy_stack capstone-artifacts "$M2/iac/artifacts.yaml"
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
  fi
fi

BEFORE=""
EXTRA=()
if aws cloudformation describe-stacks --stack-name capstone-app >/dev/null 2>&1; then
  # Added in M3: a later milestone's stack outputs Milestone (m3, ...). Updating it with the
  # M2 template would try to create the two M2 shards next to it (over the 9-instance limit)
  # and, if that ever succeeded, delete the replicas and their logs.
  MILESTONE=$(output Milestone)
  if [ -n "$MILESTONE" ] && [ "$MILESTONE" != None ]; then
    echo "capstone-app is the stack of milestone '$MILESTONE'; the M2 deploy refuses to touch it."
    exit 1
  fi
  BEFORE=$(output NodeInstanceIds | tr ',' ' ')
else
  # AMI pinned at creation: re-resolving it on every update would replace all instances.
  AMI=$(aws ssm get-parameter --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 \
        --query Parameter.Value --output text)
  EXTRA=("AmiId=$AMI")
  note "first deploy of \`capstone-app\`, AMI \`$AMI\`"
fi
SINCE=$(date +%s)
deploy_stack capstone-app "$M2/iac/app.yaml" "AppVersion=$VERSION" ${EXTRA[@]+"${EXTRA[@]}"}
restart_old_nodes "$BEFORE"
python3 "$M2/scripts/wait_for_rollout.py" --bucket "$BUCKET" --version "$VERSION" --since "$SINCE" \
  --nodes "$(output NodeNames)" --shards 2 --timeout 600
note "coordinator (inside the VPC): \`$(output CoordinatorUrl)\`"
