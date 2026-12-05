#!/usr/bin/env python3
"""gitgud: pick unsolved Codeforces problems and track your practice."""
import argparse
import json
import os
import random
import re
import shlex
import sys
import time
from collections import Counter
from datetime import datetime, timezone

import requests

import gitgud_training as training
import gitgud_virtual as virtual

API = "https://codeforces.com/api"
USER_AGENT = "gitgud-script/1.0"
SUBMISSION_PAGE_SIZE = 1000
API_REQUEST_INTERVAL_SECONDS = 2.0  # Codeforces allows one request every two seconds.
CACHE_DIR = os.path.join(os.path.expanduser("~"), ".cache", "gitgud")
USER_CACHE = os.path.join(CACHE_DIR, "solved_cache.json")
CATALOG_CACHE = os.path.join(CACHE_DIR, "catalog_cache.json")
CATALOG_TTL_SECONDS = 24 * 60 * 60
CONFIG_FILE = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config"),
                           "gitgud", "config")

DIVISION = re.compile(r"\bdiv\.?\s*([1-4])\b", re.IGNORECASE)
# Rated rounds open to both divisions whose names carry no division label.
COMBINED_ROUND = re.compile(
    r"global round|good bye 20\d\d|hello 20\d\d|think-cell round|codeforces round", re.IGNORECASE
)
# Fields written by earlier versions; everything they held is now derived from submissions.
OBSOLETE_USER_FIELDS = ("solved", "solved_problems", "solved_scan_complete", "stats", "updated_at")
OBSOLETE_TRAINING_FIELDS = ("calls", "first_used_at", "last_used_at", "history_complete")

_last_api_request_at = None


def now_ts():
    return int(time.time())


def progress(message, verbose):
    if verbose:
        print(f"[gitgud] {message}", file=sys.stderr, flush=True)


def load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


# --- Codeforces API ---------------------------------------------------------

def get_json(method, params=None, verbose=False):
    """Call a Codeforces API method, spacing requests to respect the rate limit."""
    global _last_api_request_at
    if _last_api_request_at is not None:
        delay = API_REQUEST_INTERVAL_SECONDS - (time.monotonic() - _last_api_request_at)
        if delay > 0:
            time.sleep(delay)
    progress(f"requesting {method} ...", verbose)
    _last_api_request_at = time.monotonic()
    r = requests.get(f"{API}/{method}", params=params, headers={"User-Agent": USER_AGENT}, timeout=20)
    try:
        data = r.json()
    except ValueError:
        r.raise_for_status()
        raise
    if data.get("status") != "OK":
        raise RuntimeError(data.get("comment") or f"Codeforces API error (HTTP {r.status_code})")
    return data["result"]


def load_catalog(verbose, refresh=False):
    """Return (problemset, contests). Cached for a day: the problemset is several MB."""
    cache = load_json(CATALOG_CACHE)
    has_cache = bool(cache.get("problemset")) and bool(cache.get("contests"))
    age = now_ts() - int(cache.get("updated_at", 0) or 0)
    if has_cache and not refresh and age <= CATALOG_TTL_SECONDS:
        progress(f"using cached problem catalog ({age // 3600}h old)", verbose)
        return cache["problemset"], cache["contests"]

    progress("downloading problem catalog ...", verbose)
    try:
        problemset = get_json("problemset.problems", verbose=verbose)
        contests = get_json("contest.list", verbose=verbose)
    except (requests.RequestException, RuntimeError, ValueError) as error:
        if not has_cache:
            raise
        progress(f"catalog refresh failed ({error}); using the cached copy", verbose)
        return cache["problemset"], cache["contests"]
    training.save_json(CATALOG_CACHE, {"problemset": problemset, "contests": contests, "updated_at": now_ts()})
    return problemset, contests


def sync_submissions(handle, since, observe, verbose):
    """Pass the user's submissions to `observe`, newest first.

    Stops at the first page that reaches `since` (the newest submission already
    cached), so after the first run this is usually a single request. `since=0`
    reads the full history. Returns the newest submission timestamp seen.
    """
    newest, start = since, 1
    while True:
        batch = get_json("user.status", {"handle": handle, "from": start, "count": SUBMISSION_PAGE_SIZE},
                         verbose=verbose)
        observe(batch)
        times = [s["creationTimeSeconds"] for s in batch if isinstance(s.get("creationTimeSeconds"), int)]
        if times:
            newest = max(newest, max(times))
            progress(f"read submissions {start}-{start + len(batch) - 1} "
                     f"({day_label(max(times))} back to {day_label(min(times))})", verbose)
        if len(batch) < SUBMISSION_PAGE_SIZE or (since and times and min(times) <= since):
            return newest
        start += SUBMISSION_PAGE_SIZE


