# gitgud

A command-line training buddy for [Codeforces](https://codeforces.com). It picks
a problem you haven't solved yet and keeps it as your **active problem** until you
solve it. Along the way it tracks how your practice goes.

- **Never repeats a solved problem**, even when you solved the other division's copy
  (solving 1694E also rules out 1693C).
- **No spoilers by default**: ratings, solve counts and tags stay hidden unless you ask for them.
- **Practice log**: how long each problem took you, how hard it felt, give-ups, and topics you struggle with.
- **Smart mode**: optionally favors topics where you've done worse than usual.
- **Virtual contest reports**: rebuilds your score and estimates your performance rating.

```
$ gitgud --handle your_handle
2023 | 1858D
Trees and Segments
Codeforces Round 893 (Div. 2)
https://codeforces.com/contest/1858/problem/D

Unsolved problems matching your filters: 238
```

## Install

You need Python 3.10+.

```bash
git clone https://github.com/perchuts/gitgud.git
cd gitgud
pip3 install -r requirements.txt
```

To run it as `gitgud` from any directory, symlink the script into a folder on your `PATH`:

```bash
ln -s "$PWD/gitgud.py" ~/.local/bin/gitgud
```

Python follows the symlink, so the other modules are still found next to the script.

The first run reads your whole submission history, which takes a few seconds per
thousand submissions. After that, runs are fast, because only new submissions are fetched.

## Daily workflow

```bash
gitgud                  # your current problem, or a new one if you have none
# ...solve it on Codeforces...
gitgud done 40m hard    # report it: time you actually worked, how it felt
gitgud                  # the next problem
```

Only plain `gitgud` ever gives you a problem. Every other command records something or
prints a report, so you can always run them without a new problem showing up.

| Command | Effect |
|---|---|
| `gitgud` | Shows your current problem, or picks a new one if you have none. |
| `gitgud done [TIME] [FEEL]` | Reports on the problem you solved (see below). |
| `gitgud give-up [TIME]` | Closes the current problem as a give-up, optionally with the time you worked on it. |
| `gitgud skip` | Drops the current problem without counting it as a give-up. |
| `gitgud log PROBLEM [TIME] [FEEL]` | Adds a problem you solved outside gitgud (see below). |
| `gitgud show` | Shows the current problem without ever picking one. |
| `gitgud stats` / `solved` / `topics` / `vc` | Reports, see [Stats](#stats) and [Virtual contest reports](#virtual-contest-reports). |

After a give-up or skip, the next `gitgud` won't suggest that problem again right away.

### Reporting a solve

You can't just declare a problem solved: every run checks your Codeforces submissions,
and the problem counts as solved at your first Accepted. When a run notices that, it says
so, e.g. `Solved 1858D after 2h 10m open (including breaks)`.

gitgud can't tell thinking time from a break, and it doesn't know how hard the problem
felt. Tell it with `gitgud done`, both parts optional and in either order:

```bash
gitgud done 1h30m hard   # time you actually worked, and how it felt
gitgud done easy         # just the feeling
gitgud give-up 2h        # give up, recording 2h of work
```

- `TIME` is `45m`, `2h`, `1h30m`, `1d`, or a bare number of minutes (`90`). It can't be
  longer than the time since the problem was suggested.
- `FEEL` is `easy`, `ok` or `hard`.
- If you have no Accepted yet, `done` says so and records nothing.
- Otherwise it applies to your latest solved or given-up problem, so you can report later.
  Reporting again overwrites what you reported before.

### Logging a problem you solved on your own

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

## Save your defaults

Put the flags you always use in `~/.config/gitgud/config`, written exactly as on the
command line:

```bash
# ~/.config/gitgud/config
--handle your_handle
--min-rating 2000 --max-rating 2200
--divs 2
```

After that, `gitgud` is enough. Options on the command line override the
file, e.g. `gitgud --max-rating 2400`. Every command accepts the options below, so any of
them can go in the file. Command-specific ones (like `--days`) can't.

The command always comes first: `gitgud done 40m --no-progress`, not `gitgud --no-progress done 40m`.

## Choosing problems

| Option | Default | Meaning |
|---|---|---|
| `--min-rating`, `--max-rating` | 2200, 2500 | Problem rating range |
| `--from-year`, `--to-year` | 2022, none | Contest year range |
| `--divs` | `1,2` | Divisions, e.g. `2` or `1,2` or `3,4` |
| `--count N` | 1 | Suggest N problems; the first becomes active |
| `--smart` | off | Favor weak topics (see below) |
| `--seed N` | random | Reproducible picks |

Combined rounds (Div. 1 + Div. 2, Global Rounds, Good Bye, Hello) count as both
Div. 1 and Div. 2. Educational rounds count as Div. 2.

To reveal more about the suggested problems:

- `--show-details` shows the rating and the number of people who solved it.
- `--show-topics` shows the problem's tags.

## Smart picks

```bash
gitgud --smart
gitgud topics      # see what it learned
```

`--smart` keeps all your filters but biases the random pick toward topics where your
attempts went worse than your other attempts at similar ratings. It learns from your
gitgud sessions, problems you logged with `gitgud log`, and your solo contests and virtual contests over the last 180 days
(`--training-window DAYS`, `0` = all), with recent results weighted more.
Unsolved attempts and give-ups count most. Some things count a little:

- wrong submissions before an AC,
- slow solves (the time you reported with `gitgud done` counts more the closer it gets to 3 hours),
- solves you reported as `hard`. Solves you reported as `easy` count in the topic's favor.

Solves you didn't report count as average for their rating, so skipping `gitgud done` is harmless.
Every problem keeps some chance of being picked, and problems suggested in the last
14 days are less likely to come up again.

## Stats

```bash
gitgud stats              # your gitgud sessions
gitgud solved             # all your solves by year, month, rating
gitgud solved --days 30   # only the last 30 days (works for stats too)
```

- `gitgud stats` covers problems gitgud gave you: solved, given up and skipped counts,
  completion rate, how your solves felt, and two times: the time you reported with
  `gitgud done` (and how many solves have one), and the time open: from suggestion to
  first Accepted, **including breaks**, which is always measured.
- `gitgud solved` counts every problem you've solved on Codeforces. Problems shared between
  divisions are counted once.

## Virtual contest reports

Do a virtual contest on Codeforces as usual, then:

```bash
gitgud vc 1975     # your latest virtual in contest 1975
gitgud vc          # your last 5 virtuals (--limit N)
gitgud vc --list   # list saved reports
```

A report shows which problems you solved and when, how many submissions each took,
and which problem to review. It also gives an **estimated performance rating**, compared
with your current rating and your last three rated contests.

The estimate rebuilds your score from your submissions during the virtual. Upsolves
afterwards don't count. It then ranks you among the official participants and inverts
the Elo expected-rank formula. This is an approximation, not Codeforces' official
performance. It is only shown when the result can be trusted:

- the contest is solo, public, and uses standard CF or ICPC scoring,
- at least 20 rated participants are in the field,
- the virtual has finished and nothing is still being judged.

If you had already submitted to one of the contest's problems before the virtual,
the report says so.

## All options

Run `gitgud --help` for the commands and options, and `gitgud COMMAND --help` for one
command. The rest are:

| Option | Meaning |
|---|---|
| `--refresh-catalog` | Re-download the problem list now (normally refreshed daily) |
| `--refresh-solved-cache` | Re-read your full submission history (e.g. after rejudges) |
| `--no-progress` | Hide the `[gitgud] ...` progress messages |

Older versions used flags for everything (`--give-up`, `--training-stats`, `--spent`, ...).
Those now fail with a message naming the command that replaced them.

## How it works

- **Data** comes from the public [Codeforces API](https://codeforces.com/apiHelp).
  You don't need a login or an API key. Requests are spaced 2 seconds apart, as the API requires.
- **Caches** live in `~/.cache/gitgud/`:
  - `catalog_cache.json`: all problems and contests, refreshed every 24 hours.
  - `solved_cache.json`: your submissions, active problem, and practice sessions.
    Only new submissions are fetched on each run.
  - `contest_analysis/`: standings for virtual contest reports, which never change once a contest is over.

  Delete the folder to start from scratch.
- **Shared Div. 1/Div. 2 problems** are matched by identical title in rounds with the
  same start time and the same name apart from the division label.

## Tests

```bash
python3 -m unittest
```

The tests use mocked API responses and temporary caches. They need no network access.

## License

[MIT](LICENSE)
