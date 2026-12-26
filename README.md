# gitgud

gitgud is a command-line practice companion for [Codeforces](https://codeforces.com).
Run `gitgud` to get one unsolved problem. Solve it on Codeforces, then run `gitgud done`
to review your attempt. Ratings, tags and solver counts stay hidden by default.

## Quick guide

| I want to… | Start here |
|---|---|
| [Set up gitgud](#getting-started) or change [profiles](#profiles) | `gitgud config` |
| [Practice one problem](#practicing) or [focus on weak topics](#smart-picks) | `gitgud` or `gitgud --smart` |
| [Record an idea](#practice-notes) and review it later | `gitgud note "try sorting"` then `gitgud notes` |
| [Practice a blind contest](#native-codeforces-mashups) | [Install the userscript](#one-time-browser-setup), then run `gitgud mashup` |
| [Review a mashup](#optional-api-setup-for-results) | Set up your API key, then run `gitgud mashup report` |
| [Check progress](#stats) or [review a virtual contest](#virtual-contest-reports) | `gitgud stats` or `gitgud vc` |
| [Use gitgud with external AI agents](#ai-agents-and-coaching) | `gitgud skill install` then ask your agent to review your training |

[Commands](#commands) · [Options](#options) · [Mashup troubleshooting](#recovery-and-troubleshooting) · [Your data](#your-data)

## Getting started

Install with Python 3.10+.

```bash
git clone https://github.com/perchuts/gitgud.git
cd gitgud
python3 -m pip install -r requirements.txt
mkdir -p ~/.local/bin
ln -s "$PWD/gitgud.py" ~/.local/bin/gitgud
```

Make sure `~/.local/bin` is on your `PATH`, or use `python3 gitgud.py` from the checkout.

```bash
gitgud config           # edit defaults and profiles
gitgud config --show    # print the file
gitgud config --path    # print its location
```

**Only `--handle` is required for individual practice.** Save your defaults as command-line
options, one or more per line. For example, to practice Div. 2 with notes enabled,
save the following in `gitgud config`.

```bash
# ~/.config/gitgud/config
--handle your_handle
--min-rating 2000 --max-rating 2200
--divs 2
--notes
```

Run `gitgud` for your first problem. The first sync reads your submission history and can
take a few seconds per thousand submissions. Later runs fetch only new submissions.

`gitgud config` works offline even if the file is missing or invalid. It opens
`~/.config/gitgud/config` (or `$XDG_CONFIG_HOME/gitgud/config`) using `$VISUAL`, then
`$EDITOR`, then the system `editor` command or `vi`. See [Options](#options) for all defaults.

### Profiles

If you train in more than one way, give each setup a `[name]` section in the same file. The
options at the top always apply; a section's options are added (and win) only when you pick
it with `--profile name`:

```bash
# ~/.config/gitgud/config
--handle your_handle
--notes
--profile speed          # the profile used when you don't pass --profile

[speed]                  # light training: solving medium problems faster
--min-rating 1800 --max-rating 2200
--divs 1,2,educational

[challenge]              # deeper training: hard problems from plain Div. 1 rounds only
--min-rating 2300 --max-rating 2500
--divs 1
```

Here, `gitgud` uses `speed`. Run `gitgud --profile challenge` to switch for one run.
Command-line options override the selected profile, which overrides the general defaults.

Profiles share one current problem. If a pick falls outside your new filters, gitgud
warns you and keeps it. Use `gitgud skip` and run again to pick a replacement.

## Practicing

### The daily loop

```bash
gitgud                  # your current problem, or a new one if you have none
# ...solve it on Codeforces...
gitgud done 40m hard    # how long you actually worked, and how it felt
gitgud                  # the next problem
```

Only plain `gitgud` picks an individual problem, and only `gitgud start PROBLEM` sets one you chose
(see [Choosing a problem yourself](#choosing-a-problem-yourself)). Your individual session stays independent.

Stuck or not interested?

- `gitgud give-up [TIME]` closes the problem as a give-up, optionally with the time you worked on it.
- `gitgud skip` drops it without counting it as a give-up.

Either way, the next `gitgud` won't suggest that problem again right away.

### Reporting a solve

gitgud checks your submissions and records the first solo Accepted (AC).
**Time open** includes breaks. Use `gitgud done` to record how long you actually worked
and how hard it felt. Both are optional and can come in either order.

If plain `gitgud` detects the solve, it asks whether to pick another problem.
Press Enter to continue or `n` to stop. Outside a terminal it picks automatically.
With `--notes` you can also [review your notes](#postmortems) before moving on.

```bash
gitgud done 1h30m hard   # time you actually worked, and how it felt
gitgud done easy         # just the feeling
gitgud give-up 2h        # give up, recording 2h of work
```

- `TIME` is `45m`, `2h`, `1h30m`, `1d`, or a bare number of minutes (`90`). It can't be longer
  than the time since the problem was suggested.
- `FEEL` is `easy`, `ok` or `hard`.
- It applies to your latest solved or given-up problem, so you can report later (or again), even
  after gitgud has given you the next problem. Reporting again overwrites what you reported before.
- Once you have submitted to your current problem, `done` is about that one: until it has an
  Accepted, `done` says so and records nothing.

### Choosing a problem yourself

```bash
gitgud start 1858E
gitgud start https://codeforces.com/contest/1858/problem/E
```

`start` begins a timed session for a problem of your choice, even outside your filters.
The usual notes and reporting commands apply. Stats mark it `your choice`.

Finish or drop any current problem first. You can't start a problem you've solved or
attempted in a live or virtual contest. For a past practice solve, see `gitgud log` below.

### Problems you solved on your own

Solved something gitgud didn't give you? Log it so `--smart` learns from it too:

```bash
gitgud log 1858D 1h hard                                   # time worked and feeling, both optional
gitgud log https://codeforces.com/contest/1858/problem/D easy
```

- `PROBLEM` is `1858D`, `1858 D`, `1858/D` or the problem's URL. `TIME` and `FEEL` work as for `done`.
- You need a solo Accepted on it; wrong submissions before it count like in a gitgud session.
  There is no time open (nothing was suggested), so `TIME` has no upper limit.
- Logging the same problem again overwrites what you reported.
- Problems gitgud gave you (use `gitgud done`) and problems you tried in a contest or
  virtual contest (`--smart` already counts those) can't be logged.
- Logged solves feed `--smart` and appear in `gitgud stats` as `logged`, but stay out of
  the session counts, times and completion rate.

### Choosing problems

```bash
gitgud --min-rating 1800 --max-rating 2100 --from-year 2023
gitgud --divs 1,combined --count 3   # the first pick becomes your current problem
```

Use `--divs 1` through `4` for plain divisions. Add `educational` for Educational rounds or
`combined` for rounds open to both divisions, including Global Rounds and Div. 1 + 2.
See [Options](#options) for defaults.

To see more about a problem, add `--show-details` (rating and number of solvers) or
`--show-topics` (tags).

To save whole rounds for virtual contests, gitgud first tries contests where you already
submitted or encountered another problem. A shared task also counts in its other division
when gitgud can match the copies. This works with `--smart`, `--count` and mashups. If there
aren't enough matches, fresh rounds are still available. Set `--no-preserve-unseen` to turn
the preference off, including in a profile.

### Smart picks

`--smart` keeps your filters and favors topics where you struggled relative to other
attempts at similar ratings. Run `gitgud topics` to see the priorities.

It learns from your gitgud sessions, the problems you logged, and your solo contests and
virtual contests over the last 180 days (`--training-window DAYS`, `0` = all), with recent
results weighted more.

- Unsolved attempts and give-ups count most.
- Wrong submissions before an AC count a little. So does a skipped problem you had submitted to; other
  skips don't count.
- So do slow solves: the time you reported with `gitgud done` counts more the closer it gets to 3 hours.
- Solves you reported as `hard` count against the topic, and `easy` ones in its favor.

Solves you didn't report count as average for their rating, so skipping `gitgud done` is
harmless. Every problem keeps some chance of being picked, and problems suggested in the last
14 days are less likely to come up again.

## Practice notes

Writing down your thinking while you solve lets you look back at more than the verdicts: when
the right idea first showed up, which guesses you trusted too much, and what kept you stuck.

```bash
gitgud note "maybe greedy by increasing deadline" 60   # a thought, and how sure you are (0-100)
gitgud note "found a counterexample for n=4"           # the confidence is optional
gitgud note                                            # asks for both
```

- A note goes to your current problem with the time since it was suggested, breaks included.
  You never type a time.
- Write anything: ideas, obstacles, counterexamples, questions, changes of direction. There are
  no categories. Put the note in quotes so the shell leaves it alone.
- `gitgud note` doesn't contact Codeforces, so it's instant and works offline.

### Postmortems

Enable `--notes` for a reminder after 15 minutes without a note (`--note-reminder MIN`,
`0` to disable) and a short review in the terminal. The review appears when you run
`gitgud done` or `gitgud give-up`, or when `gitgud` or `gitgud start` detects a solve.

1. After a solve, identify the first note with the core idea.
2. Grade conjectures with confidence scores. For example, `1- 3+` marks note 1 wrong
   and note 3 correct. Leave unchecked ideas ungraded.
3. Record a lesson or what blocked you.

Press Enter to skip. Run `gitgud done` again to revise your answers. Enter keeps an
answer, `-` clears it and `2?` removes the grade from note 2.

### The report

```bash
gitgud notes                                # read it in the terminal
gitgud notes --days 30 > review.md          # Markdown, ready to keep or paste into an LLM
gitgud notes --format csv > notes.csv       # one row per attempt, the timeline as JSON
gitgud notes --show-details --show-topics   # include ratings and tags
```

The report starts with a summary of all your attempts with notes:

- how often your first submission was accepted;
- your confidence calibration: for each confidence range, how many graded conjectures you
  have, your average confidence, and how many were right;
- the median minutes to the core idea, the first submission and the AC (by rating with
  `--show-details`).

Then it lists every attempt, oldest first, with a timeline of your notes and submissions.
Like every [report](#looking-back), it is laid out for the terminal when you run it there and
printed as Markdown when redirected or piped.

<details>
<summary>Example attempt in the terminal</summary>

```text
1858D — Trees and Segments
  Suggested  2026-12-13 08:20 UTC
  Result     AC, 1 wrong submission
  Time       58m open (including breaks), 55m reported, about 3m away
  Felt       hard

  Minute  Event       Graded     Thought
      18  Note (40%)  incorrect  maybe a greedy works
      26  Note                   a small brute force breaks the greedy
      34  Note (75%)  correct    prefix and suffix DP, then combine (core idea)
      47  WA                     first submission
      58  AC                     accepted

  Core idea               first recorded at 34m, 13m before the first submission
  First submission to AC  11m
  Lesson                  check the greedy on small cases before trusting it
```

</details>

<details>
<summary>Example Markdown report (excerpt)</summary>

```markdown
### Confidence calibration

14 graded conjectures, of 14 notes with a confidence (ungraded notes are left out).

| Confidence | Graded | Average confidence | Correct |
|---|---|---|---|
| <50 | 2 | 35% | 0% |
| 50-69 | 5 | 58% | 60% |
| 70-89 | 6 | 78% | 83% |
| 90-100 | 1 | 90% | 100% |

### Timing

Medians, in minutes from the suggestion. Only solves whose time open is within 5m of the working time reported with `gitgud done TIME` count, since longer breaks can't be placed on the timeline.

- Solves counted: 5 of 7 (excluded: 0 without a reported time, 2 with longer breaks)

| Rating | Solves | Core idea | First submission | AC | Idea to first submission |
|---|---|---|---|---|---|
| all | 5 | 20m (n=5) | 40m (n=5) | 40m (n=5) | 19m (n=5) |

...

### 1858D — Trees and Segments

- Link: https://codeforces.com/contest/1858/problem/D
- Suggested: 2026-12-13 08:20 UTC
- Result: AC, 1 wrong submission
- Time: 58m open (including breaks), 55m reported, about 3m away
- Felt: hard

#### Timeline

| Minute | Confidence | Verdict | Thought |
|---|---|---|---|
| 18 | 40% | Incorrect | maybe a greedy works |
| 26 | — | — | a small brute force breaks the greedy |
| 34 | 75% | Correct | prefix and suffix DP, then combine (core idea) |
| 47 | — | WA | First submission |
| 58 | — | AC | Accepted |

- Core idea: first recorded at 34m, 13m before the first submission
- First submission to AC: 11m
- Lesson: check the greedy on small cases before trusting it
```

</details>

Minutes count from the suggestion and include breaks. gitgud doesn't guess where your breaks
were. The timing statistics only use solves whose time open is within 5 minutes of the time you
reported with `gitgud done TIME` (`--max-break MIN`), and say how many they left out. Every
attempt still appears in the list.

`gitgud notes` works offline too, so it shows your submissions as of your last other gitgud
command. Notes don't affect `--smart`.

## Native Codeforces mashups

gitgud picks unseen problems and opens the native Codeforces editor. The default
`trio` contest has three problems and lasts 105 minutes. Codeforces handles the
timer, judging and standings. Your individual practice session stays separate.

After [browser setup](#one-time-browser-setup), run `gitgud mashup`. Confirm creation
in the browser and start a timed participation. Afterward, run `gitgud mashup report`
with [API access](#optional-api-setup-for-results).

### One-time browser setup

1. Install [Tampermonkey](https://www.tampermonkey.net/) in the browser gitgud opens. On Chrome,
   enable [Allow User Scripts](https://www.tampermonkey.net/faq.php?ext=dhdg&q=Q209) for Tampermonkey.
2. [Install gitgud-mashup.user.js](https://raw.githubusercontent.com/perchuts/gitgud/main/userscripts/gitgud-mashup.user.js)
   and confirm in Tampermonkey. For a local checkout or a change that hasn't reached `main`,
   choose **Create a new script**, replace the template with the entire
   [local userscript](userscripts/gitgud-mashup.user.js) and save it.
3. Sign in to Codeforces in that browser and check that your account can open the desktop
   [Create Mashup Contest](https://codeforces.com/mashup/new) page under **Gym → Mashups**.
   The **Import gitgud mashup** button on a blank form confirms the userscript is active.

gitgud saves the selection before opening the browser. Behind a spoiler cover, the
userscript fills the name and duration and verifies each problem and letter.
Check the count and duration, then click **Create mashup on Codeforces**.

The userscript then turns off manager mode in the new contest and opens its virtual
participation page, still under the cover. Choose the start there, or join a scheduled
contest. **Only the Codeforces start counts.** If Codeforces doesn't leave manager mode, you
stay on the Gym page with the problems covered: turn it off and start from there. Avoid the
problem list until then, since redirects or extensions can interrupt the cover. The script
never registers you, edits existing contests, shares them, handles passwords or submits
solutions.

### Optional API setup for results

Generation, recovery and notes need no API key. Codeforces
[requires signed requests for Gym and mashup standings](https://codeforces.com/apiHelp/methods?locale=en#contest.standings).
For automatic attachment, reports and resubmission assistance, create a key at
[Codeforces API settings](https://codeforces.com/settings/api) on an account that can view the contest.
Save it **outside the checkout**, next to your config in
`~/.config/gitgud/codeforces.json` (or under `$XDG_CONFIG_HOME/gitgud/`).

```json
{"key": "YOUR_API_KEY", "secret": "YOUR_API_SECRET"}
```

Keep the file private, e.g. `chmod 600 ~/.config/gitgud/codeforces.json`. Alternatively set
both `GITGUD_CF_KEY` and `GITGUD_CF_SECRET` in the CLI environment. These values stay out of
the userscript, manifest and reports. gitgud [signs](https://codeforces.com/apiHelp/?locale=en)
only the private contest requests. It never requests submission sources.

### Choosing a contest

```bash
gitgud mashup --preset trio                # default, 3 problems in 105 minutes
gitgud mashup --preset four                # 4 problems in 150 minutes
gitgud mashup --preset four --duration 120
gitgud mashup --seed 83172 --from-year 2023 --divs 1,combined,2
gitgud mashup --handles perchuts,handle2,handle3
gitgud mashup --list
gitgud mashup status                       # local, no API call
gitgud mashup status --refresh             # look for native results
```

Both presets use overlapping bands in letter order. A later problem can be easier. Your
year and division filters still apply, starting in 2022 by default. The preset supplies its
own bands independently of individual practice's `--min-rating`, `--max-rating`, `--count`
and `--smart`. Picks favor Div. 1 and combined rounds, different sources and varied topics.

<details>
<summary>Show the preset bands and how to define your own</summary>

| Preset | A | B | C | D |
|---|---|---|---|---|
| trio | 1400–1700 | 1700–2100 | 1800–2200 | |
| four | 1400–1700 | 1700–2100 | 1900–2200 | 2100–2400 |

Existing profiles that explicitly select `short` or `full` keep their original settings.

In your [config or a profile](#profiles), define a preset with its name, duration in minutes
and one inclusive interval per letter, up to 26. Later definitions of the same name win.

```bash
[sprint]
--define-preset sprint:75:1600-1900,1800-2200,2000-2400
--preset sprint
--from-year 2023 --divs 1,combined,2
--preserve-unseen
--benchmark-range 2300-2499
```

Run `gitgud mashup --profile sprint`. An explicit `--duration` overrides the preset.

</details>

gitgud excludes every known submission, even a wrong or pending one, plus recorded practice
sessions, suggestions and earlier mashups. A reserved problem stays out of later automatic
picks even if you never submit to it. Shared Div. 1/2 tasks count once, and so do the easy and hard
versions of a task: a mashup never has both, or one whose other version you have seen. A seed reproduces
the **selection** given the same catalog, filters and exposure history. Generating again
changes that history. Use `gitgud mashup open` to recover exactly the same selection.

For a shared mashup, `--handles` adds people to your configured handle. gitgud checks everyone's
available submission history and local exposure records. It can't see private practice on
someone else's computer. Create the contest **once** and [add it to your Codeforces group](https://codeforces.com/blog/entry/120346?locale=en)
or use native invitations. If that needs manager mode, turn it back on from the contest's Gym page.
Each participant can import the same manifest for their own report and attach the contest they
entered. Their API key needs access to that contest.

### Notes, reports and public ACs

```bash
gitgud mashup note B                       # asks for the note and a confidence; instant, offline
gitgud mashup note B "trying greedy" 60    # or give both; the confidence (0-100) is optional
gitgud mashup note C "switching from B"
gitgud mashup report                       # aligned and wrapped in the terminal
gitgud mashup report > review.md           # Markdown when redirected or piped
gitgud mashup report --format markdown     # Markdown in the terminal too
gitgud mashup report --offline             # last saved snapshot
gitgud mashup report --refresh             # after a rejudge, or to look for upsolves in the Gym
gitgud mashup report --no-benchmark        # without the comparison with the original rounds
gitgud mashup report --id LOCAL_ID         # an older mashup
gitgud mashup report --help                # only the options that change the report
gitgud mashup resubmit                     # links only
gitgud mashup resubmit --open              # open each pair of pages
```

Commands use your latest local mashup. Use `--id LOCAL_ID` from `gitgud mashup --list` for
an older one. On the first report, gitgud matches the unique generated name in your signed
Gym list. If it can't find a unique match, or you renamed the contest, run
`gitgud mashup attach CONTEST_ID` with the number from the Gym URL. This local command needs
no key. It doesn't grant access to private standings.

Reports use the latest timed solo participation, native score and visible solo standings.
The timeline combines timestamped notes, with their confidence, and submissions, including
failed attempts. The table at the top gives each first AC (**AC at**), the time since your previous
AC or the start (**Took**), and rejections with the time from the first one to the AC. If something
stayed unsolved, the report says how long you had left for it. Dates use your local time. These
timestamps can't tell how long you spent thinking.
Practice and manager submissions stay out of the result; work after the end goes to
[Upsolves](#upsolves). A live or pending report refreshes next time. A final one is saved and
reused without asking Codeforces for your results again until you pass `--refresh`. Review any private notes before
sharing the Markdown. The contest counts as finished when the clock ends, or as soon as you have
solved every problem and judging is done: run `gitgud mashup report` right away, without waiting
for the remaining time. Once it is finished, `report --show-details` adds original problem codes
(links in Markdown), ratings and solver counts when known. Use `--show-topics` to include tags.
The default report only uses mashup letters.

In a terminal, the report is a compact layout: aligned columns, notes wrapped to the window
width, no URLs or Markdown syntax, and a few colors for verdicts, notes and upsolves (set
`NO_COLOR` to turn them off). Redirected or piped, it prints Markdown. Choose either explicitly
with `--format terminal` or `--format markdown`.

<details>
<summary>Example terminal report (excerpt)</summary>

```text
Mashup 789123 · finished
Solved 2/4 · penalty 14 · 2026-01-01 09:00, 1:45:00 long

              AC at   Took  Rejected
  A            5:00   5:00  1 (3:00 to fix)
  B        unsolved      —  1 (first at 6:00)
  C           15:00  10:00  0
  D  no submissions      —  0

1:30:00 left for B, D after the last AC.

Timeline
  Elapsed  Problem  Event       Note
     1:00  A        CE
     2:00  A        WA
     3:20  B        Note (60%)  maybe a greedy over the sorted deadlines works,
                                but I worry about ties when two jobs share a
                                deadline and the same penalty
     5:00  A        AC
     6:00  B        TLE
    15:00  C        AC

Upsolves
After the end, so the result above doesn't change.

  Problem  Upsolve              Since start  Since end  Submissions
  B        upsolved (mashup)        2:00:00      15:00  2 (1 rejected)
  D        upsolved (original)        2d 0h     1d 22h  1
```

</details>

Once synced, accepted mashup submissions count under their original problems in `gitgud solved`
and contest attempts feed `--smart`. Your active individual problem and session counts are
independent. **Resubmit** checks for missing public ACs after judging finishes, then links
each first accepted Gym submission (in the contest or an upsolve) and the original submission
form. Copy and submit the code yourself. A later public AC counts once, keeping the original
mashup solve time and report.

Once the mashup is finished, the report compares each problem with official solo participants whose
published **pre-contest** rating was 2300–2499 by default. The comparison goes right under your
result, and the timeline moves to the end of the report. The first time, gitgud downloads the
original rounds, which takes a little longer; after that they are saved, also for `--offline`.
Problems you haven't solved yet stay hidden, since the solve counts hint at how hard they are. They
appear once you upsolve them, or with `--show-details`, as D does here:

```text
           You   Median  Faster  Ahead                            Solved by
  A*      8:00    11:48     78%    79%  █████▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓·  327/341 (96%)
  C      51:29    38:03     26%    72%  ███████▓▓░░░░░··········  47/126 (37%)
  D   unsolved  1:02:27       —      —  ████░░░░░░··············  28/174 (16%)
```

- **You** and **Median** count from the latest earlier AC on any problem, or from the start for the
  first. Both are measured the same way, so a problem late in its round doesn't carry the time of
  everything before it. Another version of the same task isn't a previous AC: solving F2 right
  after F1 doesn't count as a fast F2.
- **Faster** is the share of *solvers* who took longer than you. **Ahead** is the share of
  *everyone* in the range, with those who didn't solve it behind you. Read them together: slower
  than most solvers is still a good result when few solved it. A long row of dots in the bar
  means that **Ahead** comes mostly from people who never submitted: stuck, or only out of time.
- The **bar** is the whole range: `█` as fast as you or faster, `▓` slower, `░` tried and failed,
  `·` never submitted. If you didn't solve the problem, every solver counts as faster.
  Change its color with `--bar-color`, for example
  `--bar-color ff8800` in your config.
- **\*** marks a round nobody in your range entered officially, such as a Div. 2 round for 2300+. It
  uses the closest range below that did. Unrated rounds have no ratings to compare with.
- **Ahead of everyone, by rating** repeats that share for nearby ranges (at least 4 people each).
  For a problem you didn't solve, it shows how many of them did.
- `--show-details` shows the problems you haven't solved and adds the middle half of the solvers' times, first-try solves, average rejections,
  and how many tried and failed or never submitted.

Times include any work on other problems in between, and only entrants who solved the problem have
one. The original standings and rating changes share the virtual-contest cache. Some rounds have
no usable data. Round length, task order and competing demands vary widely, so the comparison
gives neither an isolated solve time nor an official performance rating.

### Upsolves

An upsolve is the first accepted submission after your participation ends on a problem you
left unsolved, either in the Gym (practice, manager mode or a later virtual) or on the original
problem in either division. The report lists upsolves in their own section with the time since
the native start and since the end. A second table shows every submission after the end up to
the upsolve, plus any notes you wrote after the end. The section appears once there is something in it. The score, penalty, results and contest
timeline never change, and the comparison uses only your contest times.

- A final report doesn't check for new submissions. Public upsolves appear after any online gitgud
  command, since every command syncs your submissions. For upsolves in the Gym, run
  `gitgud mashup report --refresh`. `--offline` shows what was last saved.
- Upsolves count in `gitgud solved`, and `gitgud start` refuses them like any solved problem.
  `resubmit` also links an upsolve made in the Gym when the original has no public AC.
- `--smart` keeps your contest attempt: an upsolve never turns a failed problem into a success,
  even one you logged with `gitgud log` before attaching the mashup.

### Recovery and troubleshooting

```bash
gitgud mashup --no-open                    # generate and save without launching a browser
gitgud mashup open                         # reopen the saved selection
gitgud mashup export mashup.json           # local JSON file for the browser or another CLI
gitgud mashup import mashup.json           # save an existing selection without opening it
gitgud mashup manual                       # explicitly reveal original codes in letter order
gitgud mashup attach 123456                # example native Gym ID
```

- If the browser drops the fragment, use **Import gitgud mashup** on a fresh creation page
  and select the exported file. The fragment and JSON contain original codes. Base64url is
  reversible, so keep them private if you want a blind contest.
- If sign-in or a security check interrupts setup, finish it yourself and return to the
  creator. A pending selection survives reloads in the same tab for an hour. **Reload and
  retry** starts from a fresh form after a timeout. **Stop and reveal page** can expose spoilers.
  Check Gym before repeating a creation click.
- If the layout changed or the script cannot verify a row, use `manual`. Enter the exact
  name, minutes and codes in order with the green **+** control, checking the letters before
  creating. If the pool is too small, widen `--divs` or the year range.
- For a missing report, check the handle, API access, local clock and contest ID. A regular
  practice submission doesn't establish a timed participation. Use `--offline` for a saved
  report during an outage.

## Looking back

Reports (`stats`, `solved`, `topics`, `vc`, `notes` and `mashup report`) are laid out for the
terminal when you run them there: aligned columns, text wrapped to the window, no URLs or
Markdown syntax, and a few colors (set `NO_COLOR` to turn them off). Redirected or piped, they
print Markdown, to keep or paste. Choose either with `--format terminal` or `--format markdown`.

### Stats

| Command | What it covers |
|---|---|
| `gitgud stats` | Practice sessions, completion rate, difficulty feedback and solve times |
| `gitgud solved` | All Codeforces solves by year, month and rating, counting shared problems once |

Both accept `--days N`. Stats separate reported work from time open **including breaks**. The
completion rate compares solved and given-up sessions; skips are only listed.

Totals combine [profiles](#profiles). Each recent session shows its profile.
To filter attempts with notes by profile, export `gitgud notes --format csv`.

### Virtual contest reports

Do a virtual contest on Codeforces as usual, then:

```bash
gitgud vc 1975     # your latest virtual in contest 1975
gitgud vc          # your last 5 virtuals (--limit N)
gitgud vc --list   # list saved reports
```

A report shows which problems you solved and when, how many submissions each took, and which
problem to review. It also gives an **estimated performance rating**, compared with your
current rating and your last three rated contests.

The estimate rebuilds your score from your submissions during the virtual. Upsolves afterwards
don't count. It then ranks you among the official participants and inverts the Elo
expected-rank formula. This is an approximation, not Codeforces' official performance. It is
only shown when the result can be trusted:

- the contest is solo, public, and its official results confirm the CF or ICPC scoring gitgud uses
  (failures on the first test are free, as on Codeforces),
- at least 20 rated participants are in the field,
- the virtual has finished and nothing is still being judged.

If you had already submitted to one of the contest's problems before the virtual, the report
says so.

## AI agents and coaching

gitgud acts as a durable, provider-independent source of truth for external AI agents that have
local shell access (Codex CLI, Claude Code, Antigravity, Gemini CLI). It does not call LLMs, store
AI API keys, or run an MCP server. Instead, it provides structured CLI commands and a canonical
portable [Agent Skill](skills/gitgud/SKILL.md).

### Installing the Agent Skill

```bash
gitgud skill install            # symlink into ~/.agents/skills/gitgud and ~/.claude/skills/gitgud
gitgud skill status             # verify links, reload guidance and environment notes
gitgud skill uninstall          # remove only gitgud-managed links/copies
gitgud skill snippet            # print an optional snippet for global AGENTS.md / CLAUDE.md / GEMINI.md
```

- **Minimal non-redundant defaults:** `~/.agents/skills/gitgud` is shared by Codex CLI, Gemini CLI
  and Antigravity; `~/.claude/skills/gitgud` serves Claude Code. Optional client-specific paths
  (`--target antigravity`, `--target gemini`, `--target codex`) and `--copy` fallback are supported.
- **Reloading:** start a new session in Codex/Claude Code/Antigravity, or run `/skills reload` in
  Gemini CLI. If Antigravity does not list a symlinked skill directory, use
  `gitgud skill install --target shared --copy` or add `<repo>/skills` to `~/.gemini/config/skills.json`.
- **Your files are safe:** reinstalling updates a copy that is only older than the repository. A copy you
  edited or added files to is reported as a conflict, and `uninstall` keeps it; `--force` discards your
  edits. `--force` also replaces an unrelated skill in the way when installing, but never when
  uninstalling, and nothing ever deletes the original in this repository. `uninstall --dir DIR` removes
  only the installation in that folder.
- **Local vs. cloud:** local CLI/desktop agents discover installed skills and call `gitgud` directly;
  cloud-hosted ChatGPT/web sessions cannot read `~/.agents/skills/` or execute local `gitgud`.

### Structured context (`gitgud digest`)

```bash
gitgud digest --days 30 --format json                           # compact overview (cached, read-only)
gitgud digest --current --include-statement --include-code      # active problem context
gitgud digest --mashup latest-finished --refresh --format json  # sync read-only & review latest finished mashup
gitgud digest --mashup upsolving --problem D --refresh          # single letter during upsolving
gitgud digest --problem 1817C --format json                     # single problem across history
gitgud digest --session SESSION_ID --format json                # single practice session
gitgud digest --vc 1975 --format json                           # saved virtual contest report
gitgud digest --days 30 --no-coaching --format json             # only the evidence, without earlier coaching
```

`gitgud digest` is strictly read-only (even with `--refresh`, it never closes sessions or picks new
problems), reports data freshness explicitly, distinguishes `latest-generated`, `latest-started`,
`latest-finished` and `upsolving` mashups, and enforces spoiler protection across JSON and Markdown.

- `--mashup SELECTOR --refresh` always syncs the mashup it shows, also a finished one (for new upsolves).
  If that fails, you get the saved results, and `freshness.unavailable` says why and from when they are.
- `freshness.submissions_last_checked` is when gitgud last synced; `newest_submission_at` is when you last submitted.
- Without `--show-topics`, `smart_topics` is `null`: the weak topics can include those of a letter you
  haven't solved yet. `--problem CODE` doesn't say that the problem is an open letter of a mashup.
- `--no-coaching` (any scope and format) leaves out saved coaching reviews and objectives, so that an agent can
  look at your practice before reading what earlier agents made of it. `coaching` is then `null`. Your own notes,
  postmortems, submissions, recorded hints and benchmarks stay.
- `--include-code` and `--include-statement` put the complete code, snapshots and statement in every format.

### Persistent coaching memory (`gitgud coach`)

Coaching reviews and training objectives live in `~/.local/share/gitgud/coaching.json` so any later
conversation or model can inspect prior observations and evaluate agreed objectives:

```bash
gitgud coach                                            # active objectives, due evaluations, recent reviews
gitgud coach history --days 60 --format json            # filter by --days, --theme, --problem, --mashup
gitgud coach objectives --active                        # or --proposed, --due, --all
gitgud coach objective sessions OBJ_ID                  # sessions & mashups since activation
gitgud coach review add --json-stdin                    # save facts vs. interpretations (idempotent)
gitgud coach objective add --json-stdin                 # defaults to proposed; requires --agree to activate
gitgud coach objective update OBJ_ID --status active --agree
gitgud coach objective evaluate OBJ_ID --json-stdin     # append an evaluation and optionally close
gitgud coach patterns                                   # themes across reviews, their hypotheses and evidence
```

- **Being discussed often isn't evidence.** For each theme, `coach patterns` tells apart how many reviews discuss it
  and how many distinct training events those rest on: several reviews of one contest are one event. Under it,
  each hypothesis has its own evidence for, against and inconclusive, and the date of the newest event.
- A hypothesis is `open`, `refuted` (it was wrong), `outdated` (it was right, but you corrected it) or `revised` (the
  review that stated it was revised later). Nothing is deleted, and lists mark revised reviews.
- An agent links a new observation to an earlier hypothesis with optional fields of an interpretation:
  `hypothesis` (`"rev_1234567890ab#1"`, the first interpretation of that review), `supporting_refs`,
  `contradicting_refs`, `inconclusive_refs` and `status`. gitgud never guesses from the wording that two
  hypotheses agree, and reviews without these fields count as *not classified*, not as support.
- An objective counts practice from the moment you agree to it. Reopening a closed one needs `--agree` again
  and starts a new count.
- Sessions live in the cache. If you delete it, an objective measured in sessions may be missing evidence:
  its evaluation is then listed as *unknown* (`is_due: null`, also with `--due`) instead of not due.
- Saved reviews follow the same spoiler rules as everything else: without `--show-details` /
  `--show-topics`, ratings and tags are left out and the original of a mashup letter is shown as "B (mashup
  1a2b3c4d)". Text that describes a problem in other words can't be recognized.

### Hint tracking (`gitgud hint`)

External agents register assistance they provide (levels `1`–`5`, independent categories
`conceptual`, `debugging`, `counterexample`, `implementation`, `proof`, `editorial`, and phases
`solving`, `upsolve`, `post_solve`):

```bash
gitgud hint record --level 1 --type conceptual --text "Check what happens on equal elements."
gitgud hint list --format json
gitgud hint evaluate HINT_ID --helpful                  # or --unhelpful, --too-revealing, --clear
gitgud hint confirm-independent                         # explicitly confirm a solve had no external help
```

Hints appear chronologically in `gitgud notes` and `gitgud mashup report` timelines, stay separate
from conjecture confidence calibration, leave `--smart` unchanged, and classify solves into four
states (`independent`, `no_recorded_assistance`, `assisted`, `unknown`).

- `--problem CODE` (here and in `gitgud code`) means your session on that problem when there is one.
- Without `--phase`, gitgud infers it, and a hint recorded after the AC never counts as help with the solve.
- `confirm-independent` takes the current problem once its AC is synced, else your last solve. It refuses
  anything without an Accepted, or with a recorded hint from before it.

### Statements and solution code (`gitgud statement`, `gitgud code`)

Install [userscripts/gitgud-statement.user.js](userscripts/gitgud-statement.user.js) in Tampermonkey
to capture problem statements (regular Codeforces and blind Gym mashup pages, preserving MathJax
TeX and flagging images or interactive problems without reading sidebar ratings/tags). It is optional:
only hints and debugging need the statement, and pasting it to your agent works, too.

The script shows nothing on the page. **Alt+G** copies the statement to the clipboard, where
`gitgud statement save --clipboard` (or your agent) reads it, and a note confirms it for a moment. If you
prefer files, **Alt+Shift+G** downloads `gitgud-statement-*.json`, and `--statement-inbox ~/Downloads` in
`gitgud config` picks them up by itself.

```bash
gitgud statement show                                   # show cached statement for active problem
gitgud statement save --clipboard                       # after Alt+G; or --file PATH / --stdin
gitgud statement import ~/Downloads                     # ingest downloaded statement JSONs
gitgud code link ~/cp/1817C.cpp                         # associate file & take initial snapshot
gitgud code snapshot --label rejected --submission-id 123456
gitgud code show                                        # current file + snapshots (flags sol.cpp reuse)
```

Snapshots are stored content-addressed under `~/.local/share/gitgud/code_snapshots/` and never claim
verified Codeforces submission contents (`submission_content_verified: false`). With one file for every
problem (`sol.cpp`), gitgud neither shows nor automatically snapshots its contents for a problem it may
no longer belong to: link the file again to say that it does.

An import keeps the best statement: an incomplete or older capture is reported as skipped, and an empty one
is refused. For a mashup letter, statement titles and file names stay hidden until the contest is over and you
pass `--show-details`.

## Reference

### Commands

The command always comes first: `gitgud done 40m --no-progress`, not
`gitgud --no-progress done 40m`. `gitgud COMMAND --help` describes one command.

| Command | Effect |
|---|---|
| `gitgud` | Shows your current problem, or picks a new one if you have none. |
| `gitgud config` | Opens your [defaults and profiles](#getting-started) in your editor. |
| `gitgud done [TIME] [FEEL]` | Reports on the problem you solved, see [Reporting a solve](#reporting-a-solve). |
| `gitgud give-up [TIME]` | Closes the current problem as a give-up, optionally with the time you worked on it. |
| `gitgud skip` | Drops the current problem without counting it as a give-up. |
| `gitgud start PROBLEM` | Makes a problem you choose your current one, see [Choosing a problem yourself](#choosing-a-problem-yourself). |
| `gitgud log PROBLEM [TIME] [FEEL]` | Adds a problem you solved outside gitgud, see [Problems you solved on your own](#problems-you-solved-on-your-own). |
| `gitgud note ["TEXT" [CONFIDENCE]]` | Writes down a thought on the current problem, see [Practice notes](#practice-notes). |
| `gitgud show` | Shows the current problem without ever picking one. |
| `gitgud stats` | Your gitgud sessions, see [Stats](#stats). |
| `gitgud solved` | All your Codeforces solves by year, month and rating. |
| `gitgud topics` | What `--smart` has learned, see [Smart picks](#smart-picks). |
| `gitgud notes` | Your practice notes as a report, see [The report](#the-report). |
| `gitgud vc [CONTEST_ID]` | Virtual contest reports, see [Virtual contest reports](#virtual-contest-reports). |
| `gitgud mashup [ACTION]` | Generate, recover or analyze [native Codeforces mashups](#native-codeforces-mashups). |
| `gitgud digest [options]` | Export spoiler-safe structured training context (Markdown/JSON), see [Structured context](#structured-context-gitgud-digest). |
| `gitgud coach [ACTION]` | Inspect and record longitudinal [coaching reviews and objectives](#persistent-coaching-memory-gitgud-coach). |
| `gitgud hint [ACTION]` | Record, list, evaluate or confirm [assistance received while solving](#hint-tracking-gitgud-hint). |
| `gitgud statement [ACTION]` | Capture, import and inspect [local problem statements](#statements-and-solution-code-gitgud-statement-gitgud-code). |
| `gitgud code [ACTION]` | Link and snapshot [local solution files](#statements-and-solution-code-gitgud-statement-gitgud-code). |
| `gitgud skill [ACTION]` | Install, inspect or uninstall the [portable Agent Skill](#installing-the-agent-skill). |

### Options

Every command except `gitgud config` and `gitgud skill` accepts these options. You can save any of them in your config file.

| Option | Default | Meaning |
|---|---|---|
| `--handle HANDLE` | required | Your Codeforces handle |
| `--profile NAME` | none | Also use the `[NAME]` section of the config file, see [Profiles](#profiles) |
| `--min-rating`, `--max-rating` | 2200, 2500 | Problem rating range |
| `--from-year`, `--to-year` | 2022, none | Contest year range |
| `--divs` | `1,2,educational,combined` | Rounds to pick from: `1`-`4`, `educational`, `combined` |
| `--count N` | 1 | Suggest N problems; the first becomes your current one |
| `--smart` | off | Favor weak topics |
| `--training-window DAYS` | 180 | Days of history `--smart` learns from (`0` = all) |
| `--seed N` | random | Reproducible picks |
| `--preserve-unseen` / `--no-preserve-unseen` | on | Prefer touched contests for practice and mashups |
| `--preset NAME` | trio | Mashup preset (`trio`, `four` or a custom name) |
| `--duration MIN` | preset | Mashup duration in minutes |
| `--define-preset NAME:MIN:LOW-HIGH,...` | none | Define an ordered mashup preset, repeatable |
| `--benchmark-range LOW-HIGH` | 2300–2499 | Pre-contest ratings the mashup report compares you with |
| `--show-details` | off | Show ratings and solve counts |
| `--show-topics` | off | Show tags and topic analysis |
| `--notes` | off | Note reminders and postmortems |
| `--note-reminder MIN` | 15 | Remind you to take notes after MIN minutes (`0` = never) |
| `--bar-color COLOR` | blue | Color of the bars in `solved` and the mashup benchmark: `red`, `green`, `yellow`, `blue`, `magenta`, `cyan`, `white`, `none` or a hex `RRGGBB` like `ff8800` |
| `--no-progress` | off | Hide the `[gitgud] ...` progress messages |
| `--refresh-catalog` | off | Re-download the problem list now (normally refreshed daily) |
| `--refresh-solved-cache` | off | Re-read your full submission history (e.g. after rejudges) |
| `--code-dir DIR` | none | Optional directory containing solution files named like `1817C.cpp` |
| `--code-file PATH` | none | Optional default active solution file (e.g. `~/cp/sol.cpp`); never used for closed sessions |
| `--statement-inbox DIR` | none | Optional directory to auto-ingest `gitgud-statement-*.json` captures (e.g. `~/Downloads`) |

These only work with the commands listed, so they can't go in the config file:

| Option | Commands | Meaning |
|---|---|---|
| `--show`, `--path` | `config` | Print the file contents or its path without opening an editor |
| `--days N` | `stats`, `solved`, `notes` | Only the last N days (default: all) |
| `--format terminal\|markdown` | `stats`, `solved`, `topics`, `vc`, `notes`, `mashup report` | Report layout (default: terminal when printing to one, else Markdown); `notes` also takes `csv` |
| `--max-break MIN` | `notes` | Leave solves whose time open exceeds the reported time by more than MIN minutes out of the timing statistics (default: 5) |
| `--limit N` | `vc` | Recent virtual contests to analyze (default: 5) |
| `--list` | `vc`, `mashup` | List saved reports or mashups |
| `--handles H1,H2`, `--no-open` | `mashup` | Include other handles when generating, or skip the browser launch |
| `--id LOCAL_ID` | `mashup` actions | Select an older local mashup |
| `--refresh` | `mashup status`, `report`, `resubmit` | Refresh the native results, including upsolves in the Gym |
| `--offline`, `--no-benchmark` | `mashup report` | Use only saved data, or leave out the comparison with the original rounds |
| `--open` | `mashup resubmit` | Open the accepted sources and original submission forms |

Older versions used flags for everything (`--give-up`, `--training-stats`, `--spent`, ...).
Those now fail with a message naming the command that replaced them.

### Your data

- **Caches** live in `~/.cache/gitgud/` (or `$XDG_CACHE_HOME/gitgud/`). Deleting them also removes individual practice sessions.
  If `$XDG_CACHE_HOME` is set but has no practice log yet, the one in `~/.cache/gitgud/` is read (older
  versions always used that folder) and saved in the new place from then on.
  - `catalog_cache.json`: all problems and contests, refreshed every 24 hours.
  - `solved_cache.json`: your submissions, current problem and practice sessions. Only new
    submissions are fetched on each run.
  - `contest_analysis/`: standings for virtual contest reports, which never change once a
    contest is over.
  - `statements/`: locally captured problem statements.
- **Durable training data** lives under `$XDG_DATA_HOME/gitgud/` (default `~/.local/share/gitgud/`)
  and survives deleting `~/.cache/gitgud/`:
  - `notes.json`: practice notes, postmortems and mashup notes.
  - `mashups.json`: mashup manifests, source problems, generation settings, native IDs and reports.
  - `coaching.json`: persistent coaching reviews and training objectives.
  - `hints.json`: assistance records, `tracking_since` and independent solve confirmations.
  - `code.json` and `code_snapshots/`: solution file links and content-addressed SHA-256 snapshots.

### How it works

- **Data** comes from the [Codeforces API](https://codeforces.com/apiHelp). Public practice works
  without credentials. Only private mashup results and discovery use signed requests. API
  requests are spaced at least 2 seconds apart.
- **Several terminals** can run gitgud at once: each run saves only what it changed.
- **Shared Div. 1/Div. 2 problems**, and those of mirrors such as Technocup rounds, are matched by
  identical title in contests with the same start time.

## Tests

```bash
python3 -m unittest
node --test userscripts/test-statement.cjs
```

The Python and statement-extractor tests use mocked API responses, temporary directories and
offline fixtures. They need no network access. Contributor/agent conventions live in
[AGENTS.md](AGENTS.md).

For the optional browser fixture tests, use Node, Chrome and a development-only installation
of `playwright-core`. They intercept every page request. Normal use needs none of these tools.

```bash
test_dir=$(mktemp -d)
npm install --prefix "$test_dir" playwright-core
NODE_PATH="$test_dir/node_modules" CHROME=/usr/bin/google-chrome node --test userscripts/test-mashup.cjs
```

The fixture models the [desktop editor](https://codeforces.com/blog/entry/120346?locale=en)
and its [native controls](https://github.com/7oSkaaa/Codeforces-Sheet-Generator/blob/e4b6edb2e7f70d7f3ebf924a685ae454c885f8e8/Sheet_Generator.py).
It can't verify current authenticated markup, row links, the creation redirect, the manager mode
control or private API access. To check those with an eligible account, use a disposable practice
selection.
Run `gitgud mashup`, confirm that the cover shows three verified problems and 105 minutes,
reload before confirming and check that no duplicate rows appear. For an independent check,
use `gitgud mashup manual` and compare the links and letters in the editor (this reveals them).
Confirm creation only when ready. Check that the virtual participation page opens by itself with
manager mode off, then the Gym ID, native duration and order. Start the participation and compare
`gitgud mashup report` with the final standings and submission times.

## License

[MIT](LICENSE)
