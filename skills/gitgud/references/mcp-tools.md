# Using gitgud Through Its MCP Tools

Some clients (ChatGPT Work, for example) run shell commands where gitgud's files are read-only or Codeforces is unreachable. If the user registered gitgud's local MCP server, these tools do the same as the commands, with the same files, IDs and rules. The method doesn't change: this page only says which tool does what, and SKILL.md and the other references say how to coach.

| Tool | Same as |
|---|---|
| `gitgud_ping` | which handle, folders and version the server uses, and whether it is older than the gitgud on disk (`restart_required`) |
| `gitgud_refresh` | `gitgud digest --refresh` for one contest (`mashup`, `vc`, `live`) or only the submissions (`practice: true`), without the evidence itself |
| `gitgud_digest` | `gitgud digest --no-coaching --format json`, always from saved data. One scope: `mashup` (with an optional `letter`), `current`, `problem`, `session_id`, `vc`, `live` or `days` |
| `gitgud_coach_summary` | `gitgud coach --format json`; with `closed_objectives: true` also what was tried before |
| `gitgud_coach_history` | `gitgud coach history --format json` (all, or by `mashup_id` or `problem`), or `gitgud coach show ID --format json` with `review_id` or `objective_id` |
| `gitgud_coach_review_add` | `gitgud coach review add --json-stdin --format json`; [cli-reference.md](cli-reference.md) explains the fields |
| `gitgud_hint_record` | `gitgud hint record --format json` |
| `gitgud_objective_propose` | `gitgud coach objective add --json-stdin --format json`, always as `proposed` |
| `gitgud_objective_evaluate` | `gitgud coach objective evaluate ID --json-stdin --format json`, without `new_status` and `conclusion` |

**Only the user does these, in a terminal.** Give them the command, and don't say it is done until the data shows it:
- activate or reopen an objective: `gitgud coach objective update ID --status active --agree`
- close one: `gitgud coach objective update ID --status completed --conclusion "..."` (or `abandoned`, `superseded`)
- confirm that a solve was independent: `gitgud hint confirm-independent --problem 1817C`

Notes and their grades (also those the user takes on a contest, which `gitgud_digest` shows), `done`, picking problems and importing a pasted statement also need the CLI. The tools never show ratings, tags or original problems; a user who asks for them can run the CLI with `--show-details`.

## Reviewing a Contest

1. `gitgud_refresh` when the contest is recent, with `mashup`, `vc` or `live` (`latest` works for the last two). Read three things:
   - `refreshed: false`: Codeforces couldn't be reached. Say why (`reason`) and how old the saved data is (`freshness`).
   - `contest_synced: false` with `refreshed: true`: the submissions are up to date, but this contest's results are the saved ones. `freshness.unavailable` says why.
   - `mashups`: if `latest_generated` or `latest_started` isn't this mashup, the user may mean the newer one. Ask if the conversation doesn't settle it.
2. `gitgud_digest` with the ID from step 1 (`mashup.local_id`, or `contest_id` of a virtual or live contest), not with the latest one again: another contest can become the latest in between. A mashup's `contest_id` is its Gym contest, and is never the ID to use for history or saving.
3. Load statements and code only where the reasoning matters, one problem at a time (`letter` in a mashup, `problem` elsewhere): a client may cut a long result.
4. After your own assessment: `gitgud_coach_summary`, and the earlier reviews of the same contest. For a mashup, `gitgud_coach_history` with its local ID; for the others, `gitgud_digest` with `include_coaching: true`.
5. Give the review, then save its durable findings and check them with `gitgud_coach_history`. The `scope` is `{"kind": "mashup", "mashup_id": LOCAL_ID}`, `{"kind": "vc", "contest_id": "1975"}` or `{"kind": "live", "contest_id": "1984"}`.

## Hints and Debugging

1. `gitgud_digest` with `current: true` (or `mashup` and `letter`), `include_statement` and `include_code`. Coaching memory isn't needed. If the user mentions a new submission, `gitgud_refresh` first (`practice: true` for an individual problem).
2. Help as [hints-and-debugging.md](hints-and-debugging.md) says, and record it right away with `gitgud_hint_record`, naming the target from the digest: `session_id`, or `mashup_id` and `letter`. `problem` is for one without a session. Leave `phase` out if you aren't sure.
3. A hint may also save a copy of the solution file the user linked, as with the CLI.

## Objectives and Longer Reviews

1. For a period: `gitgud_refresh` with `practice: true`, `gitgud_digest` with `days: 30`, your own reading, and then `gitgud_coach_summary` ([training-analysis.md](training-analysis.md)).
2. **Before proposing**, read `gitgud_coach_summary` with `closed_objectives: true`: something similar may have been tried. A proposal counts nothing until the user activates it, so ask them, and give the command with the new `id`. Their "yes" in the chat isn't stored, and there is no field for it. `horizon` starts at the activation; for a date, use `days`.
3. **To evaluate**, look at the sessions and mashups in the objective's `progress` (`gitgud_coach_history` with `objective_id`) and open the ones that matter with `gitgud_digest`. Then `gitgud_objective_evaluate`. It only appends the evaluation: even `achieved` leaves the objective active. If it should be closed, recommend that in `follow_up`, with the reason, and give the user the command.

## Saving Exactly Once

- Choose the `idempotency_key` before the first try, and use the same one for every retry of that record.
- **No answer, or `error: timeout`:** it may be saved. Look before trying again: `gitgud_coach_history` for reviews and evaluations, `gitgud_coach_summary` for proposals, the `hints` in `gitgud_digest` for hints.
- **Never repeat a write through the other route** (CLI after MCP, or the reverse) without looking first, and then only with the same key.
- `duplicate: true` returns what an earlier call saved: under that key, or the same hint within ten minutes, or an open objective with the same title and intervention. If it isn't what you sent, the key was taken: use another one.
- Say that something is saved only when you have its `id`. If saving fails, still give the user the review or the hint, and say that it isn't saved and why.

## Errors

A failed call returns `{"error": KIND, "message": ...}`:
- `invalid_input`: fix the arguments. `not_available_locally`: the ID is wrong or the data isn't there; a refresh may help.
- `codeforces`: network, key or API trouble. Continue on saved data and say so.
- `storage`: gitgud's files can't be read or written. gitgud never starts over from an empty file, so don't work around it: tell the user.
- `restart_required`: gitgud was updated after the server started, so refreshing and saving are off, and this call did nothing. Ask the user to restart the client, and then repeat the call with the same `idempotency_key`. Until then you can still read saved data: say how old it is, and that nothing new is saved.
- `setup`: the user's config doesn't work; they can run `gitgud show` to see why. `timeout`, `internal`: see above, or tell the user.
