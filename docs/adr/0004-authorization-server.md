# ADR 0004: Ory Hydra issues the tokens, a small page of ours signs people in

Status: accepted, 2026-12-25

## Context

The MCP server is an OAuth resource server: it checks tokens and issues none. Something else has to
sign people in, ask for consent and issue tokens. It runs on a server shared with other projects,
so memory matters.

## Options

Both were started and measured idle on the same machine, with development settings.

| | Ory Hydra 26.2.0 | Keycloak 26.8.4 |
|---|---|---|
| Memory, idle | 20 MB | 580 MB |
| Client ID Metadata Documents | not advertised | behind a feature flag |
| Dynamic Client Registration | yes | yes |
| Sign-in and consent pages | ours to write | included |
| `resource` parameter (RFC 8707) | ignored | not tested |

Writing an authorization server was never an option: that is out of scope and a bad idea.

## Decision

Hydra. The difference in memory is larger than everything else in this stack together.

* `idp/` holds the sign-in and consent pages. In a client project a corporate directory replaces it.
* Hydra ignores the `resource` parameter that MCP clients must send, and would issue a token with an
  empty audience. The consent step reads `resource` from the original request, refuses anything that
  is not one of our endpoints, and grants it as the audience. The MCP server refuses tokens without
  it, so a mistake here closes access instead of opening it.
* Registration goes through our `/register`. Hydra answers with `"contacts": null`, and clients
  built on the official TypeScript SDK refuse that ([incident 3](../INCIDENTS.md)). Only grants that
  involve a person are open for registration there.
* The tenant is not a token claim. It is looked up by subject on every request (ADR 0001).

## Evidence

* `tests/http`: wrong audience, issuer, signature, algorithm, expired and ID tokens; key rotation.
* `tests/stack`: an unknown client registers, a person signs in and consents, tools work, a refresh
  keeps the audience, a foreign `resource` is refused. One test checks that Hydra alone still
  ignores `resource`; when that changes, the test fails and the workaround can go.
* pi 1.11.0 signed in through the same path on both protocol revisions, and so did pi with
  pi-mcp-adapter 7.0.1, which is built on the TypeScript SDK.

## Consequences

* Clients register through Dynamic Client Registration, which revision 2026-07-28 deprecates in
  favour of metadata documents. Anyone can register, so the consent page shows where the user will
  be sent back to, and a registered stranger without a membership row sees nothing.
* Changing a person's permissions takes effect when their token is refreshed, at most 10 minutes
  later. Removing the membership takes effect at once.
