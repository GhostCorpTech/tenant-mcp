# Roadmap

Version 1.0 covers the CRM, the server, authorization, the experiment and the demo. What follows is
known and deliberately left out.

## Known gaps

- **A field cannot be cleared through a tool.** `null` means "not passed"
  ([incident 1](INCIDENTS.md)). A separate `clear` argument would solve it.
- **Clients on revision 2025-11-25 cannot delete.** They have no way to be asked without a session
  ([ADR 0002](adr/0002-protocol-versions.md)).
- **Client ID Metadata Documents.** Hydra 26.2 does not advertise them, so clients register
  dynamically, which the specification deprecates ([ADR 0004](adr/0004-authorization-server.md)).
- **Permissions follow the token.** Taking away `crm:write` works at the next refresh, up to ten
  minutes later. Removing a membership works at once.

## Ideas

- Permissions per record type, for example "deals yes, contacts no".
- An experiment with a real client that loads tools on demand: it may shrink the price of 41 tools.
- The same three designs with longer conversations, where definitions are paid for on every turn.
