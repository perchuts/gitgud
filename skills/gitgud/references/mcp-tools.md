# Using gitgud Through Its MCP Tools

For clients whose shell can't write gitgud's files or reach Codeforces. The tools do the same as the commands, on the same files; how to coach is in SKILL.md and the other references.

| Tool | Same as |
|---|---|
| `gitgud_ping` | the handle, folders and version in use, and whether the server is outdated (`restart_required`) |
| `gitgud_refresh` | `gitgud digest --refresh` for one contest (`mashup`, `vc`, `live`) or only the submissions (`practice: true`), without the evidence |
| `gitgud_digest` | `gitgud digest --no-coaching --format json` from saved data. One of `mashup` (with an optional `letter`), `current`, `problem`, `session_id`, `vc`, `live`, `days` |
| `gitgud_coach_summary` | `gitgud coach --format json`; `closed_objectives: true` adds what was tried before |
| `gitgud_coach_history` | `gitgud coach history --format json` (all, or by `mashup_id` or `problem`), or one record by `review_id` or `objective_id` |
| `gitgud_coach_review_add` | `gitgud coach review add --json-stdin --format json` |
| `gitgud_hint_record` | `gitgud hint record --format json` |
| `gitgud_objective_propose` | `gitgud coach objective add --json-stdin --format json`, always `proposed` |
| `gitgud_objective_evaluate` | `gitgud coach objective evaluate ID --json-stdin --format json`, without `new_status` and `conclusion` |

**Only the user does these, in a terminal.** Give them the command, and don't say it is done until the data shows it:
- activate or reopen an objective: `gitgud coach objective update ID --status active --agree`
- close one: `gitgud coach objective update ID --status completed --conclusion "..."` (or `abandoned`, `superseded`)
- confirm an independent solve: `gitgud hint confirm-independent --problem 1817C`

Notes, grades, `done`, picking problems and importing a pasted statement also need the CLI. The tools never show ratings, tags or original problems; for those, the user can run the CLI with `--show-details`.

## Reviewing a contest

1. `gitgud_refresh`, if it is recent. Then check:
   - `refreshed: false`: Codeforces couldn't be reached. Say why (`reason`) and how old the saved data is.
   - `contest_synced: false`: the results of this contest are the saved ones (`freshness.unavailable` says why).
   - `mashups`: if a newer one was generated or started, the user may mean that one. Ask if it isn't clear.
2. `gitgud_digest` with the ID from step 1, not `latest` again: another contest can become the latest in between. A mashup's ID is its `local_id`, never the `contest_id` of its Gym contest.
3. Statements and code only where the reasoning matters, one problem at a time (`letter`, or `problem`): a client may cut a long result.
4. After your own assessment, `gitgud_coach_summary` and the earlier reviews of this contest: `gitgud_coach_history` for a mashup, `gitgud_digest` with `include_coaching: true` for the others.
5. Give the review, save its durable findings, and check them with `gitgud_coach_history`. The `scope` is `{"kind": "mashup", "mashup_id": LOCAL_ID}`, `{"kind": "vc", "contest_id": "1975"}` or `{"kind": "live", "contest_id": "1984"}`.

## Hints

`gitgud_digest` with `current: true` (or `mashup` and `letter`), `include_statement` and `include_code`; after a new submission, `gitgud_refresh` first (`practice: true` for an individual problem). Record the hint right away, naming the target from the digest: `session_id`, or `mashup_id` and `letter`; `problem` only without a session. It may also save a copy of the solution file the user linked.

## Objectives

- **Before proposing**, read `gitgud_coach_summary` with `closed_objectives: true`: something similar may have been tried. Ask the user to activate the proposal, with the command and the new `id`. Their "yes" in the chat isn't stored, and there is no field for it.
- **To evaluate**, open the sessions and mashups in its `progress` (`gitgud_coach_history` with `objective_id`). An evaluation never changes the status, not even `achieved`: recommend closing it in `follow_up`, and give the user the command.

## Saving exactly once

- Choose the `idempotency_key` before the first try and keep it for every retry of that record.
- **No answer, or `timeout`:** it may be saved. Look before trying again: `gitgud_coach_history` for reviews and evaluations, `gitgud_coach_summary` for proposals, the `hints` in `gitgud_digest` for hints. The same before repeating a write through the CLI.
- `duplicate: true` returns what was saved earlier (same key, same recent hint, or an open objective with the same title and intervention). If it isn't what you sent, use another key.
- Say that something is saved only when you have its `id`. If saving fails, give the user the text anyway, and say that it isn't saved and why.

## Errors: `{"error": KIND, "message": ...}`

- `invalid_input`: fix the arguments. `not_available_locally`: a wrong ID, or data that isn't there; a refresh may help.
- `codeforces`: network, key or API. Go on with saved data and say so.
- `storage`: gitgud's files can't be read or written. Don't work around it: tell the user.
- `restart_required`: gitgud was updated after the server started. Nothing was done: ask the user to restart the client, then repeat the call with the same key. Until then you can read saved data, but nothing new is saved.
- `setup`: the config doesn't work; `gitgud show` in a terminal says why. `internal`: tell the user.
