#!/usr/bin/env python3
import argparse
import json
import os
import random
import requests
import sys
from datetime import datetime, timezone

API = "https://codeforces.com/api"
USER_AGENT = "gitgud-script/1.0"
SUBMISSION_PAGE_SIZE = 1000
MAX_USER_STATUS_PAGES = 0
CACHE_DIR = os.path.join(os.path.expanduser("~"), ".cache", "gitgud")
SOLVED_KEY_CACHE = os.path.join(CACHE_DIR, "solved_cache.json")
CATALOG_CACHE = os.path.join(CACHE_DIR, "catalog_cache.json")
CATALOG_TTL_SECONDS = 24 * 60 * 60


def now_ts():
    return int(datetime.now(timezone.utc).timestamp())


def progress(message, verbose):
    if verbose:
        print(f"[gitgud] {message}", file=sys.stderr, flush=True)


def load_catalog_cache():
    try:
        with open(CATALOG_CACHE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_catalog_cache(cache):
    os.makedirs(os.path.dirname(CATALOG_CACHE), exist_ok=True)
    with open(CATALOG_CACHE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2, sort_keys=True)


def cache_file_info(path):
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return {
            "exists": False,
            "size": 0,
            "age_seconds": None,
        }

    return {
        "exists": True,
        "size": st.st_size,
        "age_seconds": now_ts() - int(st.st_mtime),
    }


def load_problemset_and_contests(verbose, refresh=False, ttl_seconds=CATALOG_TTL_SECONDS):
    cache = load_catalog_cache()

    updated_at = int(cache.get("updated_at", 0) or 0)
    has_cache = bool(cache.get("problemset")) and bool(cache.get("contests"))
    is_fresh = updated_at > 0 and (now_ts() - updated_at) <= ttl_seconds

    if not refresh and has_cache and is_fresh:
        progress(f"using cached problemset/contest list (updated {now_ts() - updated_at} seconds ago)", verbose)
        return cache["problemset"], cache["contests"], True

    if has_cache and not refresh:
        if updated_at > 0:
            age_hours = round((now_ts() - updated_at) / 3600, 1)
            progress(f"problemset/contest cache is stale ({age_hours}h old), refreshing", verbose)
        else:
            progress("problemset/contest cache incomplete, refreshing", verbose)
    else:
        progress("refreshing problemset/contest cache", verbose)

    try:
        problems_data = get_json("problemset.problems", verbose=verbose)
        contests = get_json("contest.list", verbose=verbose)
    except Exception as e:
        if has_cache:
            progress(
                f"unable to refresh catalog ({e}); using cached copy from disk",
                verbose,
            )
            return cache["problemset"], cache["contests"], True
        raise

    cache["problemset"] = problems_data
    cache["contests"] = contests
    cache["updated_at"] = now_ts()
    save_catalog_cache(cache)
    progress("saved refreshed problemset/contest cache", verbose)

    return problems_data, contests, False


def solved_cache_key(contest_id, index):
    return f"{contest_id}:{index}"


def load_solved_cache():
    try:
        with open(SOLVED_KEY_CACHE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_solved_cache(cache):
    os.makedirs(os.path.dirname(SOLVED_KEY_CACHE), exist_ok=True)
    with open(SOLVED_KEY_CACHE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2, sort_keys=True)


def load_user_cache(cache, handle):
    if not cache:
        return set(), 0, None, {}, {}

    entry = cache.get(handle.lower(), {})
    solved = set(entry.get("solved", []))
    last_checked = int(entry.get("last_checked", 0) or 0)
    active = entry.get("active")
    if active and not isinstance(active, dict):
        active = None
    stats = entry.get("stats") or {}
    history = entry.get("history") or {}
    return solved, last_checked, active, stats, history


def write_user_cache(
    cache,
    handle,
    solved,
    last_checked,
    active=None,
    solved_by_rating=None,
    solved_events=None,
    suggestion_events=None,
):
    handle_key = handle.lower()
    entry = cache.get(handle_key, {})
    history = {}
    if isinstance(entry, dict):
        history = entry.get("history", {})
    if not isinstance(history, dict):
        history = {}

    cache[handle_key] = {
        "solved": sorted(solved),
        "last_checked": int(last_checked),
        "active": active,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S%z"),
    }

    merged_solved = merge_history_entries(history.get("solved", []), solved_events, "key")
    merged_suggestions = history.get("suggestions", [])
    if not isinstance(merged_suggestions, list):
        merged_suggestions = []
    if suggestion_events:
        merged_suggestions.extend(suggestion_events)

    if merged_solved:
        cache[handle_key]["history"] = {
            "solved": sorted(merged_solved, key=lambda event: event.get("solved_at", 0) if isinstance(event, dict) else 0),
            "suggestions": sorted(
                merged_suggestions,
                key=lambda event: event.get("picked_at", 0) if isinstance(event, dict) else 0,
            ),
        }
    elif merged_suggestions:
        cache[handle_key]["history"] = {
            "solved": [],
            "suggestions": sorted(
                merged_suggestions,
                key=lambda event: event.get("picked_at", 0) if isinstance(event, dict) else 0,
            ),
        }

    if solved_by_rating is not None:
        cache[handle_key]["stats"] = {
            "solved_by_rating": solved_by_rating,
            "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S%z"),
        }


def get_json(method, params=None, verbose=False):
    headers = {"User-Agent": USER_AGENT}
    progress(f"requesting {method} ...", verbose)
    r = requests.get(f"{API}/{method}", params=params, headers=headers, timeout=20)
    r.raise_for_status()
    data = r.json()
    if data["status"] != "OK":
        raise RuntimeError(data.get("comment", "Codeforces API error"))
    return data["result"]


def get_solved_candidates(
    handle,
    known_solved,
    min_new_from_ts,
    max_pages,
    verbose,
    min_candidate_ts=0,
):
    solved = set(known_solved)
    new_solved = []

    if not handle:
        return solved, int(min_new_from_ts or 0), []

    pages = 0
    start = 1
    latest_seen = int(min_new_from_ts or 0)

    while True:
        pages += 1
        if max_pages > 0 and pages > max_pages:
            progress(f"status scan stopped at page limit ({max_pages})", verbose)
            break

        batch = get_json(
            "user.status",
            {"handle": handle, "from": start, "count": SUBMISSION_PAGE_SIZE},
            verbose=verbose,
        )

        if not batch:
            progress("status scan finished: no more submissions", verbose)
            break

        oldest_ts = None
        newest_ts = None

        for submission in batch:
            ts = submission.get("creationTimeSeconds")
            if ts is None:
                continue

            if oldest_ts is None or ts < oldest_ts:
                oldest_ts = ts
            if newest_ts is None or ts > newest_ts:
                newest_ts = ts
            if ts > latest_seen:
                latest_seen = ts

        if oldest_ts is None and newest_ts is None:
            period = "no timestamps"
        else:
            def _fmt(ts):
                return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
            period = f"{_fmt(newest_ts)} -> {_fmt(oldest_ts)}"

        progress(
            f"scanning user.status page {pages} from={start} size={len(batch)} period={period}",
            verbose,
        )

        for submission in batch:
            if submission.get("verdict") != "OK":
                continue

            problem = submission.get("problem", {})
            contest_id = problem.get("contestId")
            index = problem.get("index")
            if contest_id is None or index is None:
                continue

            key = solved_cache_key(contest_id, index)
            if key not in solved:
                solved.add(key)
                new_solved.append(
                    {
                        "key": key,
                        "solved_at": ts,
                        "rating": problem.get("rating"),
                        "contestId": contest_id,
                        "index": index,
                    }
                )

        if len(batch) < SUBMISSION_PAGE_SIZE:
            progress("status scan finished: reached end of submissions", verbose)
            break

        if oldest_ts is not None and min_new_from_ts and oldest_ts <= min_new_from_ts:
            progress(
                f"status scan reached cached boundary (oldest in page <= {min_new_from_ts})",
                verbose,
            )
            break

        if oldest_ts is not None and min_candidate_ts and oldest_ts < min_candidate_ts:
            cutoff = datetime.fromtimestamp(min_candidate_ts, tz=timezone.utc).strftime("%Y-%m-%d")
            progress(
                f"status scan reached year lower bound ({cutoff}); stopping",
                verbose,
            )
            break

        start += SUBMISSION_PAGE_SIZE

    return solved, latest_seen, new_solved


def problem_key(p):
    return solved_cache_key(p["contestId"], p["index"])


def contest_division(name):
    name = name.lower()
    if "div. 1" in name or "div 1" in name:
        return 1
    if "div. 2" in name or "div 2" in name:
        return 2
    return None


def parse_divs(raw):
    return {int(v) for v in raw.replace(" ", "").split(",") if v}


def compute_solved_by_rating(solved, problems_by_key):
    by_rating = {}
    for key in solved:
        info = problems_by_key.get(key, {})
        rating = info.get("rating")
        if isinstance(rating, int):
            by_rating[rating] = by_rating.get(rating, 0) + 1
    return by_rating


def _safe_ts_to_datetime(ts):
    if not isinstance(ts, int):
        return None
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc)
    except (OSError, ValueError):
        return None