# --- Problems and contests --------------------------------------------------

def day_label(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%d")


def problem_key(p):
    return f"{p['contestId']}:{p['index']}"


def problem_url(p):
    return f"https://codeforces.com/contest/{p['contestId']}/problem/{p['index']}"


def contest_divisions(name):
    """Divisions a contest is for: {1}, {2}, {1, 2} for combined rounds, {3}, ..."""
    divisions = {int(d) for d in DIVISION.findall(name)}
    if not divisions and COMBINED_ROUND.search(name):
        divisions = {1, 2}
    return divisions


def problem_identity(p, contest_by_id):
    """Identify a problem so the Div. 1 and Div. 2 copies of a shared task compare equal.

    Shared tasks have the same title in rounds that start at the same time and whose
    names differ only in the division label. Reused titles in other rounds stay distinct.
    """
    contest = contest_by_id.get(p["contestId"], {})
    name = contest.get("name", "").casefold()
    if p.get("name") and contest.get("startTimeSeconds") and DIVISION.search(name):
        return ("round", DIVISION.sub("div", name), contest["startTimeSeconds"], p["name"],
                p.get("type", "PROGRAMMING"))
    return ("key", problem_key(p))


def build_candidates(problemset, contest_by_id, args):
    """Problems matching the rating, year, and division filters."""
    solved_counts = {(s["contestId"], s["index"]): s["solvedCount"] for s in problemset["problemStatistics"]}
    candidates = []
    for p in problemset["problems"]:
        contest = contest_by_id.get(p.get("contestId"), {})
        if "rating" not in p or "startTimeSeconds" not in contest:
            continue
        year = datetime.fromtimestamp(contest["startTimeSeconds"], timezone.utc).year
        if (args.min_rating <= p["rating"] <= args.max_rating
                and args.from_year <= year <= args.to_year
                and contest_divisions(contest["name"]) & args.divs):
            candidates.append({
                "contestId": p["contestId"], "index": p["index"], "name": p["name"],
                "type": p.get("type", "PROGRAMMING"), "rating": p["rating"], "tags": p.get("tags", []),
                "year": year, "contest": contest["name"],
                "solvedCount": solved_counts.get((p["contestId"], p["index"]), 0),
            })
    return candidates


# --- Output -----------------------------------------------------------------

def problem_header(p, show_details=False):
    fields = [str(p.get("year", "n/a")), f"{p['contestId']}{p['index']}"]
    if show_details:
        fields = [str(p.get("rating", "n/a")), *fields, f"solved={p.get('solvedCount', 'n/a')}"]
    return " | ".join(fields)


def print_problem(p, args):
    print(problem_header(p, args.show_details))
    print(p["name"])
    print(p.get("contest", ""))
    print(problem_url(p))
    if args.show_topics:
        print("Topics: " + (", ".join(p.get("tags", [])) or "unknown"))


def print_active(active, args):
    if not active:
        print("No active problem.")
        return
    picked = f" (picked {training.date_label(active['picked_at'])})" if active.get("picked_at") else ""
    print(f"Active problem{picked}:")
    print_problem(active, args)


def print_counts(title, counts, order):
    print(f"  {title}:")
    peak = max(counts.values())
    for label in order:
        bar = "#" * max(1, round(24 * counts[label] / peak))
        print(f"    {label:>8}  {bar} {counts[label]}")


def print_solved_stats(tracker, window_days):
    cutoff = tracker.now - window_days * training.DAY if window_days else None
    solves = [s for s in tracker.first_accepts().values()
              if cutoff is None or s["creationTimeSeconds"] >= cutoff]
    label = f"last {window_days} days" if window_days else "all time"
    print(f"Solved problems ({label}): {len(solves)}")
    if not solves:
        return
    by_year, by_month, by_rating = Counter(), Counter(), Counter()
    for s in solves:
        when = datetime.fromtimestamp(s["creationTimeSeconds"], timezone.utc)
        by_year[when.year] += 1
        by_month[when.strftime("%Y-%m")] += 1
        by_rating[tracker.enrich(s["problem"]).get("rating")] += 1
    print_counts("by year", by_year, sorted(by_year))
    print_counts("last 12 active months", by_month, sorted(by_month)[-12:])
    unrated = by_rating.pop(None, 0)
    if by_rating:
        print_counts("by rating", by_rating, sorted(by_rating))
    if unrated:
        print(f"  unrated (gym, new, or special problems): {unrated}")


# --- CLI --------------------------------------------------------------------

def parse_divs(raw):
    try:
        divs = {int(v) for v in raw.split(",") if v.strip()}
    except ValueError:
        divs = set()
    if not divs or not divs <= {1, 2, 3, 4}:
        raise argparse.ArgumentTypeError("expected divisions between 1 and 4, e.g. 1,2")
    return divs


DURATION_PATTERN = re.compile(r"(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?")


def parse_duration(raw):
    """Seconds from "45m", "2h", "1h30m", "1d" or a bare number of minutes."""
    text = raw.strip().lower()
    if text.isdigit():
        seconds = int(text) * 60
    else:
        match = DURATION_PATTERN.fullmatch(text)
        if not text or not match:
            raise argparse.ArgumentTypeError("expected a duration like 45m, 2h, 1h30m, 1d or 90 (minutes)")
        days, hours, minutes = (int(v or 0) for v in match.groups())
        seconds = ((days * 24 + hours) * 60 + minutes) * 60
    if seconds <= 0:
        raise argparse.ArgumentTypeError("the duration must be positive")
    return seconds


def config_args():
    """Default flags from the config file, written exactly as on the command line."""
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            return shlex.split(f.read(), comments=True)
    except FileNotFoundError:
        return []


def parse_args(argv=None):
    ap = argparse.ArgumentParser(
        description="Pick unsolved Codeforces problems and track your practice.",
        epilog=f"Flags you always use (like --handle) can go in {CONFIG_FILE}; "
               "flags given on the command line override them.",
    )
    ap.add_argument("--handle", required=True, help="your Codeforces handle")

    filters = ap.add_argument_group("problem filters")
    filters.add_argument("--min-rating", type=int, default=2200, help="default: 2200")
    filters.add_argument("--max-rating", type=int, default=2500, help="default: 2500")
    filters.add_argument("--from-year", type=int, default=2022, help="earliest contest year (default: 2022)")
    filters.add_argument("--to-year", type=int, default=2100, help="latest contest year (default: no limit)")
    filters.add_argument("--divs", type=parse_divs, default="1,2",
                         help="comma-separated divisions; combined rounds count as 1 and 2 (default: 1,2)")

    picking = ap.add_argument_group("picking")
    picking.add_argument("--count", type=int, default=1, help="problems to suggest (default: 1)")
    picking.add_argument("--give-up", action="store_true", help="give up on the active problem and pick a new one")
    picking.add_argument("--force-new", action="store_true", help="replace the active problem with a new one")
    picking.add_argument("--spent", type=parse_duration, metavar="DURATION",
                         help="record how long you actually worked on your last finished problem "
                              "(e.g. 45m, 1h30m; combine with --give-up for the one you give up)")
    picking.add_argument("--smart", action="store_true", help="favor topics you have struggled with")
    picking.add_argument("--training-window", type=int, default=180, metavar="DAYS",
                         help="days of history --smart learns from (default: 180, 0 = all)")
    picking.add_argument("--seed", type=int, help="random seed for reproducible picks")

    display = ap.add_argument_group("display")
    display.add_argument("--show-details", action="store_true", help="show problem ratings and solve counts")
    display.add_argument("--show-topics", action="store_true", help="show problem tags and topic analysis")
    display.add_argument("--no-progress", action="store_true", help="hide progress messages")

    reports = ap.add_argument_group("reports (print and exit without picking a problem)")
    modes = reports.add_mutually_exclusive_group()
    modes.add_argument("--active-only", action="store_true", help="show the active problem")
    modes.add_argument("--stats", "--solved-history", dest="stats", action="store_true",
                       help="show your solved problems by year, month, and rating")
    modes.add_argument("--training-stats", action="store_true", help="show your gitgud practice sessions")
    modes.add_argument("--vc-report", type=int, metavar="CONTEST_ID",
                       help="analyze your latest virtual contest in this contest")
    modes.add_argument("--sync-vcs", action="store_true", help="analyze your recent virtual contests")
    modes.add_argument("--vc-history", action="store_true", help="list saved virtual contest reports")
    reports.add_argument("--history-window", type=int, default=0, metavar="DAYS",
                         help="limit --stats/--training-stats to the last DAYS days (default: 0 = all)")
    reports.add_argument("--vc-limit", type=int, default=5, help="virtual contests for --sync-vcs (default: 5)")

    cache = ap.add_argument_group("cache")
    cache.add_argument("--refresh-catalog", action="store_true", help="re-download the problem catalog now")
    cache.add_argument("--refresh-solved-cache", action="store_true",
                       help="re-read your full submission history")

    # Config flags come first so that command-line flags override them.
    args = ap.parse_args(config_args() + (sys.argv[1:] if argv is None else list(argv)))
    if args.count < 1:
        ap.error("--count must be at least 1")
    if args.training_window < 0 or args.history_window < 0:
        ap.error("--training-window and --history-window must be nonnegative")
    if args.vc_limit < 1 or (args.vc_report is not None and args.vc_report < 1):
        ap.error("--vc-limit and --vc-report must be positive")
    if args.spent is not None and args.force_new:
        ap.error("--spent cannot be combined with --force-new: a replaced problem has no time to record")
    return args


def load_user(cache, handle):
    """Return the cache entry for `handle`, dropping fields older versions stored."""
    user = cache.setdefault(handle.lower(), {})
    history = user.pop("history", None) or {}
    user.setdefault("suggestions", history.get("suggestions", []))
    for field in OBSOLETE_USER_FIELDS:
        user.pop(field, None)
    training_data = user.setdefault("training", {})
    for field in OBSOLETE_TRAINING_FIELDS:
        training_data.pop(field, None)
    return user


def pick(args, tracker, unsolved, active, previous, profile, suggestions):
    """Suggest problems; the first becomes the active one. Returns the active problem.

    `previous` is the problem being given up or replaced; it is not suggested again
    unless nothing else matches.
    """
    if active and not args.force_new:
        print("You already have an active problem. Solve it, or use --give-up or --force-new.")
        print_active(active, args)
        return active
    pool = unsolved
    if previous:
        pool = [p for p in unsolved if tracker.identify(p) != tracker.identify(previous)] or unsolved
    if args.smart:
        selected = tracker.choose(pool, args.count, profile, suggestions)
    else:
        selected = random.sample(pool, min(args.count, len(pool)))
    if not selected:
        print("No unsolved problems match your filters.")
        return active

    if active:
        tracker.update_active(active, close_as="replaced")
    picked_at = now_ts()
    active = {**selected[0], "picked_at": picked_at}
    tracker.ensure_session(active)
    suggestions.extend({"picked_at": picked_at, **{f: p[f] for f in ("contestId", "index", "name", "rating")}}
                       for p in selected)
    for p in selected:
        print_problem(p, args)
        print()
    if args.smart and args.show_topics:
        training.print_topics(profile)
    print(f"Unsolved problems matching your filters: {len(unsolved)}")
    return active


def run(args):
    if args.seed is not None:
        random.seed(args.seed)
    verbose = not args.no_progress

    problemset, contests = load_catalog(verbose, refresh=args.refresh_catalog)
    contest_by_id = {c["id"]: c for c in contests}

    def identify(p):
        return problem_identity(p, contest_by_id)

    cache = load_json(USER_CACHE)
    user = load_user(cache, args.handle)
    tracker = training.Tracker(user["training"], problemset["problems"], contest_by_id, identify, now_ts())
    if args.refresh_solved_cache:
        user["last_checked"] = 0
        tracker.data["submissions"].clear()
    if not user.get("last_checked"):
        progress("reading your full submission history (only needed once)", verbose)
    user["last_checked"] = sync_submissions(args.handle, user.get("last_checked", 0), tracker.observe, verbose)
    tracker.now = now_ts()
    solved = set(tracker.first_accepts())

    active = user.get("active")
    active_solved = bool(active) and identify(active) in solved
    tracker.update_active(active, already_solved=active_solved, close_as="given_up" if args.give_up else None)
    if active_solved or args.give_up:
        active = None
    if args.spent is not None:
        print(tracker.record_spent(args.spent))

    unsolved = [p for p in build_candidates(problemset, contest_by_id, args) if identify(p) not in solved]
    profile = (tracker.topic_profile(args.min_rating, args.max_rating, args.training_window)
               if args.smart or args.show_topics else {})

    if args.active_only:
        print_active(active, args)
        print(f"Unsolved problems matching your filters: {len(unsolved)}")
    elif args.stats:
        print_solved_stats(tracker, args.history_window)
    elif args.training_stats:
        tracker.print_stats(args.history_window, args.show_details)
        if args.show_topics:
            training.print_topics(profile)
    elif args.sync_vcs or args.vc_report is not None:
        progress("analyzing virtual contests; the first sync can take tens of seconds", verbose)
        reports = virtual.sync_virtuals(tracker, args.handle, get_json, os.path.dirname(USER_CACHE),
                                         contest_id=args.vc_report, limit=args.vc_limit, verbose=verbose)
        for report in reports:
            virtual.print_virtual_report(report, tracker.data.get("baseline", {}),
                                          args.show_topics, args.show_details)
    elif args.vc_history:
        virtual.print_virtual_history(tracker.data)
    else:
        previous = user.get("active") if args.give_up or args.force_new else None
        active = pick(args, tracker, unsolved, active, previous, profile, user["suggestions"])

    user["active"] = active
    training.save_json(USER_CACHE, cache)


def main(argv=None):
    args = parse_args(argv)
    try:
        run(args)
    except (requests.RequestException, RuntimeError) as error:
        sys.exit(f"gitgud: {error}")


if __name__ == "__main__":
    main()
