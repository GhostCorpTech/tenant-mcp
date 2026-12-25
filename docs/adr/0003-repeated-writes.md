# ADR 0003: A repeated write must not write twice

Status: accepted, 2026-12-25

## Context

In revision 2026-07-28 a dropped response cannot be resumed: the client sends the request again
under a new id. If the first one had already committed, a plain "create task" makes two tasks.
Agents also repeat calls on their own after a timeout.

## Options

1. **An `idempotency_key` tool argument.** Visible to the model, which has to invent keys, and it
   costs tokens in every schema.
2. **A key in `_meta`.** The client program sets it once per logical call and keeps it on a retry.
   Costs the model nothing, but clients we do not control will not send it.
3. **Recognise repeats by content.** Works with any client, but may mistake a deliberate second
   call for a repeat.

## Decision

2, with 3 as a fallback for clients that send no key.

* `_meta["online.ghostcorp/idempotency-key"]` covers every write for 24 hours. The same key with
  other arguments is an error.
* Without a key, an identical *create* call by the same user within 60 seconds returns the first
  result and says so in the text. Any update or delete in between resets this: the same call is
  then a new wish.
* Updates without a key are always applied. Answering them from memory would break A → B → A.
* A confirmation carries a nonce that acts as the key, so one "yes" works once, and a retry after
  a lost response gets the original answer.

The stored response is written in the transaction of the change itself. A concurrent repeat waits
on the primary key and then reads the result of the first call.

## Evidence

`tests/server/test_requests.py`: five concurrent calls with one key create one record; A → B → A
ends at A; a consent used twice deletes once and answers twice. The load test kills a replica
while writes are running and counts duplicates.

## Consequences

Two identical records on purpose within a minute need a different argument or an explicit key. The
text of the reply tells the model so.
