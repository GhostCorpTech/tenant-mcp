# Experiments

Raw runs, one JSON object per line, exactly as the runner wrote them. All CRM records are synthetic.

| Folder | What | Used in the results |
|---|---|---|
| `00-smoke` | first contact, three development tasks | no |
| `01-dev`, `02-dev`, `03-dev` | development tasks while the harness, prompts and descriptions were being fixed; `01-dev` and `03-dev` were stopped early | no |
| `10-final-spoiled` | first final run. For `gpt-6-luna` the endpoint sometimes answered with a notice of its own instead of the model's answer, and the harness took it for the model's (docs/INCIDENTS.md, 2). Kept as evidence | only its `glm-5.3-flash` runs, see below |
| `11-final` | the final run. `gpt-6-luna` was run again from zero. Runs marked `carried_over_from` are the `glm-5.3-flash` runs of the first attempt: none of them contains a turn without a tool call, which is what a notice looks like | **yes** |

The final tasks, prompts and descriptions are the same in `10-final-spoiled` and `11-final`. The only
change between them is that the client now recognises the notice and counts it as a provider failure.

`ledger.json` is computed from the runs.
