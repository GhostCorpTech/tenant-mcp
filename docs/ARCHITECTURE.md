# Architecture

```mermaid
flowchart LR
  client["AI client<br/>(pi, Inspector, the demo agent)"]
  hydra["Ory Hydra<br/>issues tokens"]
  idp["sign-in and<br/>consent pages"]
  nginx["nginx"]
  subgraph replicas["MCP server, 3 equal replicas"]
    http["token check<br/>scope challenge"] --> call["tool call pipeline"] --> store["CRM store<br/>tenant filter"]
  end
  pg[("Postgres<br/>row-level security")]

  client -- "1. sign in" --> hydra
  hydra <--> idp
  client -- "2. tools/call + token" --> nginx --> http
  http -. "public keys" .-> hydra
  store --> pg
```

The server keeps nothing in memory between requests except signing keys, so any replica answers any
request, including the second half of a confirmation.

## One tool call

`server/app.py`, in this order:

1. **Token** (`server/auth.py`). Signature, algorithm, issuer, expiry and audience. The raw token is
   dropped right after the check, so nothing further down can pass it on.
2. **Permission.** A write tool with a read-only token gets HTTP 403 `insufficient_scope` with a
   `WWW-Authenticate` challenge. The tool name comes from the `Mcp-Name` header, which the transport
   has to compare with the body. Old clients send no such header and get a tool error instead.
3. **Arguments.** Validated by Pydantic. The error names the field and the problem but does not
   repeat the value. `null` means "not passed".
4. **Rate limit.** One token bucket per tenant in Postgres, shared by all replicas, taken in a short
   transaction of its own.
5. **One transaction** for the rest:
   - bind the tenant that the token's subject belongs to;
   - look for a stored result of the same write;
   - ask for confirmation if the action is dangerous;
   - run the tool;
   - store the result and write the audit entry.

A change without its audit entry cannot be committed, and neither can a stored result without its
change.

## Confirmations

Deleting anything and changing more than five records at once return `input_required`. The question
names the records and counts what disappears with them. `requestState` is encrypted by the SDK and
bound to the caller, the tool, its arguments and ten minutes. We add two things:

- a **nonce** that doubles as an idempotency key, so one "yes" works once, and a repeat of the same
  request returns the first answer;
- a **digest of what was agreed to**. If the situation has changed since the question, the person
  is asked again.

Clients on revision 2025-11-25 cannot be asked without a session, so they get a refusal
([ADR 0002](adr/0002-protocol-versions.md)).

## Isolation

[ADR 0001](adr/0001-tenant-isolation.md). In short: a filter in every statement, row-level security
under a role that cannot bypass it, composite foreign keys, and the same answer for a foreign and a
missing record.

The demo has a page that calls a tool with another company's record id and shows what each line of
defence does alone:

![Foreign and missing records get the same answer](media/foreign-dark.png)

## Code map

| Path | What |
|---|---|
| `src/tenant_mcp/crm/` | All SQL. Knows nothing about MCP |
| `src/tenant_mcp/server/` | MCP server: pipeline, tokens, confirmations, retries, audit |
| `src/tenant_mcp/server/toolset_task.py` | 11 tools shaped after tasks: the product |
| `src/tenant_mcp/server/toolset_api.py` | 41 tools, one per API method, in two wordings: the comparison |
| `src/tenant_mcp/idp/` | Sign-in and consent pages for Hydra |
| `src/tenant_mcp/agent/` | A small agent. Reaches the CRM through MCP only |
| `src/tenant_mcp/demo/` | API of the public demo |
| `src/tenant_mcp/migrations/` | Schema, roles, policies |
| `eval/` | 60 tasks, the judge, the runner, raw runs, the analysis |
| `loadtest/` | Latency, a killed replica, lost answers |
| `conformance/` | The official MCP suite with an explained baseline |
| `web/` | Demo frontend |

## Database roles

| Role | Used by | Can |
|---|---|---|
| `crm_app` | MCP server | Read and write one tenant at a time. Append to the audit log |
| `crm_admin` | demo, evaluation | Create and drop tenants. Bypasses row-level security |
| `idp_app` | sign-in page | Read accounts |
| `demo_app` | demo | Keys, limits, workspaces |
| migration user | `tenant-mcp migrate` | Owns the schema. Never serves requests |

## Tracing

The SDK opens an OpenTelemetry span per message and continues the trace from the request's `_meta`.
The trace id is stored in the audit log. Set `OTEL_EXPORTER_OTLP_ENDPOINT` to export spans.
