# Using gitgud Through Its MCP Tools

Some clients (ChatGPT Work, for example) run shell commands where gitgud's files are read-only or Codeforces is unreachable. If the user registered gitgud's local MCP server, these tools do the same as the commands, with the same files, IDs and rules. The method doesn't change: evidence first (SKILL.md, section 3), then [mashup-and-vc-review.md](mashup-and-vc-review.md) and [coaching.md](coaching.md).

| Tool | Same as |
|---|---|
| `gitgud_ping` | which handle, folders and version the server uses |
| `gitgud_refresh` | `gitgud digest --mashup SELECTOR --refresh`, without the evidence itself |
| `gitgud_digest` | `gitgud digest --mashup SELECTOR --no-coaching --format json`, always from saved data |
| `gitgud_coach_summary` | `gitgud coach --format json` |
| `gitgud_coach_history` | `gitgud coach history --mashup ID --format json`, or `gitgud coach show REVIEW_ID --format json` |
| `gitgud_coach_review_add` | `gitgud coach review add --json-stdin --format json`; [cli-reference.md](cli-reference.md) explains the fields |

There are no tools yet for anything else: hints, objectives, single problems, virtual and live contests. Use the CLI for them if the shell allows it, and otherwise tell the user what couldn't be recorded. The tools never show ratings, tags or original problems; a user who asks for them can run the CLI with `--show-details`.

## A Mashup Review

1. `gitgud_refresh` when the contest is recent. Read three things:
   - `refreshed: false`: Codeforces couldn't be reached. Say why (`reason`) and how old the saved data is (`freshness`).
   - `mashup_synced: false` with `refreshed: true`: the public submissions are up to date, but this mashup's results are the saved ones. `freshness.unavailable` says why.
   - `mashups.pointers`: if `latest_generated` or `latest_started` isn't this mashup, the user may mean the newer one. Ask if the conversation doesn't settle it.
2. `gitgud_digest` with `mashup.local_id` from step 1, not with `latest-finished` again: another mashup can become the latest in between. `contest_id` is the Gym contest, and is never the ID to use for history or saving.
3. Load statements and code only where the reasoning matters, one `letter` at a time: a client may cut a long result.
4. After your own assessment: `gitgud_coach_summary`, and `gitgud_coach_history` with the same local ID.
5. Give the review, then save its durable findings with `scope: {"kind": "mashup", "mashup_id": LOCAL_ID}` and check them with `gitgud_coach_history`.

## Saving Exactly Once

- Choose the `idempotency_key` before the first try, and use the same one for every retry of that review.
- **No answer, or `error: timeout`:** the review may be saved. Look in `gitgud_coach_history` before trying again.
- **Never repeat a write through the other route** (CLI after MCP, or the reverse) without looking first, and then only with the same key.
- `duplicate: true` returns what an earlier call saved under that key. If it isn't your review, the key was taken: use another one.
- Say that a review is saved only when you have its `id`. If saving fails, still give the user the review, and say that it isn't saved and why.

## Errors

A failed call returns `{"error": KIND, "message": ...}`:
- `invalid_input`: fix the arguments. `not_available_locally`: the ID is wrong or the data isn't there; a refresh may help.
- `codeforces`: network, key or API trouble. Continue on saved data and say so.
- `storage`: gitgud's files can't be read or written. gitgud never starts over from an empty file, so don't work around it: tell the user.
- `setup`: the user's config doesn't work; they can run `gitgud show` to see why. `timeout`, `internal`: see above, or tell the user.
