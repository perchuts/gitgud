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

### Choosing which rounds to spend

By default a mashup prefers rounds you have already touched, of any division. To practice on recent problems and still keep fresh rounds for full virtual contests:

```bash
gitgud mashup --preserve-divs 1,combined              # save fresh Div. 1 and combined rounds, use the others freely
gitgud mashup --reserve-contests 1,combined:10        # never go below 10 untouched ones, whatever happens
gitgud mashup --contiguous                            # consecutive problems of one round, like its C, D, E as A, B, C
gitgud mashup --contiguous --contiguous-tolerance 100 # accept ratings 100 points off if no round fits exactly
gitgud mashup --no-preserve-unseen --reserve-contests 1,combined:10   # no preference at all, only the limit
```

| | `--preserve-divs DIVS` | `--reserve-contests DIVS:N` |
|---|---|---|
| Kind | A preference: which untouched rounds are worth saving | A hard limit: untouched rounds that each participant always keeps |
| If it can't be met | Touches as few of those rounds as possible | No mashup, and nothing is saved |
| Turned off by | `--no-preserve-unseen`; `--no-preserve-divs` goes back to saving every division | Only `--no-reserve-contests` or `N` = 0, never `--no-preserve-unseen` |

They work together and in config profiles, where the command line can undo them (also with `--no-contiguous`):

```bash
--define-preset speed:60:1400-1700,1700-2000,1900-2200
--define-preset standard:105:1700-2000,1900-2300,2100-2500
--define-preset extended:150:1700-2000,1900-2300,2100-2500,2400-2700

[standard]
--preset standard
--from-year 2022 --to-year 2025
--divs 1,2,combined
--preserve-divs 1,combined
--reserve-contests 1,combined:10
```

Then `gitgud mashup --profile standard` mixes rounds, and `gitgud mashup --profile standard --contiguous` takes a section of one.

<details>
<summary>What gives way first, and how the reserve counts</summary>

**Never relaxed:** `--divs`, the years, the preset's ranges, what any participant has seen, and the reserve. If nothing is left, gitgud says so, saves nothing and doesn't open the browser. Among what is left, in this order:

1. With `--contiguous`, sections whose ratings all fit exactly. Only if there are none, those within `--contiguous-tolerance`.
2. With `--preserve-divs`, mashups that touch no round worth saving, then those that touch the fewest. This often means several problems of the same round. Without it, rounds you have touched.
3. A weighted draw (`--seed` repeats it). A mixed mashup favors different rounds, Div. 1 and combined ones, and new topics. A contiguous one draws a round, where a Div. 2 round that ran alone weighs three times as much as any other, and then a section of it.

So a mashup can still use up a round that `--preserve-divs` would save: when nothing else is possible, or when a section of it is the only exact fit. gitgud doesn't say so, because that would hint at where a problem comes from. Only `--reserve-contests` rules it out, at its floor. With a reserve, `mashups.json` has each participant's count before and after.

**A contiguous section** follows the letters of the round, even if a later problem is easier. C1 and C2 are alternatives for C. A letter that is missing from the catalog, unrated, seen or out of range breaks the section: nothing is skipped or replaced. The catalog lists a task shared by two divisions only once, usually under Div. 1, so most Div. 2 sections come from rounds that ran alone.

**The reserve** counts rounds, not problems:

- It counts finished rounds of those divisions (the same types as `--divs`) that started from `--from-year` to `--to-year` (UTC) and have at least one ordinary programming problem in the catalog, rated or not. `--divs` and the preset don't change the count.
- `1,combined:10` means 10 in total, not 10 of each. Only one reserve applies: a later one replaces it.
- A round is untouched until you submit to, are suggested, start, take notes on or reserve in a mashup any of its problems, or a copy of one in another division. A reserved mashup counts even if you never play it.
- Three problems of one round use up one round. A task that is in two reserved rounds uses up both. With `--handles`, each participant has their own count.
- If you are already below N, gitgud warns you and only makes mashups that use up none.
- It is counted again just before saving, in case another terminal reserved something meanwhile. Then you may be asked to run the command again.
- If the catalog lists a shared task only under Div. 2, gitgud can't know that it touches the Div. 1 round. This is rare.

</details>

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

`gitgud live --list` compares your median performance in rated live rounds with that of your virtual contests on unseen problems, over the last year (at least 3 of each). Rounds you entered out of competition stay out of it. Results are read again for 3 days after a round, since hacks and rating updates can still change them.

Performance estimates appear only when scoring validates against official standings and the field has at least 20 rated opponents. Team contests are left out. What you submit later on problems you left unsolved is shown under "After the contest", and never changes the score.

### Notes during a contest

Write down what you think while you play. Everything here but the last command works offline and does nothing on Codeforces, where you still start the contest yourself:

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

`gitgud live start 2302`, `gitgud live note A` and the rest do the same in a live round.

