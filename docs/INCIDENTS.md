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
