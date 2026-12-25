# Incidents

Things that broke while this project was being built, how they showed up and what changed.

## 1. A tidy schema made the model invent data (2026-12-25)

**Symptom.** pi with `gpt-6-luna`, connected to the running stack, answered "I couldn't find any
deals in the CRM". The CRM had 40.

**How it was found.** The audit log keeps the names of the fields a caller passed. It showed that
`search_deals` had been called with every optional argument filled in. The client's log had the
values: `"text": "", "company_id": 0, "stages": [], "min_amount": 0, "max_amount": 0,
"close_from": "0001-01-01"`. The server did what it was told and returned deals worth at most 0.

**Cause.** Our own clean-up. Pydantic describes an optional argument as "number or null". We
removed the "or null" to save tokens. This endpoint makes the model write every property, so it had
no way to say "not set" and filled the gaps. For an update it proposed
`{"deal_ids": [1005], "stage": "negotiation", "amount": 0, "close_date": "1970-01-01",
"title": "placeholder"}`: one call would have ruined the deal without any error.

**Change.** Schemas keep `null`, and the server treats `null` as "not passed". On the same prompts
the model then sent `null` for everything it did not need. `test_null_means_not_passed` keeps it
that way. The calls went through a third-party OpenAI-compatible endpoint, so we do not know
whether the model or the endpoint is responsible for filling in every property.

**Trade-off.** A field cannot be cleared through a tool, because `null` no longer means "empty".

## 2. The endpoint spoke for the model (2026-12-25)

**Symptom.** In the first final run `gpt-6-luna` failed about one task in eleven, many of them
trivial. It reported things like "I couldn't access the CRM" without having called a single tool.

**How it was found.** By reading the failures one by one instead of only their rate. Twelve of them
ended with the same text in Chinese: this site serves coding clients only, the current client is not
supported. The third-party endpoint had put this notice in place of the model's answer, with status
200 and in the usual format. Our client took it for the model's words, added it to the conversation
and asked the model to report. The model then honestly reported that access was not supported.

**Extent.** 24 of the 33 failures of that model contain such a turn. Development runs had a few as
well. Runs of `glm-5.3-flash` have none.

**Change.** An answer without tool calls that contains the notice counts as a provider failure and is
repeated, like a dropped connection. Runs now keep every turn in which the model only talks, so an
unknown notice can be found later. `gpt-6-luna` was run again from zero; the spoiled data stays in
`eval/experiments/10-final-spoiled`.

**What we did not do.** We did not make the client look like one of the supported ones. Which
clients an endpoint serves is its decision.

**Lesson.** Status 200 and a valid format do not mean that the model answered. If an endpoint sits
between you and the model, look at the raw text of failures before drawing conclusions about the
model.

## 3. A null in somebody else's answer locked out most clients (2026-12-25)

**Symptom.** Our own OAuth tests were green and pi's built-in MCP client signed in without trouble.
pi with `pi-mcp-adapter` did not get past the first step: "contacts: expected array, received null".

**Cause.** Hydra 26.2 answers a client registration with `"contacts": null` when the client sent no
contacts. The adapter uses the official TypeScript SDK, which expects an array or nothing. The
Python SDK, which our tests use, accepts the null. Every client built on the TypeScript SDK would
have failed the same way.

**Change.** The sign-in app got a `/register` endpoint, and the metadata of Hydra points there. It
passes the request to Hydra, leaves nulls out of the answer, and opens registration only for grants
that involve a person. A stack test checks both answers, ours and the bare one, so we will know when
the workaround is no longer needed. After that the same client signed in, asked for a delete, showed
our question to the person and carried the delete out.

**Lesson.** A test suite with one client library proves that this library works. Try at least one
client written by somebody else on another SDK.
