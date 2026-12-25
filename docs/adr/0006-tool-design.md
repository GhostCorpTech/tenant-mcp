# ADR 0006: The product ships the task-shaped tools

Status: accepted, 2026-12-25

## Context

The server can offer the CRM as 41 tools, one per API method, or as 11 tools shaped after requests.
The experiment compared them on 40 tasks ([EVALUATION](../EVALUATION.md)).

## Evidence

There is no reliable difference in the share of solved tasks. The task-shaped set needs about a third
fewer input tokens and tool calls than the terse API set, and half the tokens of the well-described one.
The failures of the API sets concentrate where a question needs a join ("deals without an open task") or
where many small writes follow each other.

The same request in the demo, with both designs side by side:

![Left, 41 tools: each task is created by a call of its own. Right, 11 tools: two calls](../media/compare-light.png)

## Decision

`/mcp` serves the task-shaped set. The API sets stay in the code for the comparison, behind the `TOOLSETS`
setting, and are off by default.

* A tool may read several tables and may write to several records at once, in one transaction.
* Every question that needs a join and comes up in real requests gets a filter, such as
  `without_open_tasks`.
* Search tools that hide something by default say so in the description.

## Consequences

A request nobody thought of may not fit the tools. The API set covers everything the database can do; the
task-shaped set covers what we expected. In development it lacked "customers in this city" until a task
asked for it. The audit log shows which tools are used and how they fail, which is where the next tool
should come from.
