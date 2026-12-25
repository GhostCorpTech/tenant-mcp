#!/usr/bin/env bash
# Official MCP conformance suite against a running `tenant-mcp dev` server.
#   conformance/run.sh http://127.0.0.1:8000/mcp
# Only scenarios that need no fixture tools are listed; baseline.yml explains the rest.
set -euo pipefail
url=${1:?usage: run.sh <mcp url>}
here=$(cd "$(dirname "$0")" && pwd)
suite=(npx --yes @modelcontextprotocol/conformance@0.2.0 server --url "$url"
  --expected-failures "$here/baseline.yml")

run() {
  local version=$1
  shift
  for scenario in "$@"; do
    echo "== $version $scenario"
    if ! output=$("${suite[@]}" --spec-version "$version" --scenario "$scenario" 2>&1); then
      echo "$output"
      exit 1
    fi
    grep -E '^Passed' <<<"$output"
  done
}

run 2026-07-28 server-stateless http-header-validation caching tools-list \
  dns-rebinding-protection input-required-result-unsupported-methods
run 2025-11-25 server-initialize tools-list dns-rebinding-protection
echo "conformance: ok"
