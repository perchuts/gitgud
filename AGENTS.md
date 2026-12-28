# gitgud — notes for agents

CLI training buddy for Codeforces: keeps one **active problem** (unsolved, matching the user's
filters) until it's Accepted, logs practice sessions, can bias picks toward weak topics
(`--smart`), keeps opt-in practice notes with postmortems (`--notes`, `gitgud note` / `notes`)
and reports virtual (`gitgud vc`) and live (`gitgud live`) contests with a score + estimated performance, next to the notes taken
while they ran (`gitgud vc start` / `note` / `finish`) and what was upsolved later. `gitgud mashup` separately
builds blind practice contests for the native Codeforces Gym editor.
User docs: README.md. Only dependency: `requests` (the optional `gitgud_mcp.py` also needs `requirements-mcp.txt`).

## Run / test
- Run: `python3 gitgud.py [COMMAND] --handle H [options]` (commands in `COMMANDS`: next (default),
  start, done, give-up, skip, log, note, show, stats, solved, topics, vc, live, mashup, notes, digest,
  coach, hint, statement, code, skill, receiver, config).
  The command must come first. Defaults come
  from `~/.config/gitgud/config` (options written as on the command line; CLI options override them).
  `[name]` lines start profiles: their options are appended after the top part only with
  `--profile name` (from the CLI, else from the top part; `read_config` / `config_args`).
  Only `next` ever picks a problem and only `start PROBLEM` sets one the user chose
  (`PICKING_COMMANDS`). Offline commands (`OFFLINE_COMMANDS`) never contact Codeforces by default
  (`digest --refresh` performs an explicit read-only sync without closing sessions or picking). Neither do the actions of
  `vc` / `live` on notes (`CONTEST_ACTIONS`), which leave `run` before anything is loaded: during a contest they must be quick.
  `config`, `skill` and `receiver` bypass config parsing and handle validation so they work before any handle
  is set. Exit codes for typed `GitgudError` failures: `1` general/corrupt store, `2` validation /
  agreement-gate / skill conflict, `3` target or local data unavailable, `4` Codeforces API/auth.
- Tests: `python3 -m unittest` — mocked API, temp caches, no network. Keep it that way. The stdio tests of `test_mcp.py` are
  skipped without the MCP SDK: also run `.venv/bin/python -m unittest test_mcp` (`requirements-mcp.txt`) when you change it.
  Tests that talk to a process need a deadline for the whole exchange, not just for its end (`McpCase.raw`).
- Don't touch the user's real caches in `~/.cache/gitgud/` or notes in `~/.local/share/gitgud/`
  while experimenting; tests patch those paths (`USER_CACHE`, `CATALOG_CACHE`, `CONFIG_FILE`,
  `NOTES_FILE`), and so should any manual experiment. Prompts call `input()` at call time, so
  tests patch `builtins.input` and `gitgud_notes.interactive`.
- Codeforces API: max ~1 request / 2 s (`API_REQUEST_INTERVAL_SECONDS`). Public catalog, user history
  and regular contest standings are anonymous. Only mashup discovery and native results use
  `private_api`. Never log signed URLs or read real keys in tests.

