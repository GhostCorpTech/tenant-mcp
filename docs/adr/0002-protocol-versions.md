# ADR 0002: Serve both protocol revisions, dangerous actions only on the new one

Status: accepted, 2026-12-25

## Context

Revision 2026-07-28 removed sessions and the `initialize` handshake. Any replica can answer any
request, and a question to the user is a result (`input_required`) followed by a retry. In
2025-11-25 the server asks by sending its own request over a session kept in one process.

Real clients are in between. pi 1.11.0 supports both revisions but opens with `initialize` by
default, so a server that speaks both gets the old one unless the user sets
`"protocol": "2026-07-28"`.

## Options

1. **New revision only.** Simplest, and a default pi installation cannot connect. The SDK also has
   no switch for refusing the old one.
2. **Both, with sessions for old clients.** Everything works everywhere, but sessions live in the
   memory of one process. That requires sticky routing, and killing a replica breaks its clients.
3. **Both, stateless on both sides.** Old clients read and write; the one thing they cannot do is
   answer a question in the middle of a call.

## Decision

Option 3 (`stateless_http=True`). A dangerous action called over the old revision is refused with a
text that names the reason. It is never executed without a confirmation.

## Evidence

* Official suite 0.2.0: `conformance/run.sh`, both revisions, in CI. `baseline.yml` lists the
  checks that need fixture tools or features this server does not have.
* pi 1.11.0 with a real model answered a lookup question over both revisions.
* pi 1.11.0 with pi-mcp-adapter 7.0.1 over 2026-07-28: showed the confirmation question to the
  person and deleted the record after "yes". pi alone has no way to ask and reports that nothing was
  deleted.
* MCP Inspector 2.20.0 (CLI): tool call.

## Consequences

Replicas stay interchangeable. Users of old clients have to finish dangerous actions elsewhere
until their client moves to 2026-07-28.
