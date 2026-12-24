#!/bin/bash
# Smoke test for the finance add-on image, under the exact runtime posture
# palaia's add-on supervisor applies (palaia v3/server/src/palaia_hub/
# supervisor/policy.py). Needs only docker; the MCP client runs with the
# image's own Python in a second container on the same network.
#
#   smoke/smoke-test.sh <image> [--require-registration]
#
# --require-registration (release builds): the image must contain the FinTS
# product registration; without it every owner would only read that it is
# missing.
#
# Checks, in order: healthy with a brand-new volume, /data owned by 1000;
# MCP tools/list (read-only market data and portfolio tools, portfolio write
# tools), coverage with the default services and one live fx_convert; a
# portfolio booking lands in the database on /data (owned by 1000) and
# survives a restart; no request URL in the log (keys travel in some URLs);
# an unknown service in SERVICES is reported, not fatal; a secret given as
# env never shows up in the log; `docker stop` takes under 10 s and exits 0.
# Cleans up after itself.
set -euo pipefail

IMAGE="${1:?usage: smoke-test.sh <image> [--require-registration]}"
case "${2:-}" in
  "") REQUIRE_REGISTRATION=false ;;
  --require-registration) REQUIRE_REGISTRATION=true ;;
  *) echo "unknown option: $2" >&2; exit 2 ;;
esac
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_ID="pfin-smoke-$$"
NET="$RUN_ID-net"
VOL="$RUN_ID-data"
NAME="$RUN_ID-finance"
MCP_URL="http://$NAME:8940/mcp"
SECRET_PROBE="smoke-secret-$RANDOM$RANDOM"

cleanup() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  docker volume rm "$VOL" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
}
trap cleanup EXIT

fail() { echo "FAIL: $*" >&2; docker logs --tail 40 "$NAME" >&2 || true; exit 1; }
ms() { echo $(( $(date +%s%N) / 1000000 )); }

client() {
  docker run --rm -i --network "$NET" --entrypoint python "$IMAGE" - "$@"
}

wait_healthy() {
  local status
  for _ in $(seq 1 60); do
    status=$(docker inspect -f '{{.State.Health.Status}}' "$NAME")
    [[ "$status" == healthy ]] && { echo "health: healthy"; return 0; }
    [[ "$(docker inspect -f '{{.State.Running}}' "$NAME")" == true ]] || fail "container exited"
    sleep 1
  done
  fail "not healthy after 60 s (last status: $status)"
}

docker network create "$NET" >/dev/null
docker volume create "$VOL" >/dev/null

echo "== start under the supervisor's posture (brand-new volume, no published ports)"
docker run -d --name "$NAME" --network "$NET" --init \
  --cap-drop ALL --security-opt no-new-privileges --read-only \
  --tmpfs /tmp:rw,nosuid,nodev,size=512m --shm-size 256m \
  --memory 1g --memory-swap 1g --pids-limit 512 --ipc private \
  -e SERVICES="frankfurter, openfigi, kraken, coinmarketcap, nosuchservice" \
  -e EODHD_API_KEY="$SECRET_PROBE" \
  -v "$VOL:/data" "$IMAGE" >/dev/null
wait_healthy
owner=$(docker exec "$NAME" stat -c '%u:%g' /data)
[[ "$owner" == 1000:1000 ]] || fail "/data owned by $owner, expected 1000:1000"
echo "/data owner: $owner"

echo "== Java bridge under uid 1000 and the read-only root (no bank network)"
docker exec -i "$NAME" python - <<'PY'
import asyncio
import json
import zipfile
from palaia_finance.bank.bridge import Bridge

async def check():
    # Unknown operations fail before initializing a bank dialog. Invented secrets
    # prove that child stdout is a safe protocol response, not a message dump.
    probe = 'EXAMPLE000000000000000001'
    bridge = await Bridge.start({'product_id': probe, 'pin': 'invented-smoke-pin',
                                 'operation': 'unsupported'})
    answer = await bridge.receive()
    assert answer == {
        'status': 'bank_error', 'return_codes': [], 'tan_methods': [],
        'error_class': 'IllegalArgumentException',
    }, answer
    assert probe not in json.dumps(answer)
    with zipfile.ZipFile('/opt/palaia-bank/lib/hbci4j-readonly.jar') as jar:
        assert 'org/kapott/hbci/GV/GVUebSEPA.class' not in jar.namelist()
        assert 'org/kapott/hbci/GV/GVWPDepotList.class' in jar.namelist()
    print('Java bridge: safe response, payment job absent, depot reader present')

asyncio.run(check())
PY

echo "== MCP over streamable HTTP"
client "$MCP_URL" basic nosuchservice < "$HERE/client.py" || fail "MCP check"

if [[ "$REQUIRE_REGISTRATION" == true ]]; then
  echo "== the product registration is in the image"
  client "$MCP_URL" registration < "$HERE/client.py" || fail "product registration"
fi

echo "== the portfolio writes to /data under the read-only root filesystem"
client "$MCP_URL" book < "$HERE/client.py" || fail "portfolio booking"
db_owner=$(docker exec "$NAME" stat -c '%u:%g' /data/portfolio.sqlite3) \
  || fail "no database in /data"
[[ "$db_owner" == 1000:1000 ]] || fail "database owned by $db_owner, expected 1000:1000"
echo "/data/portfolio.sqlite3 owner: $db_owner"
docker restart -t 10 "$NAME" >/dev/null
wait_healthy
client "$MCP_URL" persisted < "$HERE/client.py" || fail "portfolio after restart"

echo "== the log"
logs=$(docker logs "$NAME" 2>&1)
if grep -q "HTTP Request:" <<<"$logs"; then fail "request URLs are logged"; fi
if grep -q "$SECRET_PROBE" <<<"$logs"; then fail "a secret is in the log"; fi
echo "no request URL and no secret in the log"

echo "== docker stop"
t0=$(ms)
docker stop -t 10 "$NAME" >/dev/null
took=$(( $(ms) - t0 ))
code=$(docker inspect -f '{{.State.ExitCode}}' "$NAME")
echo "docker stop: ${took} ms, exit code $code"
(( took < 10000 )) || fail "docker stop took ${took} ms"
[[ "$code" == 0 ]] || fail "exit code $code after docker stop"

echo "OK: smoke test passed for $IMAGE"
