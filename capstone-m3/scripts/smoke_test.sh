#!/usr/bin/env bash
# End-to-end check against a running coordinator; needs only curl.
#   ./scripts/smoke_test.sh http://127.0.0.1:8080
#   on the bench host: ./scripts/smoke_test.sh "$COORDINATOR_URL"
# Creates a table named smoke_<timestamp>, exercises every record operation,
# shows where the key lives, then deletes the table. Exits 1 on the first mismatch.
set -uo pipefail
URL=${1:?usage: smoke_test.sh <coordinator-url>}
T="smoke_$(date +%s)"
fail=0

check() { # expected-status method path [body] [extra curl args...]
  local want=$1 method=$2 path=$3 body=${4:-} got
  shift 4 2>/dev/null || shift $#
  if [ -n "$body" ]; then
    got=$(curl -s -o /tmp/smoke.out -w '%{http_code}' -X "$method" -H 'Content-Type: application/json' \
          -d "$body" "$@" "$URL$path")
  elif [ "$method" = HEAD ]; then
    got=$(curl -s -o /tmp/smoke.out -w '%{http_code}' -I "$URL$path")
  else
    got=$(curl -s -o /tmp/smoke.out -w '%{http_code}' -X "$method" "$URL$path")
  fi
  if [ "$got" = "$want" ]; then
    printf 'ok    %s %-45s %s\n' "$method" "$path" "$got"
  else
    printf 'FAIL  %s %-45s got %s, want %s: %s\n' "$method" "$path" "$got" "$want" "$(head -c 300 /tmp/smoke.out)"
    fail=1
  fi
}

check 200 GET /health
check 201 POST /tables "{\"name\":\"$T\",\"partition_key\":{\"name\":\"id\",\"type\":\"S\"}}"
check 404 HEAD "/tables/$T/items/k1"
check 201 PUT "/tables/$T/items/k1" '{"attributes":{"a":1,"b":"x"}}'
check 200 HEAD "/tables/$T/items/k1"
check 200 GET "/tables/$T/items/k1"
check 409 PUT "/tables/$T/items/k1" '{"attributes":{"a":2}}' -H 'If-None-Match: *'
check 200 PATCH "/tables/$T/items/k1" '{"attributes":{"b":"y"}}'
check 200 GET "/tables/$T/items/k1?fields=b"
grep -q '"b":"y"' /tmp/smoke.out || { echo "FAIL  update not visible"; fail=1; }
check 200 GET "/cluster/route?table=$T&pk=k1"
echo "      key k1 lives on: $(cat /tmp/smoke.out)"
check 204 DELETE "/tables/$T/items/k1"
check 404 GET "/tables/$T/items/k1"
check 204 DELETE "/tables/$T"
exit $fail