def merge_history_entries(existing, incoming, key_field):
    if not incoming:
        return existing

    existing = existing or []
    if not isinstance(existing, list):
        existing = []

    existing_keys = {entry.get(key_field) for entry in existing if isinstance(entry, dict)}
    out = list(existing)
    for entry in incoming:
        if not isinstance(entry, dict):
            continue
        key = entry.get(key_field)
        if not key or key in existing_keys:
            continue
        existing_keys.add(key)
        out.append(entry)
    return out


def print_solved_history(cache_entry, history_window_days=0):
    history = cache_entry.get("history", {}) if isinstance(cache_entry, dict) else {}
    solved_events = history.get("solved", []) if isinstance(history, dict) else []
    suggestion_events = history.get("suggestions", []) if isinstance(history, dict) else []

    history_window_days = max(0, int(history_window_days or 0))
    cutoff_ts = None if history_window_days == 0 else now_ts() - (history_window_days * 86400)
    if cutoff_ts is not None:
        solved_events = [
            event
            for event in solved_events
            if isinstance(event, dict)
            and isinstance(event.get("solved_at"), int)
            and event.get("solved_at") >= cutoff_ts
        ]
        suggestion_events = [
            event
            for event in suggestion_events
            if isinstance(event, dict)
            and isinstance(event.get("picked_at"), int)
            and event.get("picked_at") >= cutoff_ts
        ]
    else:
        solved_events = [event for event in solved_events if isinstance(event, dict)]
        suggestion_events = [event for event in suggestion_events if isinstance(event, dict)]

    if cutoff_ts is not None:
        start_date = datetime.fromtimestamp(cutoff_ts, tz=timezone.utc).strftime("%Y-%m-%d")
        window_label = f"last {history_window_days} days (since {start_date})"
    else:
        window_label = "all history"

    print(f"Solved history ({window_label}):")
    if not solved_events:
        print("  no solved events tracked yet.")
    else:
        per_year = {}
        per_month = {}
        per_day = {}
        by_rating = {}

        for event in solved_events:
            ts = _safe_ts_to_datetime(event.get("solved_at"))
            if ts:
                per_year[ts.year] = per_year.get(ts.year, 0) + 1
                month_key = f"{ts.year:04d}-{ts.month:02d}"
                per_month[month_key] = per_month.get(month_key, 0) + 1
                day_key = ts.strftime("%Y-%m-%d")
                per_day[day_key] = per_day.get(day_key, 0) + 1
            rating = event.get("rating")
            if isinstance(rating, int):
                by_rating[rating] = by_rating.get(rating, 0) + 1

        print(f"  total solved tracked: {len(solved_events)}")
        print("  solved by year:")
        for year in sorted(per_year):
            print(f"  {year}: {per_year[year]}")
        print("  solved by month (latest):")
        for month in sorted(per_month.keys(), reverse=True)[:12]:
            print(f"  {month}: {per_month[month]}")
        print("  solved by day (latest 7):")
        for day in sorted(per_day.keys(), reverse=True)[:7]:
            print(f"  {day}: {per_day[day]}")
        print("  solved by rating:")
        if by_rating:
            for rating in sorted(by_rating):
                print(f"  {rating}: {by_rating[rating]}")
        else:
            print("  no rating tags found")

    print("Suggestion history:")
    if not suggestion_events:
        print("  no suggestions tracked yet.")
    else:
        by_month = {}
        for event in suggestion_events:
            ts = _safe_ts_to_datetime(event.get("picked_at"))
            if not ts:
                continue
            month_key = f"{ts.year:04d}-{ts.month:02d}"
            by_month[month_key] = by_month.get(month_key, 0) + 1
        print(f"  total suggestions tracked: {len(suggestion_events)}")
        print("  suggestions by month (latest):")
        for month in sorted(by_month.keys(), reverse=True)[:12]:
            print(f"  {month}: {by_month[month]}")


