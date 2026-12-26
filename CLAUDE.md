# gitgud — notes for agents

CLI training buddy for Codeforces: keeps one **active problem** (unsolved, matching the user's
filters) until it's Accepted, logs practice sessions, can bias picks toward weak topics
(`--smart`), keeps opt-in practice notes with postmortems (`--notes`, `gitgud note` / `notes`)
and rebuilds virtual contests into a score + estimated performance. `gitgud mashup` separately
builds blind practice contests for the native Codeforces Gym editor.
User docs: README.md. Only dependency: `requests`.

## Run / test
- Run: `python3 gitgud.py [COMMAND] --handle H [options]` (commands in `COMMANDS`: next (default),
  start, done, give-up, skip, log, note, show, stats, solved, topics, vc, mashup, notes, config).
  The command must come first. Defaults come
  from `~/.config/gitgud/config` (options written as on the command line; CLI options override them).
  `[name]` lines start profiles: their options are appended after the top part only with
  `--profile name` (from the CLI, else from the top part; `read_config` / `config_args`).
  Only `next` ever picks a problem and only `start PROBLEM` sets one the user chose
  (`PICKING_COMMANDS`). Offline commands (`OFFLINE_COMMANDS`) never contact Codeforces.
  `note` and `notes` read the caches as the last run saved them. `config` opens the file in
  an editor or prints it (`--show`) or its path (`--path`). It bypasses config parsing and
  handle validation so it works for initial setup and repairs.
- Tests: `python3 -m unittest` — mocked API, temp caches, no network. Keep it that way.
- Don't touch the user's real caches in `~/.cache/gitgud/` or notes in `~/.local/share/gitgud/`
  while experimenting; tests patch those paths (`USER_CACHE`, `CATALOG_CACHE`, `CONFIG_FILE`,
  `NOTES_FILE`), and so should any manual experiment. Prompts call `input()` at call time, so
  tests patch `builtins.input` and `gitgud_notes.interactive`.
- Codeforces API: max ~1 request / 2 s (`API_REQUEST_INTERVAL_SECONDS`). Public catalog, user history
  and regular contest standings are anonymous. Only mashup discovery and native results use
  `private_api`. Never log signed URLs or read real keys in tests.

## Layout
```
gitgud.py            CLI + orchestration: API calls (get_json), catalog cache, incremental
                     submission sync, candidate filtering, division parsing, problem identity,
                     picking, the problem block and `solved` documents, show_report (picks the
                     report format). run() is the single flow every command goes through
                     (`config`, `note` and `notes` leave it early in run_offline, before any sync).
gitgud_training.py   Tracker: the stored submission log, practice sessions (active problem
                     lifecycle, `done` reports, closing messages, session_submissions), `stats` and
                     `topics` documents, --smart topic
                     profile + weighted choice, save_json (atomic writes), shared helpers (attempt_summary, attempt_loss,
                     labels, problem_url). --smart tuning constants are at the top of the file.
gitgud_notes.py      Practice notes: Notebook (notes per session, reminder, storing postmortem
                     answers), the postmortem / note prompts, the `notes` report (document, CSV)
                     with calibration and timing statistics. Its defaults are at the top of the file.
gitgud_virtual.py    Virtual contest reports: score reconstruction (CF / ICPC), scoring
                     validation, Elo expected-rank inversion for performance, report documents.
gitgud_mashup.py     Mashup defaults, selection and exposure, wire format, history, native ID mapping,
                     status line and `list` table.
gitgud_mashup_report.py   Signed native results, upsolves, report documents, public AC links and opt-in
                     historical comparison (time since the previous AC).
gitgud_render.py     Documents (heading / para / fields / items / table with styled, linked spans)
                     rendered as Markdown or as aligned, width-aware, sparingly colored terminal text.
userscripts/gitgud-mashup.user.js   Tampermonkey companion for the native new mashup editor.
test_mashup.py       End-to-end CLI tests with temporary files and mocked public/private APIs.
userscripts/test-mashup.cjs   Optional offline Chrome fixture tests (see README).
test_gitgud.py       CLI-level behaviour (picking, filters, identity, config, caches, notes commands).
test_training.py     Tracker sessions, --smart profile, virtual reports.
test_notes.py        Notes, postmortems and the notes report, on sessions played through Tracker.
test_render.py       The renderer: wrapping, alignment, colors, Markdown, when to wrap and color.
```
Dependency direction: gitgud.py -> gitgud_notes.py -> gitgud_training.py <- gitgud_virtual.py; every
module that builds output imports gitgud_render.py, which imports nothing of gitgud. The API function is
passed into gitgud_virtual (not imported) so tests can mock it.

