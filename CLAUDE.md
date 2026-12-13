# gitgud — notes for agents

CLI training buddy for Codeforces: keeps one **active problem** (unsolved, matching the user's
filters) until it's Accepted, logs practice sessions, can bias picks toward weak topics
(`--smart`) and rebuilds virtual contests into a score + estimated performance.
User docs: README.md. Only dependency: `requests`.

## Run / test
- Run: `python3 gitgud.py [COMMAND] --handle H [options]` (commands in `COMMANDS`: next (default),
  done, give-up, skip, log, show, stats, solved, topics, vc; the command must come first). Defaults come
  from `~/.config/gitgud/config` (options written as on the command line; CLI options override them).
  Only `next` ever picks a problem; every other command records or reports.
- Tests: `python3 -m unittest` — mocked API, temp caches, no network. Keep it that way.
- Don't touch the user's real caches in `~/.cache/gitgud/` while experimenting; tests patch
  the cache paths, and so should any manual experiment.
- Codeforces API: max ~1 request / 2 s (`API_REQUEST_INTERVAL_SECONDS`), public, no key.

## Layout
```
gitgud.py            CLI + orchestration: API calls (get_json), catalog cache, incremental
                     submission sync, candidate filtering, division parsing, problem identity,
                     picking, `solved` output. run() is the single flow every command goes through.
gitgud_training.py   Tracker: the stored submission log, practice sessions (active problem
                     lifecycle, `done` reports, closing messages), `stats`, --smart topic
                     profile + weighted choice, save_json (atomic writes), shared helpers (attempt_summary, attempt_loss,
                     labels). --smart tuning constants are at the top of the file.
gitgud_virtual.py    Virtual contest reports: score reconstruction (CF / ICPC), scoring
                     validation, Elo expected-rank inversion for performance, report printing.
test_gitgud.py       CLI-level behaviour (picking, filters, identity, config, caches).
test_training.py     Tracker sessions, --smart profile, virtual reports.
```
Dependency direction: gitgud.py -> gitgud_training.py <- gitgud_virtual.py. The API function is
passed into gitgud_virtual (not imported) so tests can mock it.

## Data (JSON caches in ~/.cache/gitgud/)
- `catalog_cache.json`: problemset + contest list, refreshed every 24 h; a failed refresh
  falls back to the stale copy.
- `solved_cache.json`: per handle (lowercased): `last_checked` (newest submission time seen,
  drives incremental sync), `active` (current problem + `picked_at`, `session_id`),
  `suggestions` (recent picks), `training` = Tracker data: `submissions` (by id, trimmed fields),
  `sessions` (optional `spent_seconds` = user-reported working time and `felt` = easy/ok/hard,
  both from `gitgud done` / `gitgud give-up TIME` / `gitgud log`),
  `virtual_reports`, `baseline`.
- `contest_analysis/`: standings / rating changes of finished contests (immutable, cached forever).
- Schema changes: old fields are dropped in `load_user` (`OBSOLETE_*_FIELDS`); add to those
  lists instead of breaking existing caches. Always write through `save_json` (atomic).

## Invariants (decided behaviour — tests guard most of them)
- **No spoilers by default**: rating, solve count and tags appear only with `--show-details` /
  `--show-topics` (or `gitgud topics`, which exists to show them). New output must respect these flags.
- **Problem identity**: Div.1/Div.2 copies of a shared task are the same problem
  (`problem_identity`: same title, same start time, round names equal apart from the division
  label). Use `tracker.identify` / `identify(p)` for every "is this the same problem" check,
  never raw `contestId:index`.
- Divisions: combined rounds (Div.1+2, Global, Hello/Good Bye, think-cell, unlabeled
  "Codeforces Round") count as both 1 and 2; Educational counts as 2.
- Sessions: status is one of active / solved / given_up / replaced (= `skip`) / already_solved /
  logged (= `gitgud log PROBLEM`: solved outside gitgud; started_at/ended_at = first submission /
  first AC, no `elapsed_seconds`, `spent_seconds` uncapped; counts as a solve in --smart but not in
  `stats` totals or `gitgud done`; refused for gitgud-solved or contest/virtual-attempted problems).
  Solves are detected from synced submissions (first solo AC), never assumed: `gitgud done` refuses
  while there is no AC. A run that closes the active problem says so (`closing_message`). Two times, never mixed:
  "time open" = suggestion to first AC **including breaks** (say so wherever it is shown;
  don't call it "wall clock"), and `spent_seconds` = the user's own estimate via `gitgud done TIME`
  (applies to the latest solved or given-up session, at most its time open). Reported time and
  `felt` are the difficulty signals and feed --smart as slowness / FELT_LOSS (unreported solves
  count as the band average, so not reporting is neutral); the tool
  doesn't try to detect breaks itself (pause/resume was tried and dropped: forgetting to resume
  made solves look too fast). Never invent or produce negative solve times; team submissions
  never count as personal solves.
- Performance estimates are shown only when trustworthy (solo, standard CF/ICPC scoring
  validated against official results, >= 20 rated opponents, finished, nothing pending).
  Otherwise say "unavailable" and why. Prior exposure to a problem is always flagged.
- Upsolves never turn a contest/virtual failure into a success.
- Progress messages go to stderr (`progress()`), results to stdout; API errors exit with a
  readable message, not a traceback.

## Keep it maintainable (standing request from the user)
The user wants this codebase easy for the next agent to navigate. With every change:
- Every module starts with a docstring saying what it is for; non-obvious functions get one
  explaining *why*, not just what (see `problem_identity`, `estimate_performance`).
- Keep the layering above: API/caching/CLI in gitgud.py, tracking/smart logic in
  gitgud_training.py, contest maths in gitgud_virtual.py. Don't duplicate helpers — reuse
  `attempt_summary`, `identify`, `save_json`, `duration_label`, etc.
- Name constants instead of burying magic numbers. The --smart tuning knobs (losses, recency
  half-life, rating band width, re-suggestion cooldown, boost) live at the top of
  gitgud_training.py, each with a comment saying what it does; change behaviour there.
- Update this file and README.md in the same change that makes them stale.
- Add a test for every behaviour change or bug fix; tests must stay offline.

## Adding an option or command
1. An option the config file may hold goes in `add_common_options` (every command accepts it);
   one that only makes sense for one command goes in `command_parser` under that command.
   A new command is an entry in `COMMANDS` plus its arguments in `command_parser`.
2. Validate it in `parse_args` (see the existing `ap.error` checks). A removed flag goes in
   `RENAMED_FLAGS` so old habits get a pointer to the replacement.
3. Handle it in `run()`; put the logic in the module it belongs to, not inline in `run()`.
4. Document it in README.md (command / option tables) and add a test in test_gitgud.py.
