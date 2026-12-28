# gitgud CLI Reference for Agents

`gitgud <command> --help` has every flag. The handle comes from the user's config. Exit codes and streams: SKILL.md, section 1.

## `gitgud digest`: read the training data

Read-only: it never picks a problem or closes a session. Add `--no-coaching` for a first look without earlier reviews, `--refresh` to sync first, `--include-statement` and `--include-code` where the reasoning matters.

```bash
gitgud digest --days 30 --format json
gitgud digest --current --include-statement --include-code --format json
gitgud digest --mashup latest-finished --refresh --format json
gitgud digest --mashup upsolving --problem D --format json
gitgud digest --session 1234567890ab --format json
gitgud digest --problem 1817C --format json
gitgud digest --vc 1975 --format json
gitgud digest --live latest --refresh --format json
```

`--mashup` takes `latest` (or `latest-generated`: the newest one, maybe not started), `latest-started`, `latest-finished`, `upsolving` (the newest finished one with open letters or later work), a local ID (or its first 6 characters or more) or `gym:CONTEST_ID`.

### Fields worth knowing

- `freshness`: `submissions_last_checked` is the last sync, `newest_submission_at` the user's last submission. In `unavailable`, `mashup_sync:ID` or `contest_sync:ID` means that saved results are shown, and `contest_report:ID` that there are later notes or a later participation than what is shown: refresh or tell the user, and don't review the older one as the latest.
- `mashups.pointers`: the IDs of the latest generated, started and finished mashups.
- `contest_timeline`, by `elapsed_seconds`: the user's notes (`text`, `confidence`, `correct`, `number`), submissions and recorded hints. `upsolve_timeline`, by `since_end_seconds`: the same after the end, up to the first AC of each problem left unsolved.
- `problems[].status` and `attempts` are about the contest itself; `problems[].upsolve` is the later work (`null` without any).
- `notes` of a virtual or live contest are gitgud's own remarks, not the user's.
- `correct`: the user's own judgment of an idea, not a verdict. `null` means that they haven't graded it.
- `note_timing.source`: `official`, or `local` when no participation is synced. `unassigned_notes` fit no known participation: don't merge them into this one.
- `prior_exposure`: problems seen before. `null` is unknown, not "none".
- `contest_calibration` and `practice.confidence_calibration`: ideas by confidence. Read `ungraded` first, since failed ideas are the easiest to leave out; fewer than 20 `graded` says little yet.
- `smart_topics` is `null` without `--show-topics`, and `coaching` with `--no-coaching`: left out, not empty.
- `objective.progress.is_due`: `true`, `false`, or `null` when part of the practice log is gone.
- `recurring_patterns`: [coaching.md](coaching.md), section 3.

## `gitgud coach`: coaching memory

```bash
gitgud coach --format json
gitgud coach history --mashup a1b2c3d4e5f60708 --format json
gitgud coach history --theme greedy --days 60 --format json
gitgud coach objectives --due --format json
gitgud coach objectives --all --format json
gitgud coach objective sessions obj_1234567890ab --format json
gitgud coach patterns --format json
gitgud coach show rev_1234567890ab --format json
```

Save with `--json-stdin`. A review:

```bash
gitgud coach review add --json-stdin --format json <<'EOF'
{
  "scope": {"kind": "mashup", "mashup_id": "0f1e2d3c4b5a6978", "label": "trio 3/3"},
  "summary": "Tested both B/C conjectures on small cases before coding; no rejections.",
  "refs": [{"kind": "mashup", "id": "0f1e2d3c4b5a6978", "label": "trio 3/3"}],
  "facts": [{"text": "Brute force noted before the first submission on B and on C (2 of 2 opportunities).", "evidence": "timeline"}],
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
  "recommendations": ["Keep the 5-minute brute force before unproved greedies."],
  "source": {"agent": "claude", "model": "opus"},
  "idempotency_key": "review-mashup-0f1e2d3c-v1"
}
EOF
```

