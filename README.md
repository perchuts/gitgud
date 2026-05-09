# gitgud

`gitgud.py` picks random Codeforces problems based on:
- your handle
- rating range
- contest year range
- contest divisions

It keeps local cache so repeated runs are fast and avoids suggesting already solved problems.

## Prerequisites

- Python 3.10+
- `requests` package

Install:

```bash
pip3 install requests
```

## Quick usage

```bash
python3 gitgud.py --handle perchuts --min-rating 2200 --max-rating 2400 --from-year 2024 --count 1
```

The script will:
- load / refresh cached problem catalog and your submission cache
- filter candidate problems by your criteria
- remove already solved problems
- print `--count` random unsolved problems
- store the first selected problem as **active**

## What it prints

For each selected problem:
- `rating | year | contestId+index | solved=<solvedCount>`
- problem name
- contest name
- direct URL

It also prints:
- total candidate count matching your filters
- unsolved candidates returned (equals `--count` unless constrained by pool size)

## Core workflow (active problem)

When you request problems, the script stores a single "active" unsolved problem for your handle:
- The first suggested problem becomes active automatically.
- Future runs return that active problem unless you:
  - solve it (detected by checking your submissions), or
  - explicitly mark it as given up (`--give-up`), or
  - force replacement (`--force-new`).

### View active problem only

```bash
python3 gitgud.py --handle perchuts --active-only
```

### Give up on active problem

```bash
python3 gitgud.py --handle perchuts --give-up
```

Then run your normal command again to get a new problem.

### Replace active problem anyway

```bash
python3 gitgud.py --handle perchuts --force-new --count 1
```

## Caching behavior (important)

All cache files are under:

- `~/.cache/gitgud/solved_cache.json`
- `~/.cache/gitgud/catalog_cache.json`

Current cache behavior:
- `catalog_cache.json` stores Codeforces problemset + contest metadata.
  - Defaults to refresh every 24 hours (`--catalog-ttl-hours`)
  - Can be forced with `--refresh-catalog`
- `solved_cache.json` stores per-handle:
  - solved problem keys you’ve already gotten on your handle
  - last checked submission timestamp (to do incremental update)
  - active problem state
  - optional solved and suggestion history
  - optional solved-by-rating stats

On each run, solved status is updated starting from the last known timestamp (`last_checked`) and stops once it reaches already known territory. This keeps most calls incremental and much faster.

### Useful cache options

- `--refresh-solved-cache`: ignore cached solved list and rescan your submissions from latest.
- `--max-status-pages N`: cap pages read from `user.status` (0 = no cap).
- `--no-progress`: silence incremental logs to stdout.
- `--cache-stats`: print cache metadata (hit/miss and file sizes/ages).

## CLI options

### Required / main filters

- `--handle <str>`: Codeforces handle (required).
- `--min-rating <int>`: minimum problem rating (default: `2200`).
- `--max-rating <int>`: maximum problem rating (default: `2500`).
- `--from-year <int>`: earliest contest year (default: `2022`).
- `--to-year <int>`: latest contest year (default: `2100`).
- `--divs <1,2>`: division filter, examples: `1`, `2`, `1,2`.
- `--count <int>`: number of problems to return (default: `10`).

### Session control

- `--active-only`: show active problem and exit.
- `--force-new`: ignore current active unsolved and pick new problems.
- `--give-up`: clear active unsolved and allow new suggestion.
- `--seed <int>`: deterministic sampling seed for reproducible random selection.

### Cache / API controls

- `--max-status-pages <int>`: safety cap when scanning `user.status`, `0` means no cap.
- `--refresh-solved-cache`: discard solved cache for this handle and rescan.
- `--refresh-catalog`: force catalog refresh.
- `--catalog-ttl-hours <hours>`: set catalog refresh TTL (default `24.0`).
- `--no-progress`: hide progress logs.
- `--cache-stats`: print cache hit/miss and cache file stats at end.

### Stats and history

- `--show-stats`: print solved counts by exact rating.
- `--solved-history`: show solved/suggestion history and exit.
- `--history-window <days>`: with `--solved-history`, filter to last N days (`0` = all history).

## Stats and history details

- `--show-stats` uses your cached solved set and prints:
  - total solved in filtered rating/year/division pool
  - per-rating solved counts
- `--solved-history` prints:
  - active problem
  - solved history grouped by year/month/day/rating
  - suggestion history by month
  - current candidate pool sizes

## Notes and edge cases

- The solved cache grows from your past accepted submissions and is reused across runs.
- The candidate pool is built from official contest/problem metadata, then narrowed by your constraints.
- If you have very old first run + huge activity, the first solved scan can still take longer; subsequent runs should be faster.
- For best repeatability with `--seed`, keep `--count` and all filter options unchanged.

## Example commands

### One random Div.1/2 problem in 2200–2400 from 2024–2026

```bash
python3 gitgud.py --handle perchuts --min-rating 2200 --max-rating 2400 --from-year 2024 --to-year 2026 --divs 1,2 --count 1
```

### Show only active problem and stats

```bash
python3 gitgud.py --handle perchuts --active-only --show-stats
```

### Force replace active problem (if you want to switch now)

```bash
python3 gitgud.py --handle perchuts --force-new --count 3
```

### Give up current and request a fresh one

```bash
python3 gitgud.py --handle perchuts --give-up
python3 gitgud.py --handle perchuts --count 1
```

### See last 30 days history

```bash
python3 gitgud.py --handle perchuts --solved-history --history-window 30
```

### See cache information

```bash
python3 gitgud.py --handle perchuts --count 0 --cache-stats
```

## Output format for cache stats

With `--cache-stats`, you will get:
- catalog cache hit/miss and age
- solved cache file size/age
- solved cache hit for handle

## Performance suggestions

- Keep `--count` small for interactive runs.
- keep default cache TTL unless you need fresh contest metadata quickly.
- use `--show-stats`/`--solved-history` for visibility without changing selection behavior.
- use `--history-window` when your history grows and you want recent trend slices.

