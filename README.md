# gitgud

A spoiler-free [Codeforces](https://codeforces.com) training companion for the terminal.
Ratings, tags, and solver counts stay hidden by default so you train like in a real contest.

- [Blind solo practice & smart picks](#blind-solo-practice) — one unseen problem at a time, biased toward weak topics
- [Blind Codeforces mashups](#blind-codeforces-mashups) — native Gym contests with speed benchmarks against rated participants
- [Thought-process notes](#thought-process-notes) — timestamped ideas, confidence calibration, and postmortems
- [Contests & progress](#contests--progress) — live rounds and virtual contests, reported apart and compared, with your notes on the timeline
- [AI coaching](#ai-coaching) — spoiler-safe context, persistent reviews, hint tracking, and statement capture for local agents

## Quick start

Requires Python 3.10+.

```bash
git clone https://github.com/perchuts/gitgud.git
cd gitgud
python3 -m pip install -r requirements.txt
mkdir -p ~/.local/bin
ln -s "$PWD/gitgud.py" ~/.local/bin/gitgud
```

Make sure `~/.local/bin` is on your `PATH` (or run `python3 gitgud.py`). Then set your defaults:

```bash
gitgud config
```

Only `--handle` is required. Save flags one or more per line in `~/.config/gitgud/config`:

```bash
--handle your_handle
--min-rating 2000 --max-rating 2200
--divs 2
--notes
```

Run `gitgud` to get your first problem:

```text
1858D · Trees and Segments
  Round  Codeforces Round 893 (Div. 2) · 2023
  Link   https://codeforces.com/contest/1858/problem/D
```

Solve it on Codeforces, report how it went, and grab the next one:

```bash
gitgud done 40m hard
gitgud
```

The first sync reads your submission history (a few seconds per thousand submissions). Later runs only fetch what's new.

### Profiles

Train in more than one mode by adding `[name]` sections to the same config file. Top-level flags always apply; a profile adds or overrides them when selected:

```bash
--handle your_handle
--notes
--profile speed

[speed]
--min-rating 1800 --max-rating 2200
--divs 1,2,educational

[challenge]
--min-rating 2300 --max-rating 2500
--divs 1
```

Switch for a single run with `gitgud --profile challenge`. All profiles share one active problem.

## Blind solo practice

```bash
gitgud                       # show your current problem, or pick a new one
gitgud done 40m hard         # record time worked (e.g. 45m, 1h30m) and feel (easy/ok/hard)
gitgud give-up 1h            # close as given up (time is optional)
gitgud skip                  # drop it without counting a give-up
gitgud start 1858E           # pick a specific problem yourself (code or URL)
gitgud log 1858D 1h hard     # log a solve done outside gitgud so --smart learns from it
```

- **No spoilers by default:** Add `--show-details` (rating and solver count) or `--show-topics` (tags) only when you want them.
- **Weak-topic targeting (`--smart`):** Learns from your sessions, logged solves, contests, and VCs over the last 180 days (`--training-window`). Give-ups, wrong submissions, slow solves, and `hard` ratings push a topic up; `easy` pulls it down. Run `gitgud topics` to see the breakdown.
- **Preserves unseen rounds:** Prefers contests you've already touched so fresh rounds stay intact for virtuals (`--no-preserve-unseen` to turn this off).

`done` and `give-up` apply to your latest solved or given-up problem (until you submit to the next active one), so you can always report or revise later. `gitgud show` checks your active problem without ever picking a new one.

## Blind Codeforces mashups

`gitgud mashup` picks unseen problems (default `trio`: 3 problems, 105 minutes) and opens the native Codeforces Gym creator behind a spoiler cover. It fills the form, checks each problem, disables manager mode after creation, and takes you straight to the virtual participation page—Codeforces handles the timer, judging, and standings.

When it's over, `gitgud mashup report` compares each solved problem against official solo participants in your target rating band (default 2300–2499):

```text
           You   Median  Faster  Ahead                            Solved by
  A*      8:00    11:48     78%    79%  █████▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓·  327/341 (96%)
  C      51:29    38:03     26%    72%  ███████▓▓░░░░░··········  47/126 (37%)
  D   unsolved  1:02:27       —      —  ████░░░░░░··············  28/174 (16%)
```

- **Times are since your previous AC** (or the start for your first solve), measured the same way for you and the original contestants.
- **Bar legend:** `█` as fast as you or faster, `▓` slower, `░` tried and failed, `·` never submitted. Read **Faster** (among solvers) together with **Ahead** (among everyone in the band).
- **`*`** means nobody in your band entered that round officially (e.g. a Div. 2 round for 2300+), so it compares against the closest range below.
- **Unsolved problems stay hidden** until you upsolve them or pass `--show-details`.

```bash
gitgud mashup                             # generate a trio (105 min) and open the creator
gitgud mashup --preset four               # 4 problems, 150 min
gitgud mashup --handles you,teammate      # exclude everyone's seen problems for a shared mashup
gitgud mashup note B "trying greedy" 60   # take offline notes mid-contest (letter + optional confidence)
gitgud mashup note 555001 B "it was parity"  # also afterwards, on an older mashup: its Gym contest ID, or --id
gitgud mashup grade                       # which ideas were right? lists your notes and asks (or at once: grade 2+ 5-)
gitgud mashup report                      # view results and benchmark
gitgud mashup report --refresh            # pick up post-contest upsolves without changing the score
gitgud mashup resubmit --open             # open Gym ACs next to original problem submission pages
```

Shared Div. 1/2 tasks and easy/hard versions (F1/F2) count as one task, so you never get two versions or one whose sibling you've seen.

<details>
<summary>One-time setup (Tampermonkey + optional API key for results)</summary>

**Browser setup (for generating mashups):**

1. Install [Tampermonkey](https://www.tampermonkey.net/) (on Chrome, enable [Allow User Scripts](https://www.tampermonkey.net/faq.php?ext=dhdg&q=Q209)).
2. Install [gitgud-mashup.user.js](https://raw.githubusercontent.com/perchuts/gitgud/main/userscripts/gitgud-mashup.user.js) (or paste [userscripts/gitgud-mashup.user.js](userscripts/gitgud-mashup.user.js) into a new script for a local checkout).
3. Sign in to Codeforces and verify you can open [Create Mashup Contest](https://codeforces.com/mashup/new) (**Gym → Mashups**). You should see an **Import gitgud mashup** button on the blank form.

The userscript never logs you in, shares contests, edits existing contests, or submits solutions. You always click **Create mashup on Codeforces** and start the participation yourself.

**Optional API key (for reports and automatic attachment):**

Generation and notes need no key. Codeforces requires signed requests for private Gym standings, so create a key at [Codeforces API settings](https://codeforces.com/settings/api) and save it outside the repo in `~/.config/gitgud/codeforces.json`:

```json
{"key": "YOUR_API_KEY", "secret": "YOUR_API_SECRET"}
```

Protect it with `chmod 600 ~/.config/gitgud/codeforces.json`. Alternatively, export `GITGUD_CF_KEY` and `GITGUD_CF_SECRET` in your environment.

</details>

<details>
<summary>Custom presets, recovery & troubleshooting</summary>

| Preset | A | B | C | D |
|---|---|---|---|---|
| `trio` (105 min) | 1400–1700 | 1700–2100 | 1800–2200 | |
| `four` (150 min) | 1400–1700 | 1700–2100 | 1900–2200 | 2100–2400 |

Define your own preset in `gitgud config` (up to 26 letters):

```bash
[sprint]
--define-preset sprint:75:1600-1900,1800-2200,2000-2400
--preset sprint
--benchmark-range 2300-2499
```

Run `gitgud mashup --profile sprint`.

Recovery commands if a browser redirect or layout change gets in the way:

```bash
gitgud mashup --list                  # show saved local mashups
gitgud mashup status --refresh        # check whether native results exist
gitgud mashup open                    # reopen the saved selection
gitgud mashup export mashup.json      # export for "Import gitgud mashup" in the browser
gitgud mashup import mashup.json      # save an exported selection
gitgud mashup attach 123456           # link a native Gym contest ID manually
gitgud mashup manual                  # reveal original codes to build the contest by hand
gitgud mashup report --offline        # show the last saved report without network access
```

Use `--id LOCAL_ID` (from `--list`) to target an older mashup.

</details>

## Thought-process notes

Record what you're thinking while you solve—no timestamps to type, works offline:

```bash
gitgud note "maybe greedy by increasing deadline" 60   # optional 0–100 confidence
gitgud note "found a counterexample for n=4"
```

With `--notes` enabled, gitgud reminds you after 15 minutes without a note (`--note-reminder`) and runs a short 3-step postmortem after `done` or `give-up`: pick the note with the core idea, grade conjectures (e.g. `1- 3+`), and write a short lesson. Press Enter to skip any prompt.

Run `gitgud notes` to see your timeline alongside confidence calibration:

```text
1858D — Trees and Segments
  Result  AC, 1 wrong submission · 58m open (55m reported) · felt hard

  Minute  Event       Graded     Thought
      18  Note (40%)  incorrect  maybe a greedy works
      26  Note                   a small brute force breaks the greedy
      34  Note (75%)  correct    prefix and suffix DP, then combine (core idea)
      47  WA                     first submission
      58  AC                     accepted

  Lesson  check the greedy on small cases before trusting it
```

Export with `gitgud notes --days 30 > review.md` or `gitgud notes --format csv > notes.csv`. Notes never affect `--smart`.

These are notes on your current practice problem. During a contest, use [`gitgud vc note` or `gitgud live note`](#notes-during-a-contest), and in a mashup `gitgud mashup note`.

## Contests & progress

After a virtual contest on Codeforces, run `gitgud vc 1975` (or `gitgud vc` for your last 5):

```text
Virtual contest 1975 · Codeforces Round 947 (Div. 1 + Div. 2)
Started 2026-12-21 15:00 · finished
Solved 4/8 · reconstructed score 4820 · penalty 0

  Performance     ~2380 (Elo expected-rank model; rank 412 in a field of 3840 rated opponents)
  Current rating  2310
  Recent level    ~2320 (median of 3 rated rounds, same model)
  This VC         near your recent level (+60 points)
```

**Live rounds are a separate category**, because they have stakes that a virtual contest lacks. `gitgud live 1984` (or `gitgud live` for your last 5) shows the official score, rank and rating change:

```text
Live contest 1984 · Global Round 26
Started 2026-11-09 14:35 · finished
Solved 5/9 · official score 5230 · rank 640

  Performance    ~2250 (Elo expected-rank model; rank 640 in a field of 9800 rated opponents)
  Rating change  2200 → 2217 (+17)
```

`gitgud live --list` ends with your median performance in rated live rounds next to that of your virtual contests on unseen problems, from the saved reports of the last year (at least 3 of each). Agents see the same comparison and can review live rounds apart from virtual ones. Rounds you entered out of competition are listed as unofficial, with a reconstructed score, and stay out of the comparison. Results are re-read for 3 days after a round, since hacks and rating updates can still change them.

Performance estimates appear only when scoring validates against official standings and the field has at least 20 rated opponents. Team contests are left out.

What you submit in practice after a contest, on problems you left unsolved, is in the report too, as "After the contest". It never changes the score.

### Notes during a contest

Write down what you think while you play, on any problem, solved or not. Everything here but the last command works offline and does nothing on Codeforces, where you still start the contest yourself:

```bash
gitgud vc start 2229                          # a little before or after you start it on Codeforces
gitgud vc note C1                             # asks for the note and how sure you are
gitgud vc note B "exchange argument works" 80 # or all at once
gitgud vc notes                               # what you wrote so far (`notes B`: on one problem)
gitgud vc finish                              # optional
gitgud vc 2229                                # sync, and the report with your notes
```

```text
Timeline
   Elapsed  Problem  Event       Graded     Note
  -0:01:30  A        Note                   reading everything first
   0:04:12  A        Note (95%)  correct    implementation ready
   0:07:31  A        AC
   0:09:45  B        Note                   sort by deadline?
   0:18:20  B        Note (80%)  correct    exchange argument works
   0:24:11  B        WA
   0:27:42  B        AC
   0:31:02  C1       Note (60%)  incorrect  it's a recurrence
   0:48:55  C1       Note                   stuck, switching to D

After the contest
The result above doesn't change.

  Problem  In the contest  Upsolve   Since end  Submissions
  C1       unattempted     upsolved    0:31:00  2 (1 rejected)

  Since end  Problem  Event       Graded   Note
    0:14:00  C1       Note (70%)  correct  it was just parity
    0:22:00  C1       WA
    0:31:00  C1       AC
```

`gitgud live start 2302`, `gitgud live note A` and the rest do the same in a live round, apart from your virtual contests.

- **`start` and `finish`** say which contest your notes are for, since gitgud can't see what you play until you sync. (It made your mashups, so those need neither.) `finish` is optional, unless you want to `start` another contest, or the same one again, within a day.
- **Times:** until you sync, they count from `start`; then from the official start, so it doesn't matter if you ran `start` some minutes off. `gitgud vc status` shows both.
- **The same contest again:** run `finish`, then `start`. Each participation keeps its own notes. The ones that fit none, such as those of a try without submissions, stay in `gitgud vc notes 2229` with their local times, and the report says so.
- **While upsolving**, now or days later, name the contest: `gitgud vc note 2229 C1 "it was just parity" 70` (or `2229C1`), even if you took no notes during it. (Without the ID, `note` needs an open contest, so that a note on a new one never lands in the last.) Another `start` counts as playing it again.
- **Wrong contest:** `gitgud vc move 2230 2229` (or `gitgud vc move 2229 live`) files your latest notes on it where they belong.
- An open contest closes by itself after a day. Notes never change a score, a performance estimate or a pick.

**After the contest**, the report has what you did next on the problems you left: these notes, your practice submissions up to the first AC, any hint an agent recorded, and the notes from `gitgud start 2229E` and `gitgud note`.

**Was the idea right?** A rejected submission can be a right idea badly implemented, so gitgud never guesses. Once you know, say it yourself:

```bash
gitgud vc grade 2229                          # lists the notes with their numbers, then asks
gitgud vc grade 2229 2+ 4+ 5- 7+              # 5 was wrong, the others right ("5?" takes it back)
gitgud notes                                  # how often you were right at each confidence
```

`gitgud live grade` and `gitgud mashup grade` do the same for live rounds and [mashups](#blind-codeforces-mashups).

`gitgud notes` keeps virtual contests, live rounds, mashups, upsolving and practice apart, so you can compare your judgment with and without the clock. Only ideas with a confidence count, and you can't add one later, so give it when you write the idea down. Grade the failed ones too: leaving them out makes you look better calibrated than you are, so the table also counts the ungraded.

A `*` marks a percentage from fewer than 20 graded ideas. Don't read much into it yet: even if you are really right 80% of the time, 5 ideas show 60% or less one time in four.

### Progress

- `gitgud stats` — practice sessions, completion rate (skips excluded), difficulty feelings, and reported work vs. time open including breaks.
- `gitgud solved` — all your Codeforces solves by year, month, and rating (shared Div. 1/2 tasks counted once).

Every report (`stats`, `solved`, `topics`, `vc`, `live`, `notes`, `mashup report`) renders aligned and colored in a terminal (`--bar-color`, `NO_COLOR`) and automatically switches to clean Markdown when piped or redirected. Override with `--format terminal|markdown`.

## AI coaching

gitgud works with local AI agents that have shell access—**Claude Code, Codex CLI, Gemini CLI, and Antigravity**. It never calls an LLM itself and needs no AI API key.

Install the bundled [Agent Skill](skills/gitgud/SKILL.md) once:

```bash
gitgud skill install       # symlinks into ~/.agents/skills/gitgud and ~/.claude/skills/gitgud
gitgud skill status        # verify links and reload instructions
gitgud skill uninstall     # remove only gitgud-managed links/copies
```

Start a new agent session (or run `/skills reload` in Gemini CLI). Then ask naturally:

- *"I just finished my mashup — review my pacing and mistakes."*
- *"I'm stuck on my active problem; give me a small hint without spoiling tags or rating."*
- *"Check my `sol.cpp` for bugs or a counterexample."*
- *"Look at my last 30 days and check progress on my active coaching objectives."*

What powers it under the hood:

- **Spoiler-safe context (`gitgud digest`):** Read-only JSON or Markdown snapshots (`--current`, `--mashup latest-finished --refresh`, `--vc latest`, `--days 30`, `--no-coaching`) that strip ratings, tags, and blind mashup IDs—even from text earlier agents saved.
- **Persistent coaching memory (`gitgud coach`):** Saves reviews that separate facts from hypotheses, tracks recurring themes across distinct events (`gitgud coach patterns`), and keeps training objectives that only activate once you explicitly agree (`--agree`).
- **Honest hint & code tracking (`gitgud hint`, `gitgud code`):** Logs hints (`1–5`) separately from confirmed independent solves (`gitgud hint confirm-independent`), and snapshots local solution files while warning if a reused file like `sol.cpp` may belong to a different problem.
- **Statement capture (`gitgud receiver`, `gitgud statement`):** Install [userscripts/gitgud-statement.user.js](userscripts/gitgud-statement.user.js) in Tampermonkey so agents never guess statements from titles. Run `gitgud receiver install` and paste the one-time code into Tampermonkey to save every problem page you open automatically (localhost socket activation, no always-on server). Prefer manual capture? Press **Alt+G** to copy (`gitgud statement save --clipboard`) or **Alt+Shift+G** to download (`--statement-inbox ~/Downloads`). The script never reads sidebar tags or ratings.

See [skills/gitgud/references/cli-reference.md](skills/gitgud/references/cli-reference.md) for the full agent CLI reference.

### Restricted clients (MCP)

Some clients, like ChatGPT Work, run shell commands where `~/.local/share/gitgud` is read-only and Codeforces is unreachable. For them there is an optional local MCP server, [gitgud_mcp.py](gitgud_mcp.py): it lets the agent refresh and read your practice (mashups, virtual and live contests, single problems, the last weeks), save reviews, record the hints it gives, and propose and evaluate objectives, through the same code, files and IDs as the CLI. It never shows ratings, tags or original problems. Activating or closing an objective and confirming an independent solve stay in the terminal: those are your decisions, and an agent can't agree for you.

```bash
cd ~/gitgud
uv venv .venv && uv pip install --python .venv/bin/python -r requirements-mcp.txt   # Python 3.11+

# ChatGPT desktop, Codex CLI and the Codex IDE extension share ~/.codex/config.toml
codex mcp add gitgud -- ~/gitgud/.venv/bin/python ~/gitgud/gitgud_mcp.py
# Claude Code (optional: its shell can already use the CLI)
claude mcp add --scope user gitgud -- ~/gitgud/.venv/bin/python ~/gitgud/gitgud_mcp.py
```

Restart the client and ask in a new conversation: *"Can you review my latest mashup?"* or *"I'm stuck on my current problem, give me a small hint."* The first refresh of a contest also reads the original rounds and can take longer than the 60 seconds Codex waits by default. Asking again works, or add `tool_timeout_sec = 300` under `[mcp_servers.gitgud]` in `~/.codex/config.toml`. Restart the client after updating gitgud, too: until then its tools still read your saved practice, but refuse to refresh or save anything (`restart_required`).

To remove it: `codex mcp remove gitgud`, `claude mcp remove --scope user gitgud`, `rm -r ~/gitgud/.venv`.

<details>
<summary>Check what a client can do</summary>

MCP gives no permissions of its own: the server has whatever the client that starts it gives it. Register it with `--diagnostics` at the end to also get two probes, `gitgud_test_write` (a temporary folder in each of gitgud's folders) and `gitgud_test_network` (one public Codeforces request), restart and ask:

> Use only the registered gitgud MCP tools for this check. Call gitgud_ping and gitgud_test_write. Report the configured handle, whether you can access the intended data and cache locations, and whether the disposable lock, write, readback and cleanup succeeded in each. If a tool is unavailable, say which one. Do not run shell commands, contact Codeforces or save a coaching review.

Compare the answer with `python3 gitgud_mcp.py --info`: the handle, paths and each `folder_id` must match (another ID means another folder at the same path), and so must `build`. `restart_required: true` in the client's answer means that its server still runs older code than what is on disk (`disk_build`): restart the client.

</details>

## Commands

The command always comes first (e.g. `gitgud done 40m --no-progress`). Run `gitgud --help` or `gitgud COMMAND --help` for flags.

| Command | What it does |
|---|---|
| `gitgud` | Show your current problem, or pick a new one |
| `gitgud config` | Edit defaults and profiles |
| `gitgud done [TIME] [FEEL]` | Report working time and difficulty for a solve |
| `gitgud give-up [TIME]` | Close the current problem as given up |
| `gitgud skip` | Drop the current problem without counting a give-up |
| `gitgud start PROBLEM` | Make a chosen problem your active session |
| `gitgud log PROBLEM [TIME] [FEEL]` | Log a solo solve done outside gitgud |
| `gitgud note ["TEXT" [CONF]]` | Record a timestamped thought on your active problem |
| `gitgud show` | Show your active problem without picking one |
| `gitgud stats` | Session summary, completion rate, and solve times |
| `gitgud solved` | All Codeforces solves by year, month, and rating |
| `gitgud topics` | Weak-topic profile used by `--smart` |
| `gitgud vc [CONTEST_ID]` | Virtual contest reports and Elo performance estimates |
| `gitgud live [CONTEST_ID]` | Live contest reports: official result, rating change, comparison with your VCs |
| `gitgud vc ACTION`, `gitgud live ACTION` | Notes during a contest or its upsolves: `start CONTEST_ID`, `note [CONTEST_ID] PROBLEM ["TEXT" [CONF]]`, `status`, `notes [CONTEST_ID] [PROBLEM]`, `grade [CONTEST_ID] [GRADES]`, `finish`, `move` |
| `gitgud mashup [ACTION]` | Generate, recover, note, grade, or report blind mashups |
| `gitgud notes` | Timeline, confidence calibration (also of your ideas in contests and mashups), and postmortem report |
| `gitgud digest [options]` | Read-only spoiler-safe context for review or AI agents |
| `gitgud coach [ACTION]` | Coaching reviews, themes, hypotheses, and objectives |
| `gitgud hint [ACTION]` | Record, evaluate, or confirm assistance while solving |
| `gitgud statement [ACTION]` | Capture, import, and inspect local problem statements |
| `gitgud code [ACTION]` | Link and snapshot local solution files |
| `gitgud skill [ACTION]` | Install, inspect, or uninstall the Agent Skill |
| `gitgud receiver [ACTION]` | Set up automatic local statement saving from the browser |

<details>
<summary>All config & CLI options</summary>

Defaults can be saved in `~/.config/gitgud/config`; CLI flags override them.

| Option | Default | Meaning |
|---|---|---|
| `--handle HANDLE` | required | Your Codeforces handle |
| `--profile NAME` | none | Activate a `[NAME]` profile section |
| `--min-rating`, `--max-rating` | 2200, 2500 | Problem rating range |
| `--from-year`, `--to-year` | 2022, none | Contest year range |
| `--divs` | `1,2,educational,combined` | Round types: `1`–`4`, `educational`, `combined` |
| `--count N` | 1 | Suggest N problems (the first becomes active) |
| `--smart` | off | Favor weak topics |
| `--training-window DAYS` | 180 | Days of history `--smart` learns from (`0` = all) |
| `--seed N` | random | Reproducible picks |
| `--preserve-unseen` / `--no-preserve-unseen` | on | Prefer touched rounds so unseen ones stay fresh |
| `--preset NAME` | `trio` | Mashup preset (`trio`, `four`, or custom) |
| `--duration MIN` | preset | Override mashup duration |
| `--define-preset NAME:MIN:LOW-HIGH,...` | none | Define a custom mashup preset (repeatable) |
| `--benchmark-range LOW-HIGH` | 2300–2499 | Pre-contest rating band for mashup benchmarks |
| `--show-details` / `--no-show-details` | off | Reveal ratings and solver counts |
| `--show-topics` / `--no-show-topics` | off | Reveal tags and topic analysis |
| `--notes` | off | Enable note reminders and postmortem prompts |
| `--note-reminder MIN` | 15 | Minutes before a note reminder (`0` = off) |
| `--bar-color COLOR` | `blue` | Bar color (`red`..`white`, `none`, or hex `RRGGBB`) |
| `--no-progress` | off | Hide `[gitgud] ...` progress messages |
| `--refresh-catalog` | off | Re-download the problem list now |
| `--refresh-solved-cache` | off | Re-read your full submission history |
| `--code-dir DIR` | none | Directory of solution files named like `1817C.cpp` |
| `--code-file PATH` | none | Default active solution file (e.g. `~/cp/sol.cpp`) |
| `--statement-inbox DIR` | none | Auto-import `gitgud-statement-*.json` downloads |

Command-specific flags (CLI only): `--show`/`--path` (`config`), `--days N` (`stats`, `solved`, `notes`), `--format terminal|markdown` (all reports; `notes` also accepts `csv`), `--max-break MIN` (`notes`), `--limit N` (`vc`, `live`), `--list` (`vc`, `live`, `mashup`), `--handles H1,H2` and `--no-open` (`mashup`), `--id LOCAL_ID` (`mashup` actions), `--refresh` (`mashup status`/`report`/`resubmit`, `digest`), `--offline` and `--no-benchmark` (`mashup report`), `--open` (`mashup resubmit`).

</details>

## Your data

- **Config:** `~/.config/gitgud/config` (and optional `codeforces.json` API credentials).
- **Caches (`~/.cache/gitgud/` or `$XDG_CACHE_HOME/gitgud/`):** problem catalog, submission history, active problem & sessions, cached VC standings, and captured statements.
- **Durable data (`~/.local/share/gitgud/` or `$XDG_DATA_HOME/gitgud/`):** notes, also those on contests, & postmortems (`notes.json`), mashups (`mashups.json`), coaching memory (`coaching.json`), hints (`hints.json`), and solution snapshots (`code.json`, `code_snapshots/`). Survives clearing the cache.

Multiple terminals can run `gitgud` concurrently—each run merges only what it changed. Public API requests are spaced at least 2 seconds apart.

## Tests

```bash
python3 -m unittest
.venv/bin/python -m unittest test_mcp   # the MCP server over stdio; skipped without requirements-mcp.txt
node --test userscripts/test-statement.cjs
```

All of them use mocked responses and offline fixtures (no network needed). Contributor and agent conventions live in [AGENTS.md](AGENTS.md).

<details>
<summary>Optional browser fixture test for the mashup userscript</summary>

Requires Node, Chrome, and a temporary `playwright-core` install (intercepts all requests):

```bash
test_dir=$(mktemp -d)
npm install --prefix "$test_dir" playwright-core
NODE_PATH="$test_dir/node_modules" CHROME=/usr/bin/google-chrome node --test userscripts/test-mashup.cjs
```

</details>

## License

[MIT](LICENSE)
