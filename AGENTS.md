# gitgud — notes for agents

CLI training buddy for Codeforces. It keeps one **active problem** (unsolved, matching the user's filters) until it's Accepted, logs
practice, takes notes, builds blind Gym mashups, and reports virtual and live contests. AI agents read it with `gitgud digest` and
save reviews, hints and objectives. User docs: README.md. How to coach: `skills/gitgud/`. Only dependency: `requests`.

This file has what you could break without noticing. The reasons are in the docstrings: read that of a module before changing it.

## Run and test

- `python3 gitgud.py COMMAND [options]`, command first (default `next`). Options also come from `~/.config/gitgud/config`.
- All tests: `python3 -m unittest`, or in half the time, one process per class:
  `grep -HoP '^class \K\w+Tests?(?=\()' test_*.py | sed 's/\.py:/./' | xargs -P 8 -n 1 python3 -m unittest`
- After changing `gitgud_mcp.py` or `test_mcp.py`: `.venv/bin/python -m unittest test_mcp` (elsewhere its stdio tests are skipped).
  After changing a userscript: `node --test userscripts/test-statement.cjs`, and README.md has the Chrome test of the mashup one.
- **Never touch the user's real files** in `~/.cache/gitgud/`, `~/.local/share/gitgud/` and `~/.config/gitgud/` while trying things out:
  set `HOME` and the `XDG_*_HOME` variables to a temporary folder. Tests patch `gitgud_core` (`USER_CACHE`, `CATALOG_CACHE`,
  `CONFIG_FILE`, `NOTES_FILE`, `get_json`), `builtins.input` and `gitgud_notes.interactive`.
- Tests stay offline. A test that talks to a process needs a deadline for the whole exchange.
- Codeforces allows one request every 2 seconds. Only mashups use the signed API (`private_api`): never log a signed URL or a key.

## Where things are

| File | What is in it |
|---|---|
| `gitgud.py` | `run()`: the flow of the commands that sync (sync, close the active problem, then report / pick); practice and contest notes |
| `gitgud_core.py` | paths, caches, API, catalog, problem identity, `sync_tracker`, `load_local`. Call it as `core.X`, which tests patch |
| `gitgud_cli.py` | commands, options, config file, `parse_args` |
| `gitgud_agent_cli.py` | digest, coach, hint, statement, code, skill, receiver |
| `gitgud_mashup_cli.py`, `gitgud_mashup.py`, `gitgud_mashup_report.py` | mashup actions; selection, manifest, history; results, upsolves, benchmark |
| `gitgud_assignment.py` | whether the slots of a mashup can be filled within limits on contests; imports nothing of gitgud |
| `gitgud_training.py` | `Tracker` (submissions, sessions), --smart, stats, safe JSON files, shared helpers |
| `gitgud_notes.py`, `gitgud_contest_notes.py` | practice notes, postmortem, calibration; notes on virtual and live contests |
| `gitgud_virtual.py` | contest reports, scoring, performance estimate |
| `gitgud_digest.py` | the digest, spoiler filter, mashup selectors |
| `gitgud_coach.py`, `gitgud_hints.py`, `gitgud_artifacts.py` | reviews and objectives; help received; statements and solution files |
| `gitgud_mcp.py` | optional MCP server, which runs the CLI for each call |
| `gitgud_receiver.py`, `gitgud_skill.py` | installers: statement receiver (systemd), Agent Skill |
| `gitgud_render.py` | documents -> terminal text or Markdown; imports nothing of gitgud |

`gitgud.py` -> `*_cli.py` -> `gitgud_core.py` -> the rest -> `gitgud_training.py` -> `gitgud_render.py`. Each module has its `test_*.py`;
`test_gitgud.py` and `test_mashup.py` run whole commands.

## Data

- **Caches** (`~/.cache/gitgud/`): catalog, `solved_cache.json` (submissions, sessions, contest reports), standings, statements.
- **Durable** (`~/.local/share/gitgud/`): `notes.json`, `mashups.json`, `coaching.json`, `hints.json`, `code.json` + `code_snapshots/`.
  They can't be rebuilt: an unreadable one raises and is never started over.
- Write only through `save_json` (atomic). Durable files: `update_json_file` / `file_lock`. `solved_cache.json` and `mashups.json` stay in
  memory while a run waits, so save them with `save_cache` / `History.save`, which keep what another terminal saved meanwhile. Never hold
  a lock during a request or a question.
- Existing files must keep working. Dropped fields go in `OBSOLETE_*_FIELDS`; raise `SUBMISSION_FORMAT` when `observe` stores a new one.

## Rules

**Spoilers.** Rating, solve count and tags appear only with `--show-details` / `--show-topics`, in every output, JSON and error message.
Which problem an open mashup letter is stays hidden, also in file names, links and what other agents wrote (`digest.SpoilerFilter`).

**Problems.** Compare problems with `tracker.identify`, never by `contestId:index`: Div. 1 and Div. 2 share tasks. In a mashup, easy and
hard versions are one task, too (`task_keys`). Automatic picks exclude reserved mashup problems and prefer rounds the user has touched.

**Mashup selection.** Without `--preserve-divs`, `--contiguous` and `--reserve-contests`, a seed must keep choosing the same problems.
- `--reserve-contests` is a hard limit per participant, on what `exposure()` says about the whole catalog. The `touched` counts are only
  a preference, empty with `--no-preserve-unseen`: never derive the limit from them, or from candidates already filtered.
- Choices are coupled through the contests they touch: ask `Assignment` after each pick, never pick first and reject at the end.

**Practice.**
- One active problem per handle. Only `next` picks and only `start` sets one. `digest --refresh` syncs without doing either.
- A solve is a synced solo AC, never assumed. Team submissions don't count. An upsolve never turns a contest failure into a success.
- "Time open" includes breaks and says so. `spent_seconds` is what the user reported. Never mix, guess or invent times.
- A skip isn't a give-up. Not reporting time or feeling is neutral for --smart. Notes and hints never feed it.
- Without `--notes`, nothing about notes is asked or printed. Questions only on a terminal, after the cache is saved.

**Contests.**
- Virtual and live are separate everywhere, because only live has stakes: command, store, digest scope, coaching events.
- A live report shows the official result, never a reconstruction (except out of competition). Show a performance only if it can be trusted.
- Later work never changes a saved result, in contests or mashups. `finished`, not the clock, unlocks what needs a final result.
- In a benchmark, speed among solvers never goes without the share of everyone.
- The participation a contest note belongs to is worked out on every reading and never stored. What doesn't fit is shown apart, not guessed.
- Only the user grades an idea: never derive `correct` from a verdict, and never add a confidence later. Always count the ungraded ones.

**Coaching.**
- Only the user activates, closes or reopens an objective, or confirms an independent solve. An agent's boolean isn't their agreement, so the
  MCP tools have no field for it.
- Mentions aren't evidence: count distinct training events, never reviews. Without evidence refs it is `unclassified`. No scores, no decay.
- Assistance has four states; `no_recorded_assistance` isn't `independent`. A local file is never verified as what was submitted.
- `--no-coaching` doesn't read `coaching.json`, and leaves out every field with an agent's conclusions.

**Receiver, MCP and skill.**
- The receiver listens on loopback, only stores statements and never keeps running. Only `receiver install` prints its key.
- The MCP server has no logic of its own: one fixed command per tool, no handle, path, flag or URL from the caller. stdout is the protocol's.
  It refuses to write once any `gitgud*.py` changed on disk (`check_build`), so tell the user to restart it after an update.
- The skill installer never replaces or removes what it didn't make without `--force`, and never its own source.
- Userscripts add no permanent interface to a page and never submit, log in or load a page by themselves.

**Output.** Results go to stdout, progress (`progress()`) to stderr, errors as one readable line. Exit codes: 1 other, 2 invalid input, 3 not
available locally, 4 Codeforces. Build reports as `gitgud_render` documents; the terminal shows no URLs but the problem's.

## Changing things

The user wants this easy to read for the next agent, and short.

- Put logic in the module it belongs to and reuse its helpers. Name constants; tuning values are at the top of their module.
- A new command is an entry in `COMMANDS` and `COMMAND_OPTIONS`, plus its function in `OFFLINE_COMMANDS`, `REPORTS` or `run()`. An option for
  the config file goes in `add_common_options`. Validate in `parse_args`. A removed flag goes in `RENAMED_FLAGS`.
- Every behavior change or fix has a test.
- If commands, flags or JSON fields change, update README.md and `skills/gitgud/` in the same commit (`test_skill.py` parses their commands).
- **Every session loads this file**, so `test_skill.py` limits its size. Add a rule only if someone could break it without noticing, in a
  line or two; the reason goes in a docstring. Prefer replacing a rule to adding one, and don't list new functions or fields.