- **`start`** says which contest your notes are for, since gitgud can't see what you play until you sync. It needn't be exact: once synced, times count from the official start. `finish` is only needed to `start` another contest, or the same one again, within a day.
- **While upsolving**, even days later, name the contest: `gitgud vc note 2229 C1 "it was just parity" 70`, also if you took no notes during it.
- **Wrong contest?** `gitgud vc move 2230 2229` (or `gitgud vc move 2229 live`) files your latest notes where they belong.
- Notes that fit no known participation stay in `gitgud vc notes 2229` with their local times, and the report says so.

**Was the idea right?** A rejected submission can be a right idea badly implemented, so gitgud never guesses. Say it yourself:

```bash
gitgud vc grade 2229                          # lists the notes with their numbers, then asks
gitgud vc grade 2229 2+ 4+ 5- 7+              # 5 was wrong, the others right ("5?" takes it back)
gitgud notes                                  # how often you were right at each confidence
```

`gitgud live grade` and `gitgud mashup grade` do the same. `gitgud notes` keeps virtual contests, live rounds, mashups, upsolving and practice apart. Only ideas with a confidence count, and you can't add one later. Grade the failed ones too, or you will look better calibrated than you are: the table also counts the ungraded. A `*` marks a percentage from fewer than 20 ideas, too few to trust yet.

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

The agent uses these commands, which you can run too:

- **`gitgud digest`:** read-only, spoiler-safe context (`--current`, `--mashup latest-finished --refresh`, `--vc latest`, `--days 30`).
- **`gitgud coach`:** reviews that keep facts apart from hypotheses, recurring themes (`gitgud coach patterns`), and training objectives that start only once you agree.
- **`gitgud hint`:** the help you got (levels 1–5), and solves you confirm as independent (`gitgud hint confirm-independent`).
- **`gitgud code`:** your solution files and snapshots of them, with a warning if a reused file like `sol.cpp` may belong to another problem.
- **`gitgud statement`, `gitgud receiver`:** problem statements, so that agents never guess them. Install [userscripts/gitgud-statement.user.js](userscripts/gitgud-statement.user.js) in Tampermonkey, run `gitgud receiver install` and paste its code into the Tampermonkey menu once: every problem page you open is then saved on your computer (no server keeps running). By hand, **Alt+G** copies a statement (`gitgud statement save --clipboard`) and **Alt+Shift+G** downloads it (`--statement-inbox ~/Downloads`). The script never reads tags or ratings.

Full reference: [skills/gitgud/references/cli-reference.md](skills/gitgud/references/cli-reference.md).

### Restricted clients (MCP)

Some clients, like ChatGPT Work, run shell commands where gitgud's files are read-only and Codeforces is unreachable. For them there is an optional local MCP server, [gitgud_mcp.py](gitgud_mcp.py), with the same data and rules as the CLI. It never shows ratings, tags or original problems, and activating or closing an objective and confirming an independent solve stay in the terminal: those are your decisions.

```bash
cd ~/gitgud
uv venv .venv && uv pip install --python .venv/bin/python -r requirements-mcp.txt   # Python 3.11+

# ChatGPT desktop, Codex CLI and the Codex IDE extension share ~/.codex/config.toml
codex mcp add gitgud -- ~/gitgud/.venv/bin/python ~/gitgud/gitgud_mcp.py
# Claude Code (optional: its shell can already use the CLI)
claude mcp add --scope user gitgud -- ~/gitgud/.venv/bin/python ~/gitgud/gitgud_mcp.py
```

Restart the client, and again whenever you update gitgud: until then its tools can read your practice but refuse to save anything (`restart_required`). The first refresh of a contest can take longer than the 60 seconds Codex waits by default. Ask again, or add `tool_timeout_sec = 300` under `[mcp_servers.gitgud]` in `~/.codex/config.toml`.

To remove it: `codex mcp remove gitgud`, `claude mcp remove --scope user gitgud`, `rm -r ~/gitgud/.venv`.

<details>
<summary>Check what a client can do</summary>

The server has only the permissions that the client gives it. Register it with `--diagnostics` at the end to also get two probes, `gitgud_test_write` and `gitgud_test_network`, restart and ask:

> Use only the registered gitgud MCP tools for this check. Call gitgud_ping and gitgud_test_write. Report the configured handle, whether you can access the intended data and cache locations, and whether the disposable lock, write, readback and cleanup succeeded in each. If a tool is unavailable, say which one. Do not run shell commands, contact Codeforces or save a coaching review.

Compare the answer with `python3 gitgud_mcp.py --info`: the handle, the paths, each `folder_id` and `build` must match.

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
| `--preserve-divs DIVS` / `--no-preserve-divs` | all | Which untouched rounds `--preserve-unseen` saves in mashups |
| `--reserve-contests DIVS:N` / `--no-reserve-contests` | none | Hard limit: untouched rounds of these divisions that mashups always leave |
| `--contiguous` / `--no-contiguous` | off | Mashups of consecutive problems of one round |
| `--contiguous-tolerance N` | 0 | Rating points outside the preset's ranges that `--contiguous` accepts if nothing fits exactly |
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
