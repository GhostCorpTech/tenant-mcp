# ADR 0001: Two lines of tenant isolation, and foreign keys as a third

Status: accepted, 2026-12-25

## Context

All tenants share one database. An AI agent composes the calls, so ids in arguments can be
guessed, copied from another conversation or injected through a note. The server must not return,
change or confirm the existence of another tenant's record, even after an ordinary programming
mistake such as a forgotten `WHERE`.

## Options

1. **A database or schema per tenant.** Strong isolation, but every migration runs once per tenant
   and connection pools multiply. Demo workspaces are created and dropped all day.
2. **Shared tables, filter in code only.** Simple. One forgotten filter is a leak.
3. **Shared tables, filter in code, row-level security below it.** Two independent mechanisms.

## Decision

Option 3.

* Every statement in `crm/store.py` gets its filter from one method, `Crm._scope`.
* Row-level security repeats the rule in the database. The server connects as `crm_app`, which
  owns no tables and has no `BYPASSRLS`; tables use `FORCE ROW LEVEL SECURITY`. A catalog test
  fails if a table is added without a policy.
* The tenant is looked up by token subject in `crm.members` on every request. It is never read
  from a tool argument. Removing a membership cuts access off at once, before the token expires.
* The tenant is set with `set_config(..., is_local => true)`, so it ends with the transaction. At
  session level it would reach the next request that gets the same pooled connection.
* Foreign keys are composite, `(tenant_id, company_id)`. Postgres checks foreign keys with
  row-level security bypassed, so a plain key would accept another tenant's id and reveal through
  the error whether it exists.
* A foreign record and a missing record produce the same error text.

## Evidence

`tests/isolation`:

* random operations aimed at another tenant, run with both lines up and with each line alone;
* the negative control: with both lines off, every aimed probe must be reported as a leak;
* controls for the two mistakes above: a session-level setting does leak through the pool, and a
  plain foreign key does accept a foreign row.

The negative control paid off on its first run. The checker only recognised records of one marked
tenant and missed a listing that returned rows of others. It now treats any record outside the
caller's own set as a leak.

## Limits

* Row-level security trusts `app.tenant_id`. Code that can run arbitrary SQL as `crm_app` can set
  another tenant. It protects against forgotten filters, not against SQL injection; injection is
  prevented by composing statements only with `psycopg.sql` and parameters.
* Record ids come from shared sequences, so gaps hint at how much other tenants write.
* `crm_admin` bypasses the rules. Only provisioning uses it; the MCP server never receives it.