def print_active_block(active, verbose):
    if not active:
        print("No active problem is being tracked.")
        return
    picked = active.get("picked_at")
    picked_label = (
        datetime.fromtimestamp(picked, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
        if picked
        else "unknown"
    )
    print("Active problem:")
    print(f"  {active.get('rating', 'n/a')} | {active.get('year', 'n/a')} | {active.get('contestId', 'n/a')}{active.get('index', 'n/a')} | picked_at={picked_label}")
    print(f"  {active.get('name', '')}")
    print(f"  {active.get('contest', '')}")
    print(f"  {active.get('url', '')}")
    print("  status: active (solve it or mark as given up before fetching another)")
    if verbose:
        print()


def print_stats_block(solved_by_rating, candidates_total):
    if not solved_by_rating:
        print("Solved stats: no solved-count data available.")
        print(f"Total solved candidates in cache: 0 / {candidates_total}")
        return

    total = sum(solved_by_rating.values())
    print(f"Solved stats: total solved={total}")
    print("Solved by rating:")
    for rating in sorted(solved_by_rating):
        print(f"  {rating}: {solved_by_rating[rating]}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--handle", required=True)
    ap.add_argument("--min-rating", type=int, default=2200)
    ap.add_argument("--max-rating", type=int, default=2500)
    ap.add_argument("--from-year", type=int, default=2022)
    ap.add_argument("--to-year", type=int, default=2100)
    ap.add_argument("--divs", default="1,2", help="1,2 or 1 or 2")
    ap.add_argument("--count", type=int, default=10)
    ap.add_argument("--seed", type=int, default=None, help="Seed random generator for reproducible output")
    ap.add_argument(
        "--max-status-pages",
        type=int,
        default=MAX_USER_STATUS_PAGES,
        help="Safety cap for API pages when reading user.status (0 means no cap)",
    )
    ap.add_argument("--refresh-catalog", action="store_true", help="Refresh problemset and contest list cache")
    ap.add_argument(
        "--catalog-ttl-hours",
        type=float,
        default=24.0,
        help="Refresh problemset cache if older than this many hours",
    )
    ap.add_argument("--no-progress", action="store_true", help="Disable progress logs")
    ap.add_argument(
        "--refresh-solved-cache",
        action="store_true",
        help="Ignore cached solved submissions for this handle and rescan from newest",
    )
    ap.add_argument("--active-only", action="store_true", help="Show active problem and exit.")
    ap.add_argument(
        "--force-new",
        action="store_true",
        help="Ignore current active unsolved problem and select a new one anyway.",
    )
    ap.add_argument(
        "--give-up",
        action="store_true",
        help="Mark current active problem as given up and allow a new suggestion.",
    )
    ap.add_argument("--show-stats", action="store_true", help="Print solved statistics by exact rating.")
    ap.add_argument("--solved-history", action="store_true", help="Show solved/active/suggestion history for this handle and exit.")
    ap.add_argument(
        "--history-window",
        type=int,
        default=0,
        metavar="DAYS",
        help="Window in days for --solved-history. 0 means all history, >0 filters to that window.",
    )
    ap.add_argument("--cache-stats", action="store_true", help="Print cache hit/miss and file stats before output")
    args = ap.parse_args()

    if args.seed is not None:
        random.seed(args.seed)

    verbose = not args.no_progress
    allowed_divs = parse_divs(args.divs)
    min_candidate_ts = (
        0
        if args.solved_history
        else int(datetime(args.from_year, 1, 1, tzinfo=timezone.utc).timestamp())
    )

    progress("loading problemset and contest list...", verbose)
    problems_data, contests, catalog_cache_hit = load_problemset_and_contests(
        verbose,
        refresh=args.refresh_catalog,
        ttl_seconds=int(args.catalog_ttl_hours * 3600),
    )
    problems = problems_data["problems"]
    stats = {
        (s["contestId"], s["index"]): s["solvedCount"]
        for s in problems_data["problemStatistics"]
    }

    contest_by_id = {c["id"]: c for c in contests}

    candidates = []
    all_problem_meta = {}

    progress("building candidate pool from constraints...", verbose)
    for p in problems:
        if "contestId" not in p or "rating" not in p:
            continue

        key = problem_key(p)
        all_problem_meta[key] = {
            "rating": p["rating"],
            "contestId": p["contestId"],
            "index": p["index"],
        }
        rating = p["rating"]
        if not (args.min_rating <= rating <= args.max_rating):
            continue

        c = contest_by_id.get(p["contestId"])
        if not c or "startTimeSeconds" not in c:
            continue

        year = datetime.fromtimestamp(c["startTimeSeconds"], timezone.utc).year
        if not (args.from_year <= year <= args.to_year):
            continue

        div = contest_division(c["name"])
        if div not in allowed_divs:
            continue

        candidates.append(
            {
                "contestId": p["contestId"],
                "index": p["index"],
                "name": p["name"],
                "rating": rating,
                "year": year,
                "contest": c["name"],
                "solvedCount": stats.get((p["contestId"], p["index"]), 0),
                "url": f"https://codeforces.com/problemset/problem/{p['contestId']}/{p['index']}",
                "key": key,
            }
        )

    progress(f"candidate pool size before solved filtering: {len(candidates)}", verbose)

    cache = load_solved_cache()
    cached_solved, last_checked, active_problem, _cached_stats, _user_history = load_user_cache(cache, args.handle)
    if args.refresh_solved_cache:
        last_checked = 0
        progress("refreshing solved cache from scratch", verbose)
    elif cached_solved:
        progress(f"loaded {len(cached_solved)} solved keys from cache", verbose)

    if active_problem and "key" not in active_problem:
        contest_id = active_problem.get("contestId")
        index = active_problem.get("index")
        if contest_id is not None and index is not None:
            active_problem["key"] = solved_cache_key(contest_id, index)

    scan_seed = set()
    if not args.refresh_solved_cache:
        scan_seed = cached_solved

    solved, refreshed_at, new_solved_events = get_solved_candidates(
        args.handle,
        scan_seed,
        last_checked,
        args.max_status_pages,
        verbose,
        min_candidate_ts,
    )

    solved_by_rating = compute_solved_by_rating(solved, all_problem_meta)
    solved_cache_hit = args.handle.lower() in cache
    suggestion_events = []

    if active_problem and active_problem.get("key") in solved:
        progress("active problem is already solved; clearing active state", verbose)
        active_problem = None
    elif args.give_up:
        if active_problem:
            progress("giving up on active problem", verbose)
        active_problem = None

    unsolved = [p for p in candidates if p["key"] not in solved]

    if args.solved_history:
        print_active_block(active_problem, verbose)
        write_user_cache(
            cache,
            args.handle,
            solved,
            refreshed_at,
            active_problem,
            solved_by_rating,
            solved_events=new_solved_events,
        )
        save_solved_cache(cache)
        cache_entry = cache[args.handle.lower()]
        print_solved_history(cache_entry, history_window_days=args.history_window)
        print(f"Current candidate pool: {len(candidates)} total")
        print(f"Current candidate unsolved in filter: {len(unsolved)}")
        return

    if args.active_only:
        print_active_block(active_problem, verbose)
        if args.show_stats:
            print_stats_block(solved_by_rating, len(unsolved))
        write_user_cache(
            cache,
            args.handle,
            solved,
            refreshed_at,
            active_problem,
            solved_by_rating,
            solved_events=new_solved_events,
        )
        save_solved_cache(cache)
        print(f"Total candidates: {len(unsolved)}")
        return

    if args.count <= 0:
        print(f"Total candidates: {len(unsolved)}")
        if args.show_stats:
            print_stats_block(solved_by_rating, len(solved_by_rating))
        write_user_cache(
            cache,
            args.handle,
            solved,
            refreshed_at,
            active_problem,
            solved_by_rating,
            solved_events=new_solved_events,
        )
        save_solved_cache(cache)
        return

    if active_problem and not args.force_new:
        print("You already have an active problem. Solve it, use --give-up, or use --force-new to replace it.")
        print_active_block(active_problem, verbose)
        write_user_cache(
            cache,
            args.handle,
            solved,
            refreshed_at,
            active_problem,
            solved_by_rating,
            solved_events=new_solved_events,
        )
        save_solved_cache(cache)
        if args.show_stats:
            print_stats_block(solved_by_rating, len(solved_by_rating))
        print(f"Total candidates: {len(unsolved)}")
        print(f"Unsolved candidates returned: 0")
        return

    if args.count >= len(unsolved):
        selected = unsolved
    else:
        selected = random.sample(unsolved, args.count)

    if selected:
        active_payload = dict(selected[0])
        active_payload["picked_at"] = now_ts()
        active_payload["handle"] = args.handle.lower()
        active_problem = active_payload
        suggestion_events = [
            {
                "picked_at": item.get("picked_at", now_ts()),
                "key": item["key"],
                "contestId": item["contestId"],
                "index": item["index"],
                "rating": item["rating"],
                "year": item["year"],
                "name": item["name"],
                "contest": item["contest"],
                "url": item["url"],
            }
            for item in selected
        ]

    for p in selected:
        print(f"{p['rating']} | {p['year']} | {p['contestId']}{p['index']} | solved={p['solvedCount']}")
        print(p["name"])
        print(p["contest"])
        print(p["url"])
        print()

    write_user_cache(
        cache,
        args.handle,
        solved,
        refreshed_at,
        active_problem,
        solved_by_rating,
        solved_events=new_solved_events,
        suggestion_events=suggestion_events,
    )
    save_solved_cache(cache)

    if args.cache_stats:
        catalog_info = cache_file_info(CATALOG_CACHE)
        solved_info = cache_file_info(SOLVED_KEY_CACHE)
        print("---- cache stats ----")
        print(f"catalog cache hit: {catalog_cache_hit}")
        if catalog_info["exists"]:
            print(f"catalog cache size: {catalog_info['size']} bytes")
            print(f"catalog cache age: {catalog_info['age_seconds']}s")
        else:
            print("catalog cache: missing")

        print(f"solved cache hit (handle): {solved_cache_hit}")
        print(f"solved cache size: {solved_info['size']} bytes" if solved_info['exists'] else "solved cache: missing")

    if args.show_stats:
        print("---- solve stats ----")
        print_stats_block(solved_by_rating, len(solved_by_rating))

    print(f"Total candidates: {len(unsolved)}")
    print(f"Unsolved candidates returned: {len(selected)}")


if __name__ == "__main__":
    main()