- `scope.kind`: `mashup`, `vc`, `live`, `session`, `problem`, `period` or `general`. `kind` of an interpretation: `strength`, `weakness`, `pattern` or `hypothesis`.
- Only to say what this event means for an earlier interpretation: `hypothesis` (its ID: the review's and its position), `supporting_refs`, `contradicting_refs` or `inconclusive_refs`, and `status` (`open`, `refuted`, `outdated`).
- `"revises": "rev_..."` at the top level corrects a whole earlier review of the same evidence.

An objective, from the proposal to its evaluation:

```bash
gitgud coach objective add --json-stdin --format json <<'EOF'
{
  "title": "Verify greedy conjectures on small n before coding",
  "intervention": "Before implementing a greedy in B/C, test n<=5 against brute force or write a 2-line exchange proof.",
  "success_criteria": "Zero WAs caused by false greedy assumptions across the next 3 mashups.",
  "horizon": {"kind": "mashups", "target_count": 3},
  "idempotency_key": "obj-greedy-verify-2026-12"
}
EOF

# only after the user explicitly agreed
gitgud coach objective update obj_1234567890ab --status active --agree --reason "User agreed" --format json

gitgud coach objective evaluate obj_1234567890ab --json-stdin --format json <<'EOF'
{
  "verdict": "improving",
  "summary": "Zero greedy WAs in 3 mashups; brute force caught one bad claim on B.",
  "facts": ["0 greedy WAs across 3 mashups"],
  "mashup_refs": ["a1b2c3d4e5f60708"],
  "new_status": "completed",
  "conclusion": "Habit internalized; retire objective.",
  "idempotency_key": "eval-obj-123-m3"
}
EOF
```

`horizon.kind` is `mashups` or `sessions` (with `target_count`) or `days` (with `target_days`).

## `gitgud hint`: help given

How to choose the level, type and phase: [hints-and-debugging.md](hints-and-debugging.md).

```bash
gitgud hint record --mashup latest-finished --problem D --phase upsolve --level 2 --type counterexample --text "Fails on n=3, a=[2,2,1]." --idempotency-key h-D-1 --format json
gitgud hint list --format json
gitgud hint evaluate h_1234567890ab --helpful --format json
gitgud hint confirm-independent --session 1234567890ab --format json
```

Without a target, it is the active problem. `--problem 1817C` means the user's session on it, if there is one.

## `gitgud vc`, `gitgud live`, `gitgud mashup`: the user's notes on contests

They are the user's own words: suggest these commands, don't write notes for them. All work offline. `gitgud live` takes the same ones.

```bash
gitgud vc start 1975
gitgud vc note B "exchange argument works" 80
gitgud vc notes
gitgud vc finish
# while upsolving, even days later: name the contest; another start would count as playing it again
gitgud vc note 1975 E "it was parity" 70
# which ideas were correct, by the numbers of `gitgud vc notes 1975`
gitgud vc grade 1975 3+ 4-
# in a mashup, without start or finish
gitgud mashup note B "trying greedy" 60
gitgud mashup grade 2+ 5-
```

Only run `grade` with the grades the user told you, and `gitgud vc move 1975 1984` (or `gitgud vc move 1975 live`), which corrects a wrong contest, only once they confirm it.

## `gitgud statement`, `gitgud code`: statements and solution files

```bash
gitgud statement show --mashup latest-finished --problem D --format json
gitgud statement save --stdin --problem 1817C --format json
gitgud statement save --clipboard --format json
gitgud statement import ~/Downloads --format json
gitgud code link ~/cp/1817C.cpp --format json
gitgud code snapshot --label rejected --submission-id 299001122 --format json
gitgud code show --format json
```

## When something is missing

- **A recent contest or solve:** `--refresh`.
- **A mashup that isn't attached:** `gitgud mashup status --refresh`, or ask for its Gym ID (`gitgud mashup attach CONTEST_ID`).
- **A statement:** run `gitgud receiver status`. If it works, statements save themselves: ask the user to open the problem (or the contest's page with all of them) in the browser, and read again. Otherwise try `gitgud statement import` if they have an inbox configured, or ask them to paste it or to press `Alt+G` on the page if they use the userscript. Run `gitgud statement save --clipboard` only once they say that they copied it: it saves whatever is there.
- **The receiver isn't set up:** that is the user's choice. `gitgud receiver install` prints a secret code, so suggest that they run it in their own terminal, and never ask for the code.
- **Code:** ask which file has the solution (`gitgud code link FILE`). If `current.may_belong_to_another_problem` is true, read `snapshots` instead.
- **Exit `4`:** report the exact error and offer to go on with saved data (`--offline`).
