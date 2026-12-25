# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), versions follow
[Semantic Versioning](https://semver.org/).

## [1.0.0] - 2026-12-25

### Added

- MCP server for a multi-tenant CRM: protocol revision 2026-07-28, compatible with 2025-11-25,
  stateless, any number of replicas.
- Two lines of tenant isolation, a filter in code and row-level security, with property-based tests
  and a negative control.
- OAuth with Ory Hydra: audience check, separate read and write permissions, scope challenges,
  sign-in and consent pages.
- Confirmations for dangerous actions through `input_required`.
- Writes that survive a repeated request, an append-only audit log, a rate limit per tenant,
  OpenTelemetry.
- Three tool designs compared on 40 tasks judged by the state of the database. Raw runs are in the
  repository.
- Load tests: one and three replicas, a killed replica, lost answers.
- Public demo with access keys, live CRM, comparison of tool designs and a page for reaching foreign
  data.