## Data (JSON caches in ~/.cache/gitgud/)
- `catalog_cache.json`: problemset + contest list, refreshed every 24 h; a failed refresh
  falls back to the stale copy.
- `solved_cache.json`: per handle (lowercased): `last_checked` (newest submission time seen,
  drives incremental sync), `active` (current problem + `picked_at`, `session_id`),
  `suggestions` (recent picks), `submission_format` (see `SUBMISSION_FORMAT`: raise it when
  `Tracker.observe` stores a new field, and the next sync reads the full history once),
  `training` = Tracker data: `submissions` (by id, trimmed fields),
  `sessions` (optional `profile` = the config profile that picked it, also on `active` and
  `suggestions`; optional `chosen: true` = set with `gitgud start`, also on `active`; optional `spent_seconds` = user-reported working time and `felt` = easy/ok/hard,
  both from `gitgud done` / `gitgud give-up TIME` / `gitgud log`),
  `virtual_reports`, `baseline`.
- `contest_analysis/`: standings / rating changes of finished contests (immutable, cached forever).
- Schema changes: old fields are dropped in `load_user` (`OBSOLETE_*_FIELDS`); add to those
  lists instead of breaking existing caches. Always write through `save_json` (atomic).
- `~/.local/share/gitgud/notes.json` (`NOTES_FILE`, `$XDG_DATA_HOME`) is **not a cache**: it holds
  the user's own words. Per handle: `sessions` = {session id: entry}; an entry has a copy of the
  problem + `started_at` + optional `profile` (readable even if the caches are deleted), `notes` (text, confidence or
  null, `at`, `elapsed_seconds` since the suggestion, `correct` true / false / null = ungraded) and
  postmortem answers (`core_note` = 1-based note number, `lesson` after a solve, `blocker` after a
  give-up). `load_store` raises on an unreadable file instead of starting over; keep it that way.
- `mashups.json` next to `NOTES_FILE` is also durable. A record holds a minimal v1 manifest,
  original problems, parameters, handles, native contest ID and saved reports per handle. A
  report keeps the contest result plus `later_submissions` (native submissions after the end, any
  mode; missing in older reports). Mashup notes in `notes.json` use a separate `mashups` map
  keyed by local ID (`at`, `letter`, `text`, `confidence`, the last missing in older notes). Their
  clock comes from native results, never the generation time.

## Invariants (decided behaviour — tests guard most of them)
- **No spoilers by default**: rating, solve count and tags appear only with `--show-details` /
  `--show-topics` (or `gitgud topics`, which exists to show them). New output must respect these flags.
  The comparison in a finished `mashup report` shows how many people solved each problem, but only for
  problems solved in the contest or upsolved; `--show-details` shows the others (`hidden` in `benchmark`).
- **Problem identity**: copies of a shared task in parallel contests (Div.1/Div.2, or an official
  round and its mirror) are the same problem (`problem_identity`: same title, same start time,
  whatever the contest names). Only contests that `index_contests` marks `parallel` can have copies:
  a contest that ran alone may give several subproblems the same title. The real catalog lists a
  shared task once, nearly always under Div. 1. Use `tracker.identify` / `identify(p)` for every
  "is this the same problem" check, never raw `contestId:index`.
- Prefer touched contests unless `--no-preserve-unseen`. Every automatic pick excludes reserved
  mashup problems. Mashup generation also excludes all attempts and recorded exposure for
  every participant, and there a task is one thing whatever its division or version (`task_keys`:
  F1/F2, or the same title with "(Easy Version)"): it enters the draw once, never appears twice, and
  one seen or reserved version rules out the others. Individual picks may offer F2 after F1. A round
  known to any participant comes before a fresh one, then unused sources, then the best known round.
  Preserve slot order. Keep browser and Python manifest checks in sync.
