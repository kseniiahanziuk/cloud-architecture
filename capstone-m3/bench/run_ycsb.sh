#!/bin/bash
# Run a YCSB benchmark from the bench host against the coordinator (spec: benchmarking).
# M3: the same procedure as the M2 baseline, plus the replica state before and after
# (kvctl.py status, /cluster/quorum: how reads were spread over the replicas) and a
# Merkle comparison of the replicas after the run (kvctl.py divergence).
#   /opt/kvstore/current/bench/run_ycsb.sh [threads] [recordcount] [operationcount]
#   defaults: 8 100000 200000; workload A (bench/workloada)
# Each run starts from an empty usertable: the table is deleted and registered
# again, then loaded, then the workload runs. Results go to
# ~/ycsb-results/<timestamp>-<params>/ and are copied to
# s3://$KV_BUCKET/bench/<same name>/ so they can be downloaded from a laptop.
set -euo pipefail
set -a; . /etc/kvstore/node.env; set +a
W=workloada; THREADS=${1:-8}; RC=${2:-100000}; OC=${3:-200000}
HERE=$(cd "$(dirname "$0")" && pwd)
URL=$KV_COORDINATOR_URL
NAME=$(date -u +%Y%m%dT%H%M%SZ)-$W-r$RC-o$OC-t$THREADS
OUT=$HOME/ycsb-results/$NAME
JAR=$HOME/kvstore-ycsb-$KV_VERSION.jar
mkdir -p "$OUT"
command -v java >/dev/null || { echo "Java is missing; check status/bench.log in the bucket"; exit 1; }
[ -f "$JAR" ] || aws s3 cp --only-show-errors --region "$KV_REGION" \
  "s3://$KV_BUCKET/releases/$KV_VERSION/kvstore-ycsb.jar" "$JAR"

TOKEN=$(curl -sf -X PUT -H "X-aws-ec2-metadata-token-ttl-seconds: 60" http://169.254.169.254/latest/api/token)
md() { curl -sf -H "X-aws-ec2-metadata-token: $TOKEN" "http://169.254.169.254/latest/meta-data/$1"; }
{
  echo "date_utc=$(date -u +%FT%TZ)"
  echo "workload=$W threads=$THREADS recordcount=$RC operationcount=$OC"
  echo "coordinator=$URL release=$KV_VERSION"
  echo "binding_sha256=$(sha256sum "$JAR" | cut -c1-16)"
  echo "bench_instance_type=$(md instance-type) az=$(md placement/availability-zone)"
  echo "java=$(java -version 2>&1 | grep -m1 ' version')"
} | tee "$OUT/params.txt"
curl -sf "$URL/health" > "$OUT/health-before.json" || { echo "coordinator not reachable at $URL"; exit 1; }
curl -sf "$URL/cluster/ring" > "$OUT/ring.json"
KVCTL="python3 $HERE/../scripts/kvctl.py --url $URL"
$KVCTL status > "$OUT/status-before.txt" || true
curl -sf "$URL/cluster/quorum" > "$OUT/quorum-before.json"

echo "== fresh table usertable"
curl -s -o /dev/null -X DELETE "$URL/tables/usertable" || true
curl -sf -X POST -H 'Content-Type: application/json' "$URL/tables" \
  -d '{"name":"usertable","partition_key":{"name":"id","type":"S"}}' > "$OUT/register-table.json"

ycsb() { java -jar "$JAR" "$@" -db capstone.ycsb.KvStoreClient -P "$HERE/workloada" \
           -p "kv.url=$URL" -p "recordcount=$RC" -p "operationcount=$OC" -threads "$THREADS" -s; }
echo "== load ($RC records)"
ycsb -load > "$OUT/load.txt" 2> "$OUT/load.log"
sleep 6   # shards report item counts with their 5 s heartbeat
curl -sf "$URL/cluster/shards" > "$OUT/shards-after-load.json"
echo "== run ($W, $OC operations, $THREADS threads)"
ycsb -t > "$OUT/run.txt" 2> "$OUT/run.log"
curl -sf "$URL/health" > "$OUT/health-after.json"
curl -sf "$URL/cluster/quorum" > "$OUT/quorum-after.json"
sleep 6   # last heartbeats carry the final versions
$KVCTL status | tee "$OUT/status-after.txt" || true
$KVCTL divergence | tee "$OUT/divergence-after.txt" || true

# The lines that go into bench/results.md (latencies are in microseconds).
grep -hE '^\[(OVERALL|INSERT|READ|UPDATE)\], (RunTime|Throughput|Operations|AverageLatency|95th|99th|Return)' \
  "$OUT/load.txt" "$OUT/run.txt" | tee "$OUT/summary.txt"
aws s3 cp --only-show-errors --recursive --region "$KV_REGION" "$OUT" "s3://$KV_BUCKET/bench/$NAME/"
echo "results: $OUT  (and s3://$KV_BUCKET/bench/$NAME/)"
