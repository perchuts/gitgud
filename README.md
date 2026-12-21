# gitgud

A command-line practice companion for [Codeforces](https://codeforces.com). You tell it what
you want to practice, and it gives you one unsolved problem at a time, keeping it until you get
Accepted. Along the way it records how each attempt went, so you can look back on your practice
and see what to work on.

Here is one problem from start to finish:

```console
$ gitgud
2023 | 1858D
Trees and Segments
Codeforces Round 893 (Div. 2)
https://codeforces.com/contest/1858/problem/D

Unsolved problems matching your filters: 206

$ gitgud note "maybe a greedy works" 40
Note 1 on 1858D at 18m (40% confident).

$ gitgud note "a small brute force breaks the greedy"
Note 2 on 1858D at 26m.

$ gitgud note "prefix and suffix DP, then combine" 75
Note 3 on 1858D at 34m (75% confident).

# ...one wrong answer, then Accepted on Codeforces...

$ gitgud done 55m hard
Solved 1858D after 58m 0s open (including breaks). Nice!
Recorded 55m 0s of work and felt hard on 1858D (Trees and Segments, solved).

Postmortem for 1858D (Trees and Segments, solved). Press Enter to skip a question.
  1. [18m, 40%] maybe a greedy works
  2. [26m] a small brute force breaks the greedy
  3. [34m, 75%] prefix and suffix DP, then combine
Which note first contained the core idea of your solution? (number, Enter to skip) 3
Which conjectures were correct or incorrect? (e.g. 1- 3+, Enter to skip) 1- 3+
What could you have noticed or asked yourself earlier? (Enter to skip) check the greedy on small cases before trusting it
Postmortem saved; `gitgud notes` shows it.

$ gitgud
2024 | 1951D
Buying Jewels
Codeforces Global Round 25
https://codeforces.com/contest/1951/problem/D

Unsolved problems matching your filters: 205
```

The notes and the postmortem are optional. Without them, practice is just `gitgud`, solve,
`gitgud done`. Nothing above gives the problem away: ratings, tags and solve counts stay hidden
unless you ask for them.

## What it does

- **Picks problems for you**: unsolved problems in your rating range, years and divisions. A
  problem shared by Div. 1 and Div. 2 counts once, so solving 1694E also rules out 1693C.
- **Keeps you on one problem**: it stays yours until Codeforces shows an Accepted, or until you
  give up or skip it.
- **Records every attempt**: wrong submissions, how long the problem was open, the time you
  actually worked and how it felt. See [Stats](#stats).
- **Learns your weak topics**: with `--smart`, picks lean toward topics where your attempts went
  worse than usual. See [Smart picks](#smart-picks).
- **Keeps practice notes**: write down ideas as you go, then get a report on how early you found
  the idea and how well your confidence matched reality. See [Practice notes](#practice-notes).
- **Grades virtual contests**: rebuilds your score and estimates your performance rating. See
  [Virtual contest reports](#virtual-contest-reports).
- **Builds blind [Codeforces mashups](#native-codeforces-mashups)** for solo or shared practice.
  You confirm creation in the browser. Codeforces runs the contest and gitgud saves a report.

## Getting started

You need Python 3.10+.

```bash
git clone https://github.com/perchuts/gitgud.git
cd gitgud
pip3 install -r requirements.txt
ln -s "$PWD/gitgud.py" ~/.local/bin/gitgud   # optional: run it as `gitgud` from anywhere
```

Python follows the symlink, so the other modules are still found next to the script.

Then save the options you always use in `~/.config/gitgud/config`, written exactly as on the
command line:

```bash
# ~/.config/gitgud/config
--handle your_handle
--min-rating 2000 --max-rating 2200
--divs 2
--notes
```

Now `gitgud` is enough. Options on the command line override the file, e.g.
`gitgud --max-rating 2400`. Any option from the first table in [Options](#options) can go in
the file.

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

Then `gitgud` uses `speed`, and `gitgud --profile challenge` (or `gitgud show --profile
challenge`, etc.) switches to `challenge`. Options on the command line still override both. You keep one current
problem whatever the profile: if it doesn't match the profile you run with, gitgud says so,
and `gitgud skip` swaps it for one that does. `--smart` learns from the rating range you ask
for, so profiles with separate rating ranges don't affect each other's picks. Each problem remembers the profile that picked it: `gitgud stats` and `gitgud notes` show it,
but count all your sessions together, whatever the profile: see [Stats](#stats).

The first run reads your whole submission history, which takes a few seconds per thousand
submissions. Later runs only fetch new submissions, so they're fast.

## Practicing

### The daily loop

```bash
gitgud                  # your current problem, or a new one if you have none
# ...solve it on Codeforces...
gitgud done 40m hard    # how long you actually worked, and how it felt
gitgud                  # the next problem
```

Only plain `gitgud` picks an individual problem, and only `gitgud start PROBLEM` sets one you chose
(see [Choosing a problem yourself](#choosing-a-problem-yourself)). Every other command records
something, prints a report or works on a separate mashup. Your individual session stays independent.

Stuck or not interested?

- `gitgud give-up [TIME]` closes the problem as a give-up, optionally with the time you worked on it.
- `gitgud skip` drops it without counting it as a give-up.

Either way, the next `gitgud` won't suggest that problem again right away.

### Reporting a solve

You can't just declare a problem solved. Every run checks your Codeforces submissions, and the
problem counts as solved at your first Accepted. The run that notices it says so, e.g.
`Solved 1858D after 58m 0s open (including breaks)`.

If you run `gitgud done` after your Accepted, the next plain `gitgud` just gives you a new
problem. If plain `gitgud` is the run that notices the solve instead, in a terminal it finishes
the solve before anything new starts:

```console
$ gitgud --notes
Solved 1858D after 58m 0s open (including breaks). Nice!
Tell gitgud how it went, e.g. `gitgud done 40m hard` (time worked; easy / ok / hard).

Postmortem for 1858D (Trees and Segments, solved). Press Enter to skip a question.
...
Postmortem saved; `gitgud notes` shows it.

Pick a new problem? [Y/n] n
No new problem for now. Run `gitgud` for one, or `gitgud start PROBLEM` to choose one yourself.
```

The postmortem only comes with `--notes`, and `gitgud start` does the same minus the last
question. Enter takes a new problem; `n` leaves you without one, e.g. to go on with the same
contest using `gitgud start`. Outside a terminal (in a script), nothing is asked: the run reports
the solve and picks the next problem.

gitgud can't tell thinking time from a break, and it doesn't know how hard the problem felt.
Tell it with `gitgud done`. Both parts are optional and can come in either order:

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

Want to go on with the contest your last problem came from? Make the next one your current
problem yourself:

```bash
gitgud start 1858E
gitgud start https://codeforces.com/contest/1858/problem/E
```

From then on it works exactly like a problem gitgud picked: the clock starts now, and
`gitgud note`, `gitgud done`, `give-up`, `skip` and the postmortem all apply to it. It may be
outside your filters (that's usually the point), and `gitgud stats` marks it `your choice`.

- `PROBLEM` is written as for `gitgud log` below.
- You can only have one current problem: if you have one, `start` refuses until you solve it or
  drop it with `gitgud give-up` / `gitgud skip`.
- Problems you already solved, and problems you tried in a contest or virtual contest (an upsolve
  can't turn that attempt into a success), can't be started.
- Already solved it without gitgud? Use `gitgud log` instead.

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

| Option | Default | Meaning |
|---|---|---|
| `--min-rating`, `--max-rating` | 2200, 2500 | Problem rating range |
| `--from-year`, `--to-year` | 2022, none | Contest year range |
| `--divs` | `1,2,educational,combined` | Rounds to pick from, e.g. `1` or `1,combined` or `3,4` |
| `--count N` | 1 | Suggest N problems; the first becomes your current one |
| `--smart` | off | Favor weak topics (see below) |
| `--preserve-unseen` | on | Favor rounds you've already touched, falling back to untouched rounds |

`--divs` lists the kinds of round to pick from: `1` to `4` are the plain rounds of that
division, `educational` the Educational rounds and `combined` the rounds open to both Div. 1
and Div. 2 (Div. 1 + Div. 2, Global Rounds, Good Bye, Hello, think-cell). So `--divs 1` gives
only plain Div. 1 rounds, which keeps combined and Educational rounds unspoiled for virtual
contests; `--divs 1,combined` adds the combined ones. Before, `--divs 1` included combined
rounds and `--divs 2` included combined and Educational ones; add those words to keep that.

To see more about a problem, add `--show-details` (rating and number of solvers) or
`--show-topics` (tags).

To save whole rounds for virtual contests, gitgud first tries contests where you already
submitted or encountered another problem. A shared task also counts in its other division
when gitgud can match the copies. This works with `--smart`, `--count` and mashups. If there
aren't enough matches, fresh rounds are still available. Set `--no-preserve-unseen` to turn
the preference off, including in a profile.

### Smart picks

Add `--smart` to the command line or your config file. It keeps all your filters but biases the
random pick toward topics where your attempts went worse than your other attempts at similar
ratings. `gitgud topics` shows what it has learned:

```console
$ gitgud topics
Topic practice priorities (attempted problems only; relative to similar-rated attempts):
  implementation: priority 0.61; 4 observations
  brute force: priority 0.56; 3 observations
  dp: priority 0.56; 3 observations
  ...
```

It learns from your gitgud sessions, the problems you logged, and your solo contests and
virtual contests over the last 180 days (`--training-window DAYS`, `0` = all), with recent
results weighted more.

- Unsolved attempts and give-ups count most.
- Wrong submissions before an AC count a little.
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

With `--notes` in your config file, gitgud also:

- reminds you to write a note once your problem has been open 15 minutes without one
  (`--note-reminder MIN`, `0` = never);
- ends `gitgud done` and `gitgud give-up` with a short postmortem, like the one at the top of
  this page (also asked when plain `gitgud` or `gitgud start` is the run that notices a solve, see [Reporting a solve](#reporting-a-solve)). It lists your notes, then asks three questions. Press Enter to skip any of them:
  1. Which note first contained the core idea of your solution? (Not after a give-up.)
  2. Which conjectures (notes with a confidence) were correct or incorrect? `1- 3+` marks
     note 1 incorrect and note 3 correct. An idea you dropped or never checked can stay ungraded.
  3. What could you have noticed or asked yourself earlier? After a give-up: what was blocking
     your progress?

Run `gitgud done` again to change your answers: Enter keeps an answer, `-` clears it, and `2?`
ungrades note 2. The questions only appear in a terminal. Without `--notes`, nothing else changes.

### The report

```bash
gitgud notes --days 30 > review.md          # Markdown, ready to read or paste into an LLM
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

<details>
<summary>Example report (excerpt)</summary>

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

- Core idea first recorded at 34m.
- Idea to first submission: 13m.
- First submission to AC: 11m.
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

After [getting started](#getting-started) and the one-time setup below, the usual loop is

```bash
gitgud mashup
# Confirm creation, start a virtual participation on Codeforces and compete there.
gitgud mashup report
```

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

The CLI saves your selection before opening a tab. The script reads a versioned Base64url
fragment and removes it from the address bar. It fills the name and duration in minutes, adds
problems one by one and checks each original link and assigned letter under a spoiler cover.
Click **Create mashup on Codeforces** once the count and duration look right. The native
[creation form](https://codeforces.com/blog/entry/10099?locale=en) accepts problems before
creation. The script never edits an existing Gym, shares a contest, handles passwords or submits code.

In Gym, disable manager mode if necessary and use Codeforces' virtual participation or a
scheduled live contest. **Only the native start counts.** Generation and setup take no contest
time. The script tries to cover the problem table on the first matching Gym landing page.
Registration, the contest clock, judging and standings all stay on Codeforces. Avoid opening
the problem list before starting. Browser redirects or other extensions can defeat the cover.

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
picks even if you never submit to it. Shared Div. 1/2 tasks count once. A seed reproduces
the **selection** given the same catalog, filters and exposure history. Generating again
changes that history. Use `gitgud mashup open` to recover exactly the same selection.

For a shared mashup, `--handles` adds people to your configured handle. gitgud checks everyone's
available submission history and local exposure records. It can't see private practice on
someone else's computer. Create the contest **once** and [add it to your Codeforces group](https://codeforces.com/blog/entry/120346?locale=en)
or use native invitations. Each participant can import the same manifest for their own report
and attach the contest they entered. Their API key needs access to that contest.

### Notes, reports and public ACs

```bash
gitgud mashup note B "trying greedy"       # instant, offline
gitgud mashup note C "switching from B"
gitgud mashup report > review.md
gitgud mashup report --offline             # last saved snapshot
gitgud mashup report --refresh             # e.g. after a rejudge
gitgud mashup report --benchmark --id LOCAL_ID
gitgud mashup resubmit                     # links only
gitgud mashup resubmit --open              # open each pair of pages
```

Commands use your latest local mashup. Use `--id LOCAL_ID` from `gitgud mashup --list` for
an older one. On the first report, gitgud matches the unique generated name in your signed
Gym list. If it can't find a unique match, or you renamed the contest, run
`gitgud mashup attach CONTEST_ID` with the number from the Gym URL. This local command needs
no key. It doesn't grant access to private standings.

Reports use the latest timed solo participation, native score and visible solo standings.
The timeline combines timestamped notes and submissions, including failed attempts. It shows
first submissions, first ACs, gaps between solves, attempted problems left unsolved and
untouched letters. These timestamps can't tell how long you spent thinking. Practice, manager
submissions and later upsolves stay out. A live or pending report refreshes next time. A final
one is saved and reused. Review any private notes before sharing the Markdown.
After the clock ends, `report --show-details` adds original links, ratings and solver counts
when known. Use `--show-topics` to include tags. The default report only uses mashup letters.

Once synced, accepted mashup submissions count under their original problems in `gitgud solved`
and contest attempts feed `--smart`. Your active individual problem and session counts are
independent. **Resubmit** checks for missing public ACs after judging finishes, then links
each first accepted Gym submission and the original submission form. Copy and submit the code
yourself. A later public AC counts once, keeping the original mashup solve time and report.

Only `report --benchmark` requests historical data. It compares each problem with official
solo participants whose published **pre-contest** rating was 2300–2499 by default. It shows
the group size, solve fraction, median time to best score among solvers and a distribution of
rejected attempts. The original standings and rating changes share the virtual-contest cache.
Some rounds have no usable data. Round length, task order and competing demands vary widely,
so the comparison gives neither an isolated solve time nor an official performance rating.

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

### Stats

```console
$ gitgud stats
Training stats:
  sessions: 12; solved: 8; given up: 2; replaced: 1; active: 1
  completion rate: 73% of closed sessions
  time to AC you reported (8 of 8 solves): median 47m 30s; average 49m 22s; fastest 25m 0s
  time open until AC: median 51m 30s; average 1h 7m; fastest 25m 0s
  how solves felt (8 of 8 reported): easy 1, ok 3, hard 4
  Time open runs from suggestion to first AC, including breaks; report your actual working time with `gitgud done TIME`.
  Recent sessions:
    1951D: active | 1m 0s open | submissions=0
    1858D: solved | 55m 0s reported (58m 0s open) | submissions=2 | felt hard
    2267E: solved | 50m 0s reported (55m 0s open) | submissions=1 | felt hard
    1783D: given_up | 1h 30m reported (1h 30m open) | submissions=1
    ...
```

- `gitgud stats` covers the problems gitgud gave you. It shows two times: the time you reported
  with `gitgud done`, and the time open, from suggestion to first Accepted **including breaks**,
  which is always measured.
- `gitgud solved` counts every problem you've solved on Codeforces, by year, month and rating.
  Problems shared between divisions are counted once.
- Both take `--days N` to look at the last N days only.
- With [profiles](#profiles), `gitgud stats` adds up every session, so the totals and median
  times mix the profiles: one 1800 and one 2500 problem make a median that fits neither. Each
  recent session shows the profile that picked it (`| profile speed`), and
  `gitgud notes --format csv` has a `profile` column to filter by (it lists the attempts you
  took notes on); the profile is also saved with each session in `solved_cache.json`.
  `--smart` already only learns from your current rating range.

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

- the contest is solo, public, and uses standard CF or ICPC scoring,
- at least 20 rated participants are in the field,
- the virtual has finished and nothing is still being judged.

If you had already submitted to one of the contest's problems before the virtual, the report
says so.

## Reference

### Commands

The command always comes first: `gitgud done 40m --no-progress`, not
`gitgud --no-progress done 40m`. `gitgud COMMAND --help` describes one command.

| Command | Effect |
|---|---|
| `gitgud` | Shows your current problem, or picks a new one if you have none. |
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

### Options

Every command accepts these, so any of them can go in your config file:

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
| `--benchmark-range LOW-HIGH` | 2300–2499 | Pre-contest participant ratings for an explicit mashup benchmark |
| `--show-details` | off | Show ratings and solve counts |
| `--show-topics` | off | Show tags and topic analysis |
| `--notes` | off | Note reminders and postmortems |
| `--note-reminder MIN` | 15 | Remind you to take notes after MIN minutes (`0` = never) |
| `--no-progress` | off | Hide the `[gitgud] ...` progress messages |
| `--refresh-catalog` | off | Re-download the problem list now (normally refreshed daily) |
| `--refresh-solved-cache` | off | Re-read your full submission history (e.g. after rejudges) |

These only work with the commands listed, so they can't go in the config file:

| Option | Commands | Meaning |
|---|---|---|
| `--days N` | `stats`, `solved`, `notes` | Only the last N days (default: all) |
| `--format markdown\|csv` | `notes` | Report format (default: Markdown) |
| `--max-break MIN` | `notes` | Leave solves whose time open exceeds the reported time by more than MIN minutes out of the timing statistics (default: 5) |
| `--limit N` | `vc` | Recent virtual contests to analyze (default: 5) |
| `--list` | `vc`, `mashup` | List saved reports or mashups |
| `--handles H1,H2`, `--no-open` | `mashup` | Include other handles when generating, or skip the browser launch |
| `--id LOCAL_ID` | `mashup` actions | Select an older local mashup |
| `--refresh` | `mashup status`, `report`, `resubmit` | Refresh the native results |
| `--offline`, `--benchmark` | `mashup report` | Read the saved snapshot or request historical comparisons |
| `--open` | `mashup resubmit` | Open the accepted sources and original submission forms |

Older versions used flags for everything (`--give-up`, `--training-stats`, `--spent`, ...).
Those now fail with a message naming the command that replaced them.

### Your data

- **Caches** live in `~/.cache/gitgud/`. Deleting them also removes individual practice sessions.
  - `catalog_cache.json`: all problems and contests, refreshed every 24 hours.
  - `solved_cache.json`: your submissions, current problem and practice sessions. Only new
    submissions are fetched on each run.
  - `contest_analysis/`: standings for virtual contest reports, which never change once a
    contest is over.
- **Practice notes** live in `~/.local/share/gitgud/notes.json`, apart from the caches: they're
  your own words and can't be downloaded again, so deleting `~/.cache/gitgud/` keeps them.
- **Mashups** live alongside notes in `mashups.json` under `$XDG_DATA_HOME/gitgud/`
  (default `~/.local/share/gitgud/`). This file includes source problems, generation settings,
  participants, native IDs and reports. Keep it private and back it up with `notes.json`.

### How it works

- **Data** comes from the [Codeforces API](https://codeforces.com/apiHelp). Public practice works
  without credentials. Only private mashup results and discovery use signed requests. API
  requests are spaced at least 2 seconds apart.
- **Shared Div. 1/Div. 2 problems** are matched by identical title in rounds with the same
  start time and the same name apart from the division label.

## Tests

```bash
python3 -m unittest
```

The tests use mocked API responses and temporary caches. They need no network access.

For the optional browser fixture tests, use Node, Chrome and a development-only installation
of `playwright-core`. They intercept every page request. Normal use needs none of these tools.

```bash
test_dir=$(mktemp -d)
npm install --prefix "$test_dir" playwright-core
NODE_PATH="$test_dir/node_modules" CHROME=/usr/bin/google-chrome node --test userscripts/test-mashup.cjs
```

The fixture models the [desktop editor](https://codeforces.com/blog/entry/120346?locale=en)
and its [native controls](https://github.com/7oSkaaa/Codeforces-Sheet-Generator/blob/e4b6edb2e7f70d7f3ebf924a685ae454c885f8e8/Sheet_Generator.py).
It can't verify current authenticated markup, row links, the creation redirect or private API
access. To check those with an eligible account, use a disposable practice selection.
Run `gitgud mashup`, confirm that the cover shows three verified problems and 105 minutes,
reload before confirming and check that no duplicate rows appear. For an independent check,
use `gitgud mashup manual` and compare the links and letters in the editor (this reveals them).
Confirm creation only when ready. Check the Gym ID, native duration and order, start a virtual
participation, and compare `gitgud mashup report` with the final standings and submission times.

## License

[MIT](LICENSE)