- Mashups never close individual sessions. The public cache retains raw submissions. After sync
  `apply_history` builds `tracker.submissions` in original problem coordinates, merging private
  submissions by ID. Native attempts feed --smart, never the public VC performance estimator.
  A mashup report is `finished` when its time is over or, earlier, when every problem is solved with
  nothing pending (`analyze`); use that flag, not the clock, to unlock final-only features.
  Only `mashup report` reads original standings and rating changes for mashups, once the result is final
  and unless `--no-benchmark` (`--offline`: only saved rounds; an explicit `--benchmark` insists). It compares
  times only as time since the solver's own previous AC (`since_previous_ac`, same rule for the user and
  the entrants), never as accumulated contest time. A tie is not "Faster", so the bar puts it in `█`.
  Speed among solvers is never shown alone: the share of everyone (non-solvers count as behind), the bar and the solve count go with it. The
  bar keeps those who never submitted apart, since they can inflate that share. If nobody in
  the target range entered officially, `reachable_interval` moves down and the report says so (`*`).
- `mashup report` stays short: no explanations beyond the benchmark's legend (they live in README.md),
  empty sections are left out, and secondary benchmark numbers need `--show-details`. The
  comparison follows the result and then the timeline is the last section. A new option that changes
  the report also goes in `mashup.report_help`, the short `mashup report --help`.
- Upsolves (`upsolves()`): after the participation ends, on a letter it left unsolved, in the Gym
  or on the original (either division). They never change the saved result, score or contest
  timeline; they count in `solved` and resubmission; `apply_history` gives them a practice author
  so contest groups and `mashup_attempts` ignore them, and a logged solve of a problem attempted in
  a mashup participation stays hidden (`practice_sessions`). A final report makes no request
  unless `--refresh`, except for original rounds not saved yet; a run that does fetch also syncs public history while a letter is open.
- Output is built as gitgud_render documents, not printed line by line. Reports
  (`REPORT_COMMANDS` + `mashup report`, through `show_report`) print the terminal layout when
  stdout is a terminal, Markdown otherwise (`--format` overrides); other output (the problem
  block, `mashup list`) is always the terminal layout. Builders take `terminal` only to shorten
  headers or leave out links: the terminal shows no URLs (except the problem link) and no Markdown
  syntax. Colors only on a terminal without NO_COLOR; bars use
  `render.bar_style(args.bar_color)`; piped text wraps only to an explicit COLUMNS.
- No solution submission, login, sharing or automatic creation from the browser script. Its only
  save click needs a trusted confirmation after verifying the native draft. On the contest just
  created (`openStart`) it also clicks "Disable manager mode" once and opens
  `/gymRegistration/ID/virtual/true`; it never registers or picks the start. That trip is bounded
  (`START_VISITS`, `START_AGE`), falls back to the covered Gym page, and is forgotten on arrival so
  the running contest is never redirected. Test with fixtures
  and distinguish a local check from a test on an authenticated Codeforces account.
- Divisions: `--divs` takes 1-4, educational, combined; each contest has one category
  (`round_categories`): Educational -> educational, open to both 1 and 2 (Div.1+2, Global,
  Hello/Good Bye, think-cell, unlabeled "Codeforces Round") -> combined, else its division(s).
  So `--divs 1` is plain Div. 1 only. `contest_divisions` (raw labels) is still the building block.
- One active problem per handle, whatever the profile; `next` flags an active problem outside
  the current filters instead of replacing it (not one the user chose), and `start` refuses
  while one is active (the user gives it up / skips it first).
- `gitgud start PROBLEM` (`start_chosen`): the chosen problem becomes active exactly like a
  picked one (session, notes, `done`, postmortem; clock starts at `start`), any filters; the session
  gets `chosen: true`; it is not added to `suggestions`. Refused for solved problems and for
  contest/virtual-attempted ones (like `log`).
- Wrap-up: when the `next` / `start` run is the one that closes a solved active problem and
  stdin/stdout are terminals (`notes.interactive()`), it saves the cache, runs the postmortem
  (only with --notes), then `next` asks "Pick a new problem?" (Enter = yes) before picking. If an
  earlier run (e.g. `done`) closed it, `next` just picks. Not a terminal: nothing is asked and
  `next` picks as before. Time / feel are reported only with `gitgud done TIME FEEL`.