## Layout
```
gitgud.py            run(), the single flow of the commands that sync (next, start, done, give-up, skip, log, show, stats, solved,
                     topics, vc, live): picking, wrap-up, postmortem; and the notes commands.
gitgud_core.py       What every command stands on: paths, caches, API calls (get_json), catalog, problem identity, sync_tracker.
gitgud_cli.py        Commands, options, the config file. parse_args().
gitgud_agent_cli.py  The commands AI agents use: digest, coach, hint, statement, code, skill, receiver.
gitgud_mashup_cli.py `gitgud mashup`: what each action does.
gitgud_training.py   Tracker: the stored submission log, practice sessions (active problem
                     lifecycle, `done` reports, closing messages, session_submissions), `stats` and
                     `topics` documents, --smart topic
                     profile + weighted choice, save_json (atomic writes), shared helpers (attempt_summary, attempt_loss,
                     labels, problem_url). --smart tuning constants are at the top of the file.
gitgud_notes.py      Practice notes: Notebook (notes per session, reminder, storing postmortem
                     answers), the postmortem / note prompts, storing the grades of contest and mashup ideas
                     (`record_grades`), the `notes` report (document, CSV) with calibration and timing
                     statistics. Its defaults are at the top of the file.
gitgud_contest_notes.py   Notes on virtual contests and live rounds: contexts (start / note / grade / finish / move), which
                     participation each note belongs to, the timeline and the upsolves that the reports and the digest show
                     (`evidence`), and the ideas for the calibration (`rated_notes`, mashups too). The two limits are at the top.
gitgud_virtual.py    Contest reports, virtual and live: score reconstruction (CF / ICPC), official results, scoring
                     validation, Elo expected-rank inversion for performance, report documents.
gitgud_mashup.py     Mashup defaults, selection and exposure, wire format, history, native ID mapping,
                     status line and `list` table.
gitgud_mashup_report.py   Signed native results, upsolves, report documents, public AC links and opt-in
                     historical comparison (time since the previous AC).
gitgud_coach.py      Durable longitudinal coaching memory (`coaching.json`): reviews separating facts
                     from interpretations, objectives with explicit user-agreement activation gate,
                     horizon progress/due calculation, themes with their hypotheses and evidence (`Events` decides
                     which training event a reference means).
gitgud_hints.py      Durable assistance tracking (`hints.json`): levels 1-5, categories, phases
                     (solving/upsolve/post_solve), 4-state assistance stats (unknown,
                     no_recorded_assistance, independent, assisted), optional independent confirmation.
gitgud_artifacts.py  Cached statement management (`statements/`, blind mashup isolation, inbox ingest)
                     and durable source-code links + content-addressed SHA-256 snapshots (`code.json`,
                     `code_snapshots/`) with honest provenance and shared-file (`sol.cpp`) reuse warnings.
gitgud_digest.py     Pure-Python structured context builder (`gitgud digest`, schema_version 1) shared
                     by JSON and Markdown/terminal output, strict spoiler filtering, explicit freshness
                     and 4-state mashup selectors.
gitgud_receiver.py   `gitgud receiver`: receives statements from the userscript on 127.0.0.1. systemd starts it for each
                     connection (nothing keeps running); also installs, checks and removes that service.
gitgud_mcp.py        Optional stdio MCP server, run by itself (`gitgud_mcp.py [--diagnostics | --info]`), not a gitgud command. Runs
                     the CLI for each call: refresh, digest (every scope), coaching summary / history / review add, hint record,
                     objective propose / evaluate; probes with --diagnostics.
gitgud_skill.py      Idempotent symlink-first (with copy fallback + drift hash) installer for the
                     canonical Agent Skill in `skills/gitgud/`.
gitgud_render.py     Documents (heading / para / fields / items / table / verbatim code, with styled, linked spans)
                     rendered as Markdown or as aligned, width-aware, sparingly colored terminal text.
skills/gitgud/       Canonical portable Agent Skill (`SKILL.md` + `references/*.md`) for external AI agents.
userscripts/gitgud-mashup.user.js      Tampermonkey companion for the native new mashup editor.
userscripts/gitgud-statement.user.js   Tampermonkey companion for local problem statement capture. Once connected, sends the
                                       statements of each opened page to `gitgud receiver`; Alt+G copies,
                                       Alt+Shift+G downloads. Only ever shows a short message, after a key or a problem.
userscripts/test-mashup.cjs            Optional offline Chrome fixture tests (see README).
userscripts/test-statement.cjs         Offline Node tests of the statement extractor, its keys and what it sends.
test_mashup.py       End-to-end CLI tests with temporary files and mocked public/private APIs.
test_gitgud.py       CLI-level behaviour (picking, filters, identity, config, caches, notes commands).
test_training.py     Tracker sessions, --smart profile, virtual reports.
test_notes.py        Notes, postmortems and the notes report, on sessions played through Tracker.
test_contest_notes.py   Contest notes through the CLI at chosen times: writing offline, matching, upsolves, grades, reports, digest.
test_render.py       The renderer: wrapping, alignment, colors, Markdown, when to wrap and color.
test_coach.py        Coaching reviews, hypotheses and their evidence, objectives, agreement gate, due horizons, locks,
                     corruption checks.
test_hints.py        Hint tracking, 4-state assistance stats, timeline interleaving, calibration isolation.
test_artifacts.py    Statement inbox/isolation, code snapshots, honest provenance, sol.cpp reuse, security.
test_receiver.py     Statement receiver: requests, the key, a process per connection, install / uninstall in temporary folders.
test_mcp.py          The MCP tools over real CLI processes in a temporary home, and stdio connections (only with the SDK installed).
test_digest.py       Structured digest scopes, mashup pointers, spoiler filtering, read-only refresh.
test_skill.py        Skill installer, documented CLI command validation, cross-process workflows (an objective's life;
                     a later agent revising an earlier one's hypothesis).
```
Dependency direction: gitgud.py -> *_cli.py -> gitgud_core.py -> gitgud_notes.py -> gitgud_training.py <- gitgud_virtual.py, and gitgud_contest_notes.py
stands on the last three (used by gitgud.py and gitgud_digest.py); every
module that builds output imports gitgud_render.py, which imports nothing of gitgud. The API function is
passed into gitgud_virtual (not imported) so tests can mock it.

## Data (JSON caches in $XDG_CACHE_HOME/gitgud/, default ~/.cache/gitgud/)
- `catalog_cache.json`: problemset + contest list, refreshed every 24 h; a failed refresh
  falls back to the stale copy.
- `solved_cache.json`: per handle (lowercased): `created_at` (when this log began: older practice may be
  missing), `last_checked` (newest submission time seen, drives incremental sync),
  `submissions_synced_at` (when gitgud last asked Codeforces; the one to use for freshness), `active` (current problem + `picked_at`, `session_id`),
  `suggestions` (recent picks), `submission_format` (see `SUBMISSION_FORMAT`: raise it when
  `Tracker.observe` stores a new field, and the next sync reads the full history once),
  `training` = Tracker data: `submissions` (by id, trimmed fields),
  `sessions` (optional `profile` = the config profile that picked it, also on `active` and
  `suggestions`; optional `chosen: true` = set with `gitgud start`, also on `active`; optional `spent_seconds` = user-reported working time and `felt` = easy/ok/hard,
  both from `gitgud done` / `gitgud give-up TIME` / `gitgud log`),
  `virtual_reports`, `live_reports` (`mode`: a participantType; missing in older reports = virtual), `baseline`.
- `contest_analysis/`: standings / rating changes of finished contests, cached forever once `SETTLE_SECONDS` passed since
  the end (hacks, removed cheaters and rating updates still change them before).
- `statements/`: locally captured Codeforces / Gym problem statements (`cf_<cid>_<idx>.json`, `gym_<gid>_<letter>.json`, `mashup_<id>_<letter>.json`).
- `receiver.json` (next to the config file, private): port and secret key of the statement receiver. Not a cache.
- Schema changes: old fields are dropped in `load_user` (`OBSOLETE_*_FIELDS`); add to those
  lists instead of breaking existing caches. Always write through `save_json` (atomic) and
  `update_json_file` / `file_lock` for durable stores so concurrent writers never lose records.
- **Nobody's changes are undone**: `solved_cache.json` and `mashups.json` stay in memory while a run waits on
  the network or the user, so they are saved with `save_cache(cache, read)` / `History.save()`, which apply
  only this run's changes to what the file says by then (`training.merge_changes`). Never `save_json` them
  directly, and never hold a lock during a request or a question.
- `XDG_CACHE_HOME` was ignored before `OLDER_USER_CACHE`: the log in `~/.cache` is read until the
  configured folder has one, and never written.
- Durable files under `$XDG_DATA_HOME/gitgud/` (default `~/.local/share/gitgud/`) are **not caches**
  and raise on unreadable/corrupted data instead of starting over:
  - `notes.json` (`NOTES_FILE`): practice notes, postmortems, mashup notes, and `contests`: one context per `gitgud vc start` /
    `gitgud live start`, with its notes at absolute times. Older files lack `contests`. A note there or on a mashup has `correct`
    only once graded, and a context `upsolving` only if a note on a contest already played made it, not `start`.
  - `mashups.json`: mashup manifests, originals, parameters, native IDs, and saved reports.
  - `coaching.json`: versioned per-handle coaching reviews (`facts` vs `interpretations`) and
    training objectives (`proposed` -> user-agreed `active` -> closed, append-only history & evaluations).
    An interpretation may name an earlier one (`hypothesis`: `REVIEW_ID#N`), its evidence (`supporting_refs`,
    `contradicting_refs`, `inconclusive_refs`) and a `status`; older records lack these fields. IDs of
    interpretations, `revised_by` and the status `revised` are derived when reading, never stored.
  - `hints.json`: versioned per-handle assistance records (levels 1-5, categories, phases; `phase_inferred`
    when nobody stated the phase), `tracking_since`, and explicit independent confirmations.
  - `code.json` + `code_snapshots/`: solution file links and content-addressed SHA-256 snapshots.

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
  (`REPORT_COMMANDS` + `mashup report`, through `show_report`, like the notes that `mashup grade` lists) print the terminal
  layout when stdout is a terminal, Markdown otherwise (`--format` overrides); other output (the problem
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
- **Live rounds are a category apart from virtual contests** (`virtual.KINDS`), because they have stakes: own command,
  store, digest scope and coaching event kind (`live` / `vc`), also for the same contest number. Never merge the lists. A
  live report has the official score, rank and rating change (`official_row`), never a reconstruction, unless entered
  out of competition. Nothing is final before the phase is FINISHED. Unofficial live rounds are only in these reports
  (`contest_groups(unofficial=True)`): --smart doesn't count them. A live round is never compared with a "recent
  level" that includes itself.
- **Notes on contests** (`gitgud_contest_notes.py`) are written offline, before anyone can tell which participation they belong to. The file
  has only facts (`start` ran at this local time, a note was written at that one); `groups` works out the participation on every
  reading and nothing stores it, so a sync can't duplicate, lose or misfile a note for good. It never guesses: a note is
  tied to the participation it was written during, or to the only one its context overlaps (or misses by less than
  `MATCH_SECONDS`, if no other context overlaps it: `finish` + `start` means playing again), as `before` / `after`. A note that
  far from it or more counts only if its context was already open during the participation. The others keep local times and are
  always mentioned (`unassigned_notes`). A live round has one start, the contest list's, whatever its saved reports say
  (Codeforces delays rounds), and one saved report: saving it drops those with another start. A finished context takes notes only
  when the user names its contest (`note 2229 C` or `2229C`, `for_note`): without the ID, one meant for a contest without `start`
  would land in the last one. A contest played without any notes takes them the same way, in a context marked `upsolving`: about the
  last time it had been played, however long ago, and never the reason to call that contest the latest. Something synced has to say
  that it was played, because 1C typed for C1 must not become a note on contest 1. An open context is never replaced silently, and
  only the user moves notes to another contest (`move`).
- `mashup note` has no `start` / `finish`, because gitgud knows the mashups: it takes the latest or the named one (`note GYM_ID B`,
  `--id`), and its confirmation says which. `mashup grade` takes the latest one with notes, since the next may be generated already.
- A digest never passes notes on an older contest off as the latest one (`without_report`), says when there are later notes than
  what it shows (`contest_report:ID`), and without a report `prior_exposure` is null (unknown), never `[]`.
- Contest notes, their grades and upsolves are evidence only. `report["notes"]` are gitgud's own remarks, never the user's notes;
  reports are computed and saved without them, `blocks` adds nothing to a report without notes and later work, and scores,
  performance, exposure and --smart never read them. The digest exports events and times, never conclusions such as "idea found at".
- Upsolves of a contest are worked out by `evidence` on every reading, by the rule of a mashup's (`training.later_work`): solo
  practice after the end, on a problem left unsolved, up to the first AC, and only until the user entered that contest again. The
  native submissions of a mashup are never among them: they would tell which problem a letter is.
- **Only the user grades an idea** (`grade` of `vc`, `live` and `mashup`, all through `notes.record_grades`). `correct` is about the
  idea, so nothing derives it from a verdict, and no command adds a confidence later, with hindsight. A grade goes to the note the user
  saw under that number, which counts over the whole contest or mashup; if the notes changed meanwhile, nothing is saved. The
  calibration keeps virtual contests, live rounds, mashups, upsolving and practice apart and always counts the ungraded ideas: failed
  ones are the easiest to leave out, and then the confidence looks better than it is. It marks a share among fewer than
  `CALIBRATION_MIN` graded ideas, in every table. A mashup without a report has no known end, so its notes count as taken during it.
- `live_vs_virtual` compares medians of rated live rounds and of virtual contests on unseen problems, says how many of each
  it counted, and gives no difference below `COMPARISON_MIN`. It is a gap, not a diagnosis: no output calls it anxiety.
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
- **Agent-friendly CLI & spoiler safety in JSON**: `gitgud digest` builds one structured dict
  (`schema_version: 1`) used for both JSON and Markdown/terminal output. It is strictly read-only
  (even with `--refresh`, never closes sessions or picks problems) and strips ratings, tags, solve
  counts, original problem codes/URLs/filenames from every nested object for unsolved/blind problems
  unless `--show-details`/`--show-topics` are explicitly passed. That includes what other agents saved
  (`digest.SpoilerFilter`, for every coaching record any command prints; themes and hypotheses are computed from
  the filtered store; for hints only those on a mashup letter, since marking a problem's code in another hint would
  tell that it is a letter), file names of blind letters
  (`public_link` / `public_snapshot`, also in error messages), `smart_topics` (null without
  `--show-topics`) and the fact that a problem is an open mashup letter. `--refresh` keeps going past mashups
  that can't be synced; saved results are shown with the reason in `freshness.unavailable`. With `--vc` / `--live` it
  syncs that report (`refresh_contest`, the same `sync_contests` as `gitgud vc`), and without a saved one it fails:
  exit 3 if the user never took part, 4 if Codeforces didn't answer.
- **Coaching, hints & code provenance**: Coaching objectives start `proposed` and require explicit
  user agreement (`agreed_by_user` / `--agree`) for every activation, also of a closed one; evidence counts from
  the last one. When the log began after that, a horizon on sessions is unknown (`is_due: null`), not false.
  `hints.of_session` is the only answer to which hints a session has, and `resolve_cli_target` /
  `code_owner` to which target and files a command means. Only a target with an AC can be confirmed
  independent. Assistance tracks four states
  (`unknown`, `no_recorded_assistance`, `independent`, `assisted`), never mixes into conjecture
  confidence calibration, and preserves `--smart` untouched. Code snapshots always set
  `submission_content_verified: false` (`unassociated` or `user_claimed_unverified`) and warn on
  shared/reused files such as `sol.cpp`; `another_problem` decides both whether to show a file's
  current contents and whether to snapshot it automatically.
- **Discussion isn't evidence**: `recurring_patterns` keeps apart mentions (`reviews`), distinct training events
  (`events`: a contest or session once, however many reviews or problems of it; a problem and the session on it
  are one) and the evidence each hypothesis cites. Themes are ranked by events, never by mentions. Two
  interpretations are the same hypothesis only if the later one names the earlier: never compare texts. Without
  evidence refs, the event a review is about is `unclassified`, never support, and an objective's verdict isn't
  evidence for a hypothesis. A revised review stops counting but is always shown, marked (`revised_by`). No
  scores and no decay: counts, dates and explicit statuses only.
- **`digest --no-coaching`** doesn't read `coaching.json` at all and sets `coaching` to null in every scope. A new
  digest field that carries what an agent concluded must respect it; the user's notes, postmortems and recorded
  hints are evidence and stay. The skill uses it to assess evidence before reading earlier interpretations.
- **The statement receiver can only store statements**: it listens on the loopback address only, checks the `Host` and the
  key before anything else, sends no CORS headers, stores through `save_captures` (the validation of every import) and
  answers with counts, never contents. Only `receiver install` prints the key; no other output, error or log may.
  `run` (systemctl) and `probe` have no defaults, so a test can't touch the user's services by accident. It must stay
  started per connection: no process that keeps running. The script sends only pages the user opened, is silent
  only when everything on the page was saved, and never loads a page by itself.
- **The MCP server is a thin adapter over the CLI** (`gitgud_mcp.py`): one fixed command per tool, run as a process with
  `--format json`, so filtering, validation, locks and merging exist once and each call reads the current files. A tool never
  takes a handle, path, flag, URL or command, and its schema refuses unknown fields. `run_gitgud` always passes `--no-show-details
  --no-show-topics`, which win over the config, and an empty stdin or the payload, never the server's stdin. No gitgud module
  imports it, and only `build_server` / `call` import the SDK. stdout is the protocol's; errors never quote the config or a URL's query.
- **An outdated MCP server only reads**: it runs the CLI from disk with the schemas and checks it started with, so once `source_build()` differs from
  `BUILD`, `call` refuses every tool without `read_only_hint` before looking at its arguments (`check_build`, error `restart_required`). `gitgud_ping`, the
  other reads and the `--diagnostics` probes keep working. There is no version number to maintain: any change in `gitgud*.py` counts.
- **MCP tools say what they do**: `gitgud_digest` and the `gitgud_coach_*` reads write nothing (so the digest ignores the
  statement inbox); syncing, original rounds and the inbox are `gitgud_refresh`, one at a time and 2 s apart (`paced`). Every
  record needs an `idempotency_key`, and mashups are named by their full local ID. A hint needs an explicit target, never
  "the active problem", which may be another one by now. No tool changes an objective's status or conclusion or confirms an
  independent solve: an agent's boolean isn't the user's agreement, so no schema has a field for it, and `check_lifecycle` refuses
  one anyway. `gitgud_objective_evaluate` only appends (closing is recommended in `follow_up`); the CLI does accept both. The probes stay behind `--diagnostics`, on disposable data only. How to
  coach stays in the skill; tool descriptions only say what a tool is for. Schemas stay below 5,000 bytes, without `$ref`.
- **The skill installer never destroys what it didn't make**: a copy the user edited (`copied_modified`) needs
  `--force`, an unrelated skill is never uninstalled, and a destination that is, contains or lies in the
  canonical source is refused even with `--force`.

## Keep it maintainable (standing request from the user)
The user wants this codebase easy for the next agent to navigate. With every change:
- Every module starts with a docstring saying what it is for; non-obvious functions get one
  explaining *why*, not just what (see `problem_identity`, `estimate_performance`).
- Keep the layering above: API/caching/CLI in gitgud.py, tracking/smart logic in
  gitgud_training.py, contest maths in gitgud_virtual.py, structured context in gitgud_digest.py,
  coaching in gitgud_coach.py, hints in gitgud_hints.py, artifacts in gitgud_artifacts.py. Don't
  duplicate helpers — reuse `attempt_summary`, `identify`, `save_json`, `update_json_file`,
  `duration_label`, etc.
- Name constants instead of burying magic numbers. The --smart tuning knobs (losses, recency
  half-life, similar rating range, re-suggestion cooldown, boost) live at the top of
  gitgud_training.py, each with a comment saying what it does; change behaviour there. The notes
  defaults (reminder minutes, max break, confidence buckets) live at the top of gitgud_notes.py.
- Update this file (`AGENTS.md`), `README.md`, and the canonical Agent Skill (`skills/gitgud/SKILL.md`
  and `skills/gitgud/references/`) in the same change that changes CLI commands, flags, schemas, or
  behavior. `test_skill.py` checks that documented CLI commands in `skills/gitgud/` remain valid
  against `gitgud.parse_args()`.
- Add a test for every behaviour change or bug fix; tests must stay offline.

## Adding an option or command
1. An option the config file may hold goes in `add_common_options` (every command except `config`, `skill` and `receiver` accepts it);
   one that only makes sense for one command goes in `command_parser` under that command.
   A new command is an entry in `COMMANDS` plus its arguments in `command_parser`.
2. Validate it in `parse_args` (see the existing `ap.error` checks). A removed flag goes in
   `RENAMED_FLAGS` so old habits get a pointer to the replacement.
3. Handle it in `run()`; put the logic in the module it belongs to, not inline in `run()`.
4. Document it in README.md (command / option tables) and add a test in test_gitgud.py.
