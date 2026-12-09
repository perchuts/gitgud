# gitgud

A command-line training buddy for [Codeforces](https://codeforces.com). It picks
a problem you haven't solved yet and keeps it as your **active problem** until you
solve it. Along the way it tracks how your practice goes.

- **Never repeats a solved problem**, even when you solved the other division's copy
  (solving 1694E also rules out 1693C).
- **No spoilers by default**: ratings, solve counts and tags stay hidden unless you ask for them.
- **Practice log**: how long each problem took you, give-ups, and topics you struggle with.
- **Smart mode**: optionally favors topics where you've done worse than usual.
- **Virtual contest reports**: rebuilds your score and estimates your performance rating.

```
$ python3 gitgud.py --handle your_handle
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
python3 gitgud.py --handle your_handle      # get a problem (or see your current one)
# ...solve it on Codeforces...
python3 gitgud.py --handle your_handle      # detects the AC and gives you the next one
```

Your active problem stays put until you get Accepted on it. Two flags change it:

| Command | Effect |
|---|---|
| `--give-up` | Records a give-up and picks a different problem. |
| `--force-new` | Replaces the active problem without counting it as a give-up. |
| `--active-only` | Shows the active problem without changing anything. |
| `--spent DURATION` | Records how long you actually worked on your last solved or given-up problem. |

You don't need to tell gitgud you solved a problem: every run checks your Codeforces
submissions and closes the problem at your first Accepted.

gitgud can't tell thinking time from a break, so if you want your stats to show how hard
problems were for you, report the time you spent after finishing one:

```bash
gitgud --spent 1h30m           # the problem you just solved; then shows the next one as usual
gitgud --give-up --spent 2h    # give up, record 2h on it, get a new problem
```

`DURATION` is `45m`, `2h`, `1h30m`, `1d`, or a bare number of minutes (`90`). Running it
again overwrites the value. It can't be longer than the time since the problem was suggested.

## Save your defaults

Put the flags you always use in `~/.config/gitgud/config`, written exactly as on the
command line:

```bash
# ~/.config/gitgud/config
--handle your_handle
--min-rating 2000 --max-rating 2200
--divs 2
```

After that, `python3 gitgud.py` is enough. Flags on the command line override the
file, e.g. `python3 gitgud.py --max-rating 2400`. Report flags like `--stats` don't belong
in the file.

To get a short `gitgud` command, link the script into a folder on your `PATH`:

```bash
ln -s "$PWD/gitgud.py" ~/.local/bin/gitgud
gitgud --give-up
```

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
python3 gitgud.py --handle your_handle --smart
python3 gitgud.py --handle your_handle --training-stats --show-topics   # see what it learned
```

`--smart` keeps all your filters but biases the random pick toward topics where your
attempts went worse than your other attempts at similar ratings. It learns from your
gitgud sessions and your solo contests and virtual contests over the last 180 days
(`--training-window DAYS`, `0` = all), with recent results weighted more.
Unsolved attempts and give-ups count most. Wrong submissions before an AC count a little, and so
do slow solves: a time you reported with `--spent` counts more the closer it gets to 3 hours.
Solves you didn't report count as average for their rating, so skipping `--spent` is harmless.
Every problem keeps some chance of being picked, and problems suggested in the last
14 days are less likely to come up again.

## Stats

```bash
python3 gitgud.py --handle your_handle --stats                  # all your solves by year, month, rating
python3 gitgud.py --handle your_handle --training-stats         # your gitgud sessions
python3 gitgud.py --handle your_handle --stats --history-window 30
```

- `--stats` counts every problem you've solved on Codeforces. Problems shared between
  divisions are counted once.
- `--training-stats` covers problems gitgud gave you: solved, given up and replaced
  counts, completion rate, and two times: the time you reported with `--spent` (and how
  many solves have one), and the time open: from suggestion to first Accepted,
  **including breaks**, which is always measured.

## Virtual contest reports

Do a virtual contest on Codeforces as usual, then:

```bash
python3 gitgud.py --handle your_handle --vc-report 1975   # your latest virtual in contest 1975
python3 gitgud.py --handle your_handle --sync-vcs         # your last 5 virtuals (--vc-limit N)
python3 gitgud.py --handle your_handle --vc-history       # list saved reports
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

Run `python3 gitgud.py --help` for the full list. The rest are:

| Option | Meaning |
|---|---|
| `--history-window DAYS` | Limit `--stats` / `--training-stats` to recent days |
| `--refresh-catalog` | Re-download the problem list now (normally refreshed daily) |
| `--refresh-solved-cache` | Re-read your full submission history (e.g. after rejudges) |
| `--no-progress` | Hide the `[gitgud] ...` progress messages |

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