- Sessions: status is one of active / solved / given_up / replaced (= `skip`) / already_solved /
  logged (= `gitgud log PROBLEM`: solved outside gitgud; started_at/ended_at = first submission /
  first AC, no `elapsed_seconds`, `spent_seconds` uncapped; counts as a solve in --smart but not in
  `stats` totals or `gitgud done`; refused for gitgud-solved or contest/virtual-attempted problems).
  Solves are detected from synced submissions (first solo AC), never assumed. `gitgud done` reports on
  the latest solved or given-up session, even when a new problem is active (outside a terminal, plain `gitgud`
  picks one in the run that notices an AC), until the user submits to the active problem: from then on `done` means
  that one and refuses while it has no AC. A run that closes the active problem says so (`closing_message`). Two times, never mixed:
  "time open" = suggestion to first AC **including breaks** (say so wherever it is shown;
  don't call it "wall clock"), and `spent_seconds` = the user's own estimate via `gitgud done TIME`
  (applies to the latest solved or given-up session, at most its time open). Reported time and
  `felt` are the difficulty signals and feed --smart as slowness / FELT_LOSS (unreported solves
  count as the average at similar ratings, so not reporting is neutral); the tool
  doesn't try to detect breaks itself (pause/resume was tried and dropped: forgetting to resume
  made solves look too fast). Never invent or produce negative solve times; team submissions
  never count as personal solves.
- A skip is not a give-up: it is outside the completion rate, and --smart ignores it unless there was a
  wrong submission. --smart compares each attempt with the *other* attempts at similar ratings
  (`RatingAverage`), never with a hard rating band, where a lone failure would cancel itself out.
- Scoring rules measured on official standings (`gitgud_virtual.py`): failures on test 1 are free; CF
  points in a 2h15m round decay as in a 2h one (`SCORE_DECAY_STEP`); a rejection costs 10 minutes in
  Educational / Div. 3 / Div. 4 rounds and 20 in ICPC mirrors (whichever the results confirm).
- Performance estimates are shown only when trustworthy (solo, standard CF/ICPC scoring
  validated against official results, >= 20 rated opponents, finished, nothing pending).
  Otherwise say "unavailable" and why. Prior exposure to a problem is always flagged.
- Upsolves never turn a contest/virtual failure into a success.
- **Practice notes are opt-in**: without `--notes`, no notes question is asked and nothing
  notes-related is printed (`note` / `notes` work either way; the wrap-up's
  "Pick a new problem?" question is not a notes question). Note times are always automatic; never ask the user for a time.
  The postmortem (after `done` / `give-up`, on the session `done` reports on) runs only when stdin and
  stdout are terminals, after the cache is saved; Enter skips a question and keeps an earlier
  answer, `-` clears one. The report counts whole minutes since the suggestion (breaks included) and
  every interval is a difference of minute marks, so it agrees with the timeline; never negative (a
  core idea written after the first submission is reported as such). Timing statistics only use
  solves whose time open is within `--max-break` of the reported time; breaks are never guessed or
  spread over the timeline, and every attempt stays in the detailed list. Notes don't feed --smart.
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
  half-life, similar rating range, re-suggestion cooldown, boost) live at the top of
  gitgud_training.py, each with a comment saying what it does; change behaviour there. The notes
  defaults (reminder minutes, max break, confidence buckets) live at the top of gitgud_notes.py.
- Update this file and README.md in the same change that makes them stale.
- Add a test for every behaviour change or bug fix; tests must stay offline.

## Adding an option or command
1. An option the config file may hold goes in `add_common_options` (every command except `config` accepts it);
   one that only makes sense for one command goes in `command_parser` under that command.
   A new command is an entry in `COMMANDS` plus its arguments in `command_parser`.
2. Validate it in `parse_args` (see the existing `ap.error` checks). A removed flag goes in
   `RENAMED_FLAGS` so old habits get a pointer to the replacement.
3. Handle it in `run()`; put the logic in the module it belongs to, not inline in `run()`.
4. Document it in README.md (command / option tables) and add a test in test_gitgud.py.
