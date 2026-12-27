# gitgud CLI Reference for Agents

Run `gitgud <command> --help` if a flag is unclear. All commands below assume `--handle` is configured in `~/.config/gitgud/config` (otherwise pass `--handle HANDLE`).

## Exit Codes & Streams

- `stdout`: structured output (`--format json`, `--format markdown`, or terminal text).
- `stderr`: `[gitgud] ...` progress lines (suppress with `--no-progress`) and error messages.
- Exit codes:
  - `0`: success
  - `1`: unexpected runtime or corrupted durable file error
  - `2`: invalid CLI arguments, schema validation error, agreement-gate refusal, or skill conflict
  - `3`: target not found or local data unavailable (no active problem, unknown ID, no cached statement/code)
  - `4`: Codeforces API or network failure while syncing submissions (a mashup that can't be synced is reported in `freshness.unavailable` instead, with exit `0` if there are saved results)

## Structured Context (`gitgud digest`)

`gitgud digest` is read-only and never picks problems or closes sessions.

```bash
# Compact longitudinal overview (last 30 days, cached)
gitgud digest --days 30 --format json

# The same without earlier coaching reviews and objectives, for a first look of your own (any scope and format)
gitgud digest --days 30 --no-coaching --format json

# Active individual problem with statement & code
gitgud digest --current --include-statement --include-code --format json

# Freshly finished mashup (always pass --refresh if the user just finished it)
gitgud digest --mashup latest-finished --refresh --format json

# Single mashup letter during contest or upsolving
gitgud digest --mashup upsolving --problem D --refresh --include-statement --include-code --format json

# Specific mashup, session, problem, virtual contest or live round
gitgud digest --mashup a1b2c3d4e5f60708 --format json
gitgud digest --session 1234567890ab --format json
gitgud digest --problem 1817C --include-statement --include-code --format json
gitgud digest --vc 1975 --format json
# the newest live round, with its results read again
gitgud digest --live latest --refresh --format json
```

### Mashup Selectors
`gitgud digest` distinguishes four states explicitly (also listed under `mashups.pointers` in the overview digest):
- `latest` / `latest-generated`: newest created mashup record (may not be started yet).
- `latest-started`: newest mashup with a synced participation start.
- `latest-finished`: newest mashup with a finished report.
- `upsolving` / `latest-upsolving`: newest finished mashup with open letters or post-contest upsolve activity.
- `<LOCAL_ID>` (full or >=6-char unique prefix) or `gym:<CONTEST_ID>`.

### Fields worth knowing
- `mashups.pointers` (overview and `--mashup`): the local IDs of the latest generated, started and finished mashups, to notice a newer one than the one shown.
- `freshness.submissions_last_checked`: when gitgud last synced; `newest_submission_at`: when the user last submitted.
- `virtual_contest` / `live_contest`: `contest_timeline` has the user's notes (`type: "note"`: `text`, `confidence` or `null`, `phase` `before` or `during`, `number`), submissions (`type: "submission"`) and recorded hints (`type: "hint"`, with a `phase` of their own) by `elapsed_seconds`; `problems` has a `note_count` each. `notes` holds gitgud's own remarks, not the user's.
  - `upsolve_timeline` has what came after, by `since_end_seconds`: later notes, hints, and practice submissions on problems left unsolved, up to the first AC. `problems[].upsolve` sums those submissions up (`null` without any; `solved_at` is `null` until there is an AC). `problems[].status` and `attempts` are always about the contest itself. A note with a `session_id` was taken in a practice session.
  - `correct` is the user's own judgment of the idea (`gitgud vc grade`, `gitgud mashup grade`), not a verdict: `true`, `false`, or `null` when they haven't graded it, which says nothing about the idea.
  - `note_timing.source` is `official` (times count from the Codeforces start) or `local` (from when the user ran `gitgud vc start CONTEST_ID`, because no participation is synced: `phase` is `null`).
  - `unassigned_notes` are on the same contest but fit no known participation. Don't merge them into this one.
  - Notes without a saved report still give a digest: score, timing and `prior_exposure` are `null` (unknown, not "none"), and `freshness.unavailable` has `contest_report`.
  - `contest_report:ID` in `freshness.unavailable`: there are later notes, or a later participation, than what is shown. Don't review the older one as the latest: refresh, or tell the user.
- `mashup`: the notes in `contest_timeline` and `upsolve_timeline` have the same `number`, `confidence` and `correct`.
- `contest_calibration` (overview): the ideas graded on contests by confidence `bucket`, apart for `virtual`, `live`, `mashup` and `upsolving` (after the end); each only if it has ideas with a confidence. `practice.confidence_calibration` has those of practice. Read `ungraded` first: failed ideas are the easiest to leave ungraded. Then `graded`: an `accuracy` from fewer than 20 says little yet.
- `smart_topics` is `null` without `--show-topics`, and `coaching` is `null` with `--no-coaching` (left out, not empty).
- `revised_by` (every listed review): IDs of later reviews that revise it.
- `recurring_patterns` / `patterns`: `reviews` counts discussion, `events` distinct training events, and `hypotheses` has each claim with its `id`, `status` and evidence (`supporting`, `contradicting`, `inconclusive`, `unclassified`). See [coaching.md](coaching.md), section 3. `gitgud coach` shows the first 3 hypotheses of a theme, out of `hypothesis_count`.
- `objective.progress.is_due` is `true`, `false` or `null` (unknown: the practice log was cleared after the objective began, `evidence_incomplete: true`). `coach` lists them in `due_objective_ids` and `due_unknown_objective_ids`.

## Notes During a Contest (`gitgud vc`, `gitgud live`)

The user takes them while playing. They are the user's own words: read them with `gitgud digest`, and suggest the commands instead of writing notes for them. All but the last work offline; none does anything on Codeforces.

```bash
gitgud vc start 1975
gitgud vc note B "exchange argument works" 80
gitgud vc status
gitgud vc notes
gitgud vc notes 1975 B
gitgud vc finish
gitgud vc 1975
```

`gitgud live start 1984`, `gitgud live note A "..." 90` and the rest do the same for a live round. `start` exits `2` while another contest is open, and `note` exits `3` when none is. In a mashup it is `gitgud mashup note B "..."`, without `start` or `finish`: on the latest one, or on the one named by its Gym contest ID (`gitgud mashup note 555001 B "..."`) or `--id`. If the contest or the kind was a mistake, `gitgud vc move 1975 1984` or `gitgud vc move 1975 live` corrects it: only after the user confirms it.

Afterwards, also offline:

```bash
# a note while upsolving, even days later: it names the contest and needs no start, which would count as playing it again
gitgud vc note 1975 E "it was parity" 70
# which ideas were correct, by the numbers of `gitgud vc notes`; without grades it lists the notes and asks
gitgud vc grade 1975 3+ 4-
# the same in a mashup: the latest one with notes, or the one named by its Gym contest ID or --id
gitgud mashup grade 2+ 5-
```

Only the user knows whether an idea was correct. Suggest `grade`, or run it with the grades they told you; never grade from a verdict or from your own reading of the note.

## Persistent Coaching Memory (`gitgud coach`)

```bash
# Inspect coaching state
gitgud coach --format json
gitgud coach history --days 60 --format json
gitgud coach history --theme greedy --format json
gitgud coach history --mashup a1b2c3d4e5f60708 --format json
gitgud coach objectives --active --format json
gitgud coach objectives --due --format json
gitgud coach objectives --all --format json
gitgud coach objective sessions obj_1234567890ab --format json
gitgud coach patterns --format json
gitgud coach show rev_1234567890ab --format json
```

### Structured Writes via `--json-stdin`

Prefer `--json-stdin` for multiline text, LaTeX, or nested facts/interpretations:

```bash
gitgud coach review add --json-stdin --format json <<'EOF'
{
  "scope": {"kind": "mashup", "mashup_id": "a1b2c3d4e5f60708", "label": "Mashup a1b2c3d4"},
  "summary": "Lost 28m debugging B after coding an unverified greedy transition.",
  "refs": [{"kind": "mashup", "id": "a1b2c3d4e5f60708", "label": "trio 2/3"}],
  "facts": [
    {"text": "B had 2 WAs before AC (23m from first submission to AC).", "evidence": "timeline"}
  ],
  "interpretations": [
    {
      "text": "Committed to coding before testing small n<=5 counterexamples.",
      "kind": "pattern",
      "confidence": "medium",
      "tags": ["greedy-verification", "pre-submit-testing"]
    }
  ],
  "recommendations": ["Write a 10-line brute force before submitting any non-proved greedy in B/C."],
  "source": {"agent": "claude", "model": "opus"},
  "idempotency_key": "review-mashup-a1b2c3d4-v1"
}
EOF
```

Optional fields of an interpretation, to say what new evidence means for an earlier one (its ID is the review's plus its position, `rev_1234567890ab#1`; `coach patterns` lists them):

- `hypothesis`: the ID of the earlier interpretation. An unknown one exits `3`.
- `supporting_refs`, `contradicting_refs`, `inconclusive_refs`: lists of `{"kind", "id"}`, with kind `mashup`, `session`, `vc` or `live` for the training event.
- `status`: `open`, `refuted` or `outdated`. The last two need `hypothesis` (else exit `2`).

```bash
# A later mashup contradicts an earlier hypothesis, which is kept but no longer open
gitgud coach review add --json-stdin --format json <<'EOF'
{
  "scope": {"kind": "mashup", "mashup_id": "0f1e2d3c4b5a6978"},
  "summary": "Tested both B/C conjectures on small cases before coding; no rejections.",
  "facts": ["Brute force noted before the first submission on B and on C (2 of 2 opportunities)."],
  "interpretations": [
    {
      "text": "Third mashup in a row with conjectures tested first: the habit has changed.",
      "kind": "strength",
      "confidence": "medium",
      "tags": ["greedy-verification"],
      "hypothesis": "rev_1234567890ab#1",
      "contradicting_refs": [{"kind": "mashup", "id": "0f1e2d3c4b5a6978"}],
      "status": "outdated"
    }
  ],
  "idempotency_key": "review-mashup-0f1e2d3c-v1"
}
EOF
```

`"revises": "rev_..."` at the top level of a review corrects a whole earlier review of the same evidence.

```bash
# Propose an objective (stays status=proposed until user agrees)
gitgud coach objective add --json-stdin --format json <<'EOF'
{
  "title": "Verify greedy conjectures on small n before coding",
  "description": "High-confidence unproved greedies cost repeated WAs in recent mashups.",
  "intervention": "Before implementing a greedy in B/C, test n<=5 against brute force or write a 2-line exchange proof.",
  "success_criteria": "Zero WAs caused by false greedy assumptions across the next 3 mashups.",
  "horizon": {"kind": "mashups", "target_count": 3},
  "idempotency_key": "obj-greedy-verify-2026-12"
}
EOF

# Activate ONLY after explicit user agreement
gitgud coach objective update obj_1234567890ab --status active --agree --reason "User agreed" --format json

# Append an evaluation (verdicts: improving, mixed, no_change, regressed, inconclusive, achieved)
gitgud coach objective evaluate obj_1234567890ab --json-stdin --format json <<'EOF'
{
  "verdict": "improving",
  "summary": "Zero greedy WAs in 3 subsequent mashups; brute force caught one bad claim on B.",
  "facts": ["0 greedy WAs across 3 mashups"],
  "interpretation": "Pre-coding check prevented wasted implementation time.",
  "mashup_refs": ["m1", "m2", "m3"],
  "new_status": "completed",
  "conclusion": "Habit internalized; retire objective.",
  "idempotency_key": "eval-obj-123-m3"
}
EOF
```

## Hint Tracking (`gitgud hint`)

Levels: `1` Socratic nudge, `2` directional hint, `3` structural observation, `4` key insight / partial solution, `5` full solution / editorial.
Categories: `conceptual`, `debugging`, `counterexample`, `implementation`, `proof`, `editorial`.
Phases: `solving`, `upsolve`, `post_solve`.

```bash
gitgud hint record --level 1 --type conceptual --text "Check what happens when two equal elements are adjacent." --idempotency-key h-s1-1 --format json
gitgud hint record --mashup latest-finished --problem D --phase upsolve --level 2 --type counterexample --text "Fails on n=3, a=[2,2,1]." --format json
gitgud hint list --format json
gitgud hint evaluate h_1234567890ab --helpful --format json
gitgud hint confirm-independent --session 1234567890ab --format json
```

`--problem 1817C` means the user's session on that problem when there is one. `confirm-independent` exits `2` when the target has no synced AC or has a solving-phase hint. Omit `--phase` to let gitgud infer it from the synced submissions.

## Statements & Source Code (`gitgud statement`, `gitgud code`)

```bash
gitgud statement show --format json
gitgud statement show --mashup latest-finished --problem D --format json
gitgud statement import ~/Downloads --format json
gitgud statement list --format json
# Does the browser save opened problems by itself?
gitgud receiver status --format json

gitgud code link ~/cp/1817C.cpp --format json
gitgud code snapshot --label rejected --submission-id 299001122 --format json
gitgud code show --format json
gitgud code list --format json
```

`statement import` reports `skipped` captures: older or less complete than the saved one.

`gitgud receiver` lets the userscript save every problem the user opens, without a key press. Setting it up is the user's choice, and `install` prints a secret code: suggest that they run `gitgud receiver install` in their own terminal instead of running it for them, and never ask for the code.

## Recovery Checklist When Data Is Missing

1. **Stale results / missing recent contest:** rerun with `--refresh`.
2. **Unattached mashup:** check `gitgud mashup status --refresh` or ask user for Gym ID (`gitgud mashup attach CONTEST_ID`).
3. **Missing statement (exit 3):** if `gitgud receiver status` says it works, ask the user to open the problem in the browser and read again. Otherwise run `gitgud statement import` if `--statement-inbox` is set, or ask the user to paste it (store it with `gitgud statement save --stdin`), or to press `Alt+G` on the problem page if they use the userscript and then run `gitgud statement save --clipboard`.
4. **Missing code (exit 3):** ask which file holds the solution (`gitgud code link FILE`); if `current.may_belong_to_another_problem` is true, read `snapshots` instead of `current`.
5. **Exit 4 (API/network/auth):** report the exact error and offer to continue on cached data (`--offline`).
