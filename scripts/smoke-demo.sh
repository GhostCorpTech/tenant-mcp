#!/usr/bin/env bash
# Starts the demo deployment with throwaway secrets and checks everything that needs no model:
# one published port, keys, a workspace, the foreign-data page, the audit log.
#   scripts/smoke-demo.sh [--no-build]
set -euo pipefail
cd "$(dirname "$0")/.."
env=$(mktemp)
port=${DEMO_PORT:-5099}
secret() { openssl rand -hex 24; }
sed -e "s/^DEMO_PORT=.*/DEMO_PORT=$port/" -e "s/^DEMO_PUBLIC_URL=.*/DEMO_PUBLIC_URL=/" \
  -e "s#^LLM_BASE_URL=.*#LLM_BASE_URL=http://127.0.0.1:9/v1#" -e "s/^LLM_API_KEY=.*/LLM_API_KEY=none/" \
  .env.example >"$env"
for name in POSTGRES_PASSWORD CRM_APP_PASSWORD CRM_ADMIN_PASSWORD DEMO_APP_PASSWORD \
  HYDRA_DB_PASSWORD HYDRA_SYSTEM_SECRET REQUEST_STATE_KEYS; do
  sed -i "s/^$name=.*/$name=$(secret)/" "$env"
done
dc=(docker compose -p tenant-mcp-smoke -f docker-compose.demo.yml --env-file "$env")
trap '"${dc[@]}" down -v >/dev/null 2>&1; rm -f "$env"' EXIT
[ "${1:-}" = "--no-build" ] || "${dc[@]}" build migrate web
"${dc[@]}" up -d --no-build --wait || { "${dc[@]}" logs --no-color | tail -100; exit 1; }

base=http://127.0.0.1:$port
fail() { echo "FAILED: $1"; "${dc[@]}" logs --no-color api | tail -40; exit 1; }
json() { python3 -c "import json,sys; d=json.load(sys.stdin); print($1)"; }

published=$("${dc[@]}" ps --format '{{.Ports}}' | grep -o '[0-9.]*:[0-9]*->' | sort -u)
[ "$published" = "127.0.0.1:$port->" ] || fail "published ports: $published"
curl -fsS "$base/" | grep -q '<div id="root">' || fail "page"
[ "$(curl -s -o /dev/null -w '%{http_code}' "$base/api/state")" = 401 ] || fail "open without a key"
key=$("${dc[@]}" exec -T api tenant-mcp keys create --label smoke 2>/dev/null | head -1)
auth=(-H "Authorization: Bearer $key" -H "Content-Type: application/json")
deals=$(curl -fsS "${auth[@]}" -d '{"locale":"en"}' "$base/api/session" | json 'len(d["state"]["deals"])')
[ "$deals" = 40 ] || fail "workspace has $deals deals"
reach=$(curl -fsS "${auth[@]}" -d '{"action":"delete"}' "$base/api/reach" |
  json '(d["exists"], d["with_filter_only"], d["with_rls_only"], d["answers"]["foreign"]["error"])')
[ "$reach" = "(1, 0, 0, True)" ] || fail "foreign data: $reach"
outcome=$(curl -fsS "${auth[@]}" "$base/api/audit" | json 'd["entries"][0]["outcome"]')
[ "$outcome" = not_found ] || fail "audit: $outcome"
"${dc[@]}" exec -T api tenant-mcp keys revoke 1 >/dev/null
[ "$(curl -s -o /dev/null -w '%{http_code}' "${auth[@]}" "$base/api/state")" = 403 ] || fail "revoked key works"
echo "demo deployment: ok"
