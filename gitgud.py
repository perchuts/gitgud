#!/usr/bin/env python3
"""gitgud: pick unsolved Codeforces problems and track your practice."""
import argparse
import hashlib
import json
import os
import random
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import time
import webbrowser
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import requests

import gitgud_mashup as mashup
import gitgud_mashup_report as mashup_report
import gitgud_notes as notes
import gitgud_render as render
import gitgud_training as training
import gitgud_virtual as virtual

API = "https://codeforces.com/api"
USER_AGENT = "gitgud-script/1.0"
AUTH_ENV = ("GITGUD_CF_KEY", "GITGUD_CF_SECRET")
SUBMISSION_PAGE_SIZE = 1000
BAR_WIDTH = 24  # the longest bar in `gitgud solved`, in characters
API_REQUEST_INTERVAL_SECONDS = 2.0  # Codeforces allows one request every two seconds.
CACHE_DIR = os.path.join(os.path.expanduser("~"), ".cache", "gitgud")
USER_CACHE = os.path.join(CACHE_DIR, "solved_cache.json")
CATALOG_CACHE = os.path.join(CACHE_DIR, "catalog_cache.json")
CATALOG_TTL_SECONDS = 24 * 60 * 60
CONFIG_FILE = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config"),
                           "gitgud", "config")
# Practice notes are the user's own words, not a cache: they live in the data folder, so deleting
# the caches keeps them.
NOTES_FILE = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share"),
                          "gitgud", "notes.json")

DIVISION = re.compile(r"\bdiv\.?\s*([1-4])\b", re.IGNORECASE)
# Rated rounds open to both divisions whose names carry no division label.
COMBINED_ROUND = re.compile(
    r"global round|good bye 20\d\d|hello 20\d\d|think-cell round|codeforces round", re.IGNORECASE
)
# What --divs accepts: a division number picks the plain rounds of that division; the kinds pick
# Educational rounds and combined ones (open to Div. 1 and Div. 2). See round_categories.
ROUND_KINDS = ("educational", "combined")
DIVS_CHOICES = ("1", "2", "3", "4", *ROUND_KINDS)
# Fields written by earlier versions; everything they held is now derived from submissions.
OBSOLETE_USER_FIELDS = ("solved", "solved_problems", "solved_scan_complete", "stats", "updated_at")
OBSOLETE_TRAINING_FIELDS = ("calls", "first_used_at", "last_used_at", "history_complete")
# Raise it when Tracker.observe stores a new field: the next sync then reads the full history once,
# so that older submissions get it too. 2 = passedTestCount.
SUBMISSION_FORMAT = 2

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
    r = requests.get(f"{API}/{method}", params=params, headers={"User-Agent": USER_AGENT}, timeout=20,
                     allow_redirects="apiSig" not in (params or {}))
    try:
        data = r.json()
    except ValueError:
        r.raise_for_status()
        raise
    if data.get("status") != "OK":
        raise RuntimeError(data.get("comment") or f"Codeforces API error (HTTP {r.status_code})")
    return data["result"]


def private_api(verbose):
    """Only mashup discovery and results need a key. Keep public requests anonymous,
    especially contest.standings for regular contests. Never log a signed URL."""
    path = Path(CONFIG_FILE).with_name("codeforces.json")
    key, secret = (os.getenv(name) for name in AUTH_ENV)
    if not key and not secret:
        credentials = load_json(path)
        if isinstance(credentials, dict):
            key, secret = credentials.get("key"), credentials.get("secret")
    if not all(isinstance(part, str) and part.strip() for part in (key, secret)):
        raise RuntimeError(f"Codeforces requires an API key for mashup standings. Set key and secret in {path} "
                           "or GITGUD_CF_KEY and GITGUD_CF_SECRET (see README).")

    def call(method, params):
        signed = {**params, "apiKey": key, "time": now_ts()}
        prefix = secrets.token_hex(3)
        query = "&".join(f"{k}={v}" for k, v in sorted(signed.items()))
        message = f"{prefix}/{method}?{query}#{secret}"
        signed["apiSig"] = prefix + hashlib.sha512(message.encode()).hexdigest()
        try:
            return get_json(method, signed, verbose=verbose)
        except (requests.RequestException, RuntimeError, ValueError):
            # Exception strings can contain the entire URL, including the API key.
            raise RuntimeError(f"Codeforces {method} failed. Check your key, clock, contest access "
                               "and connection, then retry.") from None

    return call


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


def contest_divisions(name):
    """Divisions a contest is for: {1}, {2}, {1, 2} for combined rounds, {3}, ..."""
    divisions = {int(d) for d in DIVISION.findall(name)}
    if not divisions and COMBINED_ROUND.search(name):
        divisions = {1, 2}
    return divisions


def round_categories(name):
    """What a contest counts as for --divs: {"educational"} for Educational rounds (rated for
    Div. 2, but kept apart so they can be left out), {"combined"} for rounds open to both Div. 1
    and Div. 2 (Div. 1 + Div. 2, Global, Hello, Good Bye, ...), else its divisions, e.g. {"1"}.
    So `--divs 1` means plain Div. 1 rounds only; unlabeled rounds (Kotlin Heroes, ...) match nothing."""
    divisions = contest_divisions(name)
    if "educational" in name.casefold():
        return {"educational"}
    if {1, 2} <= divisions:
        return {"combined"}
    return {str(d) for d in divisions}


def index_contests(contests):
    """{id: contest}, with "parallel" set on contests that start in the same second as another one:
    the divisions of a round, or an official contest and its rated mirror. See problem_identity."""
    starts = Counter(c.get("startTimeSeconds") for c in contests)
    return {c["id"]: {**c, "parallel": True} if c.get("startTimeSeconds") and starts[c["startTimeSeconds"]] > 1 else c
            for c in contests}


def problem_identity(p, contest_by_id):
    """Identify a problem so the copies of a shared task in parallel contests compare equal.

    Copies have the same title in contests that start in the same second. The contest names don't
    matter: a Technocup or VK Cup round and its mirrors are named differently. Reused titles in other
    rounds stay distinct. A contest that ran alone has no copies, and some of them (the ABBYY Cups)
    give several problems the same title, so there the code decides (only VK Cup 1275E1-E3 slip
    through). `contest_by_id` comes from index_contests().
    """
    contest = contest_by_id.get(p["contestId"], {})
    if p.get("name") and contest.get("parallel"):
        return ("round", contest["startTimeSeconds"], p["name"], p.get("type", "PROGRAMMING"))
    return ("key", problem_key(p))


def solved_counts(problemset):
    return {(s["contestId"], s["index"]): s["solvedCount"] for s in problemset["problemStatistics"]}


def catalog_problem(p, contest, counts):
    """A catalog problem with the fields gitgud shows and stores for an active problem. Rating and
    year are left out when Codeforces doesn't have them (new problems are unrated for a while)."""
    problem = {"contestId": p["contestId"], "index": p["index"], "name": p["name"],
               "type": p.get("type", "PROGRAMMING"), "tags": p.get("tags", []), "contest": contest.get("name", ""),
               "solvedCount": counts.get((p["contestId"], p["index"]), 0)}
    if "rating" in p:
        problem["rating"] = p["rating"]
    if "startTimeSeconds" in contest:
        problem["year"] = datetime.fromtimestamp(contest["startTimeSeconds"], timezone.utc).year
    return problem


def build_candidates(problemset, contest_by_id, args, rating_bounds=None):
    """Problems matching the rating, year, and division filters."""
    low, high = rating_bounds or (args.min_rating, args.max_rating)
    counts = solved_counts(problemset)
    candidates = []
    for p in problemset["problems"]:
        contest = contest_by_id.get(p.get("contestId"), {})
        if "rating" not in p or "startTimeSeconds" not in contest:
            continue
        problem = catalog_problem(p, contest, counts)
        if (low <= p["rating"] <= high
                and args.from_year <= problem["year"] <= args.to_year
                and round_categories(contest["name"]) & args.divs):
            candidates.append(problem)
    return candidates


# --- Output -----------------------------------------------------------------

def problem_document(p, show_details=False, show_topics=False):
    """A problem as `next`, `show` and `start` print it: code and title, then aligned facts. The
    link stays whole so terminals can open it; rating and topics only when asked (no spoilers)."""
    round_name = " · ".join(str(part) for part in (p.get("contest"), p.get("year")) if part)
    facts = [("Round", round_name)] if round_name else []
    facts.append(("Link", training.problem_url(p)))
    if show_details:
        facts.append(("Rating", f"{p.get('rating', 'unknown')} · solved by {p.get('solvedCount', 'unknown')}"))
    if show_topics:
        facts.append(("Topics", ", ".join(p.get("tags", [])) or "unknown"))
    return [render.heading(f"{p['contestId']}{p['index']} · {p['name']}", 3), render.fields(facts)]


def print_problem(p, args):
    print(render.terminal(problem_document(p, args.show_details, args.show_topics)))


def print_active(active, args):
    if not active:
        print("No active problem.")
        return
    picked = f" (picked {training.date_label(active['picked_at'])})" if active.get("picked_at") else ""
    print(f"Active problem{picked}:")
    print_problem(active, args)


def counts_table(header, counts, order, terminal, bar_style=None):
    """Counts as a table; the terminal adds a bar scaled to the largest count instead of headers."""
    if not terminal:
        return render.table([(header, "<"), ("Solved", ">")], [[str(label), str(counts[label])] for label in order])
    peak = max(counts.values())
    return render.table([("", ">"), ("", ">"), ("", "<")],
                        [[str(label), str(counts[label]),
                          render.Span("█" * max(1, round(BAR_WIDTH * counts[label] / peak)), bar_style)]
                         for label in order])


def solved_document(tracker, window_days, terminal=False, bar_style=None):
    """`gitgud solved`: every first solo AC, by year, recent month and rating (rating isn't a
    spoiler here: these problems are solved)."""
    cutoff = tracker.now - window_days * training.DAY if window_days else None
    solves = [s for s in tracker.first_accepts().values()
              if cutoff is None or s["creationTimeSeconds"] >= cutoff]
    label = f"last {window_days} days" if window_days else "all time"
    doc = [render.title(f"Solved problems ({label}): {len(solves)}")]
    if not solves:
        return doc
    by_year, by_month, by_rating = Counter(), Counter(), Counter()
    for s in solves:
        when = datetime.fromtimestamp(s["creationTimeSeconds"], timezone.utc)
        by_year[when.year] += 1
        by_month[when.strftime("%Y-%m")] += 1
        by_rating[tracker.enrich(s["problem"]).get("rating")] += 1
    unrated = by_rating.pop(None, 0)
    for name, header, counts, order in (("By year", "Year", by_year, sorted(by_year)),
                                        ("Last 12 active months", "Month", by_month, sorted(by_month)[-12:]),
                                        ("By rating", "Rating", by_rating, sorted(by_rating))):
        if counts:
            doc += [render.heading(name), counts_table(header, counts, order, terminal, bar_style)]
    if unrated:
        doc.append(render.para(f"Unrated (gym, new or special problems): {unrated}"))
    return doc


# --- CLI --------------------------------------------------------------------

def parse_bar_color(value):
    """A name, "none" or RRGGBB. An optional "#" works on the command line, but starts a comment in
    the config file, so the help shows the form without it."""
    color = value.lower().removeprefix("#")
    if color in render.BAR_COLORS or color == "none" or re.fullmatch("[0-9a-f]{6}", color):
        return color
    raise argparse.ArgumentTypeError(f"unknown color {value!r}, use {', '.join(render.BAR_COLORS)}, none "
                                     "or a hex RRGGBB like ff8800")


def parse_divs(raw):
    divs = {v.strip().lower() for v in raw.split(",") if v.strip()}
    if not divs or not divs <= set(DIVS_CHOICES):
        raise argparse.ArgumentTypeError(f"expected a comma-separated list of {', '.join(DIVS_CHOICES)}, "
                                         "e.g. 1,combined")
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


# "1234C", "1234 C", "1234/C2", or a contest / problemset URL.
PROBLEM_REF = re.compile(r"(?:.*/(?:contest|problemset/problem)/)?(\d+)(?:/problem)?\s*[/:]?\s*([A-Za-z]\d?)/?")


def parse_problem_ref(raw):
    """(contestId, index) from a problem reference like 1234C or a Codeforces problem URL."""
    match = PROBLEM_REF.fullmatch(raw.strip())
    if not match:
        raise argparse.ArgumentTypeError(f"{raw!r} is not a problem; write it like 1234C or paste its URL")
    return int(match.group(1)), match.group(2).upper()


# A "[name]" line in the config file starts the options of the profile `name`.
PROFILE_HEADER = re.compile(r"\s*\[([\w.-]+)\]\s*(?:#.*)?")


def run_config(args):
    """Access the raw file so even a broken profile can be viewed or repaired."""
    path = Path(CONFIG_FILE)
    if args.path:
        print(path)
        return
    if args.show:
        try:
            print(path.read_text(encoding="utf-8"), end="")
        except FileNotFoundError:
            raise RuntimeError("No config yet. Run `gitgud config` to create one.") from None
        return

    command = os.getenv("VISUAL") or os.getenv("EDITOR")
    editor = shlex.split(command) if command else [shutil.which("editor") or "vi"]
    if not editor or not editor[0]:
        raise RuntimeError("Set VISUAL or EDITOR to an editor command.")
    if not path.exists():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.touch(mode=0o600, exist_ok=False)
    try:
        result = subprocess.run([*editor, str(path)])
    except OSError as error:
        raise RuntimeError(f"Could not open {path} with {editor[0]!r}. "
                           f"Check VISUAL or EDITOR. {error}") from error
    if result.returncode:
        raise RuntimeError(f"{editor[0]} exited with status {result.returncode} while editing {path}")


def read_config():
    """(options before any profile, {profile name: its options}) from the config file.

    Options are written exactly as on the command line. A `[name]` line starts a profile:
    the options after it, up to the next `[...]` line, apply only with `--profile name`, so
    switching between training setups is one flag instead of retyping the filters.
    """
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return [], {}
    sections, current = {None: []}, None
    for line in lines:
        header = PROFILE_HEADER.fullmatch(line)
        if header:
            current = header.group(1)
            sections.setdefault(current, [])
        else:
            sections[current].append(line)
    split = {name: shlex.split("\n".join(body), comments=True) for name, body in sections.items()}
    return split.pop(None), split


def profile_flag(tokens):
    """The value of the last --profile in `tokens`, or None."""
    chosen = None
    for i, token in enumerate(tokens):
        if token == "--profile" and i + 1 < len(tokens):
            chosen = tokens[i + 1]
        elif token.startswith("--profile="):
            chosen = token.split("=", 1)[1]
    return chosen


def config_args(ap, argv):
    """Default flags from the config file: the options before any profile, then those of the
    profile chosen by --profile (on the command line, else in the file's top part), so the
    profile's options override the general ones and the command line overrides both."""
    general, profiles = read_config()
    name = profile_flag(argv) or profile_flag(general)
    if name is None:
        return general
    if name not in profiles:
        known = ", ".join(profiles) or f"none; add a [{name}] section to {CONFIG_FILE}"
        ap.error(f"unknown profile {name!r} (profiles: {known})")
    if profile_flag(profiles[name]) is not None:
        ap.error(f"profile [{name}] in {CONFIG_FILE} sets --profile; a profile can't select another one")
    return general + profiles[name]


# Every command; plain `gitgud` (no command) is "next". Only "next" ever picks a problem.
COMMANDS = {
    "next": "show your current problem, or pick a new one if you have none",
    "start": "make a problem you choose the current one, e.g. the next one of the same contest",
    "done": "report on the problem you solved: time worked and/or how it felt",
    "give-up": "close the current problem as given up",
    "skip": "drop the current problem without counting it as a give-up",
    "log": "add a problem you solved outside gitgud, so --smart learns from it",
    "note": "record a thought on your current problem, optionally with a 0-100 confidence",
    "show": "show the current problem without picking one",
    "stats": "your gitgud sessions: times, feelings, completion rate",
    "solved": "all your Codeforces solves by year, month and rating",
    "topics": "what --smart has learned about your weak topics",
    "vc": "virtual contest reports",
    "mashup": "generate a blind native Codeforces mashup or review its results",
    "notes": "your practice notes and postmortems, to read or to save as Markdown or CSV (e.g. for an LLM)",
    "config": "open your defaults and profiles in your editor",
}
# Commands that can start a new active problem (and so wrap up a solve they notice first).
PICKING_COMMANDS = ("next", "start")
# Reports are gitgud_render documents: a terminal layout when printing to one, Markdown when piped
# (`--format` overrides; `mashup report` has its own). Other output is always the terminal layout.
REPORT_COMMANDS = ("stats", "solved", "topics", "vc", "notes")
REPORT_FORMATS = ("terminal", "markdown")
# Commands that only use the local files and never contact Codeforces (see run_offline).
OFFLINE_COMMANDS = ("note", "notes", "config")
# Flags from before the subcommands, mapped to what replaced them (for a helpful error).
RENAMED_FLAGS = {
    "--give-up": "gitgud give-up [TIME]",
    "--force-new": "gitgud skip",
    "--active-only": "gitgud show",
    "--spent": "gitgud done TIME (or gitgud give-up TIME)",
    "--stats": "gitgud solved",
    "--solved-history": "gitgud solved",
    "--training-stats": "gitgud stats",
    "--history-window": "--days, e.g. gitgud stats --days 30",
    "--vc-report": "gitgud vc CONTEST_ID",
    "--sync-vcs": "gitgud vc",
    "--vc-history": "gitgud vc --list",
    "--vc-limit": "gitgud vc --limit N",
}


def add_common_options(ap):
    """Options shared by all commands that read defaults from the config file."""
    ap.add_argument("--handle", required=True, help="your Codeforces handle")
    ap.add_argument("--profile", metavar="NAME",
                    help=f"also use the options under [NAME] in {CONFIG_FILE}")

    filters = ap.add_argument_group("problem filters")
    filters.add_argument("--min-rating", type=int, default=2200, help="default: 2200")
    filters.add_argument("--max-rating", type=int, default=2500, help="default: 2500")
    filters.add_argument("--from-year", type=int, default=2022, help="earliest contest year (default: 2022)")
    filters.add_argument("--to-year", type=int, default=2100, help="latest contest year (default: no limit)")
    filters.add_argument("--divs", type=parse_divs, default="1,2,educational,combined",
                         help="comma-separated rounds to pick from: 1-4 (plain rounds of that division), "
                              "educational, combined (default: 1,2,educational,combined)")

    picking = ap.add_argument_group("picking")
    picking.add_argument("--count", type=int, default=1, help="problems to suggest (default: 1)")
    picking.add_argument("--smart", action="store_true", help="favor topics you have struggled with")
    picking.add_argument("--training-window", type=int, default=180, metavar="DAYS",
                         help="days of history --smart learns from (default: 180, 0 = all)")
    picking.add_argument("--seed", type=int, help="random seed for reproducible picks")
    picking.add_argument("--preserve-unseen", action=argparse.BooleanOptionalAction, default=True,
                         help="prefer previously touched rounds for practice and mashups (default: on)")
    mashup.add_defaults(ap)

    display = ap.add_argument_group("display")
    display.add_argument("--show-details", action="store_true", help="show problem ratings and solve counts")
    display.add_argument("--show-topics", action="store_true", help="show problem tags and topic analysis")
    display.add_argument("--bar-color", type=parse_bar_color, default="blue", metavar="COLOR",
                         help=f"color of the bars in reports: {', '.join(render.BAR_COLORS)}, none or a hex "
                              "RRGGBB like ff8800 (default: blue)")
    display.add_argument("--no-progress", action="store_true", help="hide progress messages")

    practice_notes = ap.add_argument_group("practice notes (`gitgud note` and `gitgud notes` work without these)")
    practice_notes.add_argument("--notes", action="store_true",
                                help="postmortem questions after `gitgud done` / `give-up`, "
                                     "and reminders to take notes")
    practice_notes.add_argument("--note-reminder", type=int, default=notes.DEFAULT_REMINDER_MINUTES, metavar="MIN",
                                help="with --notes, remind you to take notes once a problem has been open MIN "
                                     f"minutes without any (default: {notes.DEFAULT_REMINDER_MINUTES}, 0 = never)")

    cache = ap.add_argument_group("cache")
    cache.add_argument("--refresh-catalog", action="store_true", help="re-download the problem catalog now")
    cache.add_argument("--refresh-solved-cache", action="store_true",
                       help="re-read your full submission history")


def command_parser(command):
    command_list = "\n".join(f"  {name:<9} {text}" for name, text in COMMANDS.items())
    ap = argparse.ArgumentParser(
        prog="gitgud" if command == "next" else f"gitgud {command}",
        usage=None if command != "next" else "gitgud [COMMAND] [options]",
        description=(f"{COMMANDS[command]}." if command != "next" else
                     "Pick unsolved Codeforces problems and track your practice.\n\n"
                     f"commands (plain `gitgud` = next):\n{command_list}\n\n"
                     "`gitgud COMMAND --help` describes one command."),
        epilog=f"Options you always use (like --handle) can go in {CONFIG_FILE}; "
               "options given on the command line override them.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    if command == "config":
        ap.epilog = (f"Edits {CONFIG_FILE} using $VISUAL, then $EDITOR, then the system editor or vi. "
                     "Creates the file if needed. No handle required.")
        view = ap.add_mutually_exclusive_group()
        view.add_argument("--show", action="store_true", help="print the config file without editing it")
        view.add_argument("--path", action="store_true", help="print the config file path")
        return ap
    if command == "mashup":
        mashup.add_options(ap)
    elif command == "done":
        ap.add_argument("report", nargs="*", metavar="TIME|FEEL",
                        help="time you actually worked (45m, 1h30m, 90 = minutes) and/or how it felt: "
                             + ", ".join(training.FEELINGS) + "; either order")
    elif command == "start":
        ap.add_argument("problem", type=parse_problem_ref, metavar="PROBLEM",
                        help="the problem to work on, e.g. 1234D or its Codeforces URL")
    elif command == "log":
        ap.add_argument("problem", type=parse_problem_ref, metavar="PROBLEM",
                        help="the problem you solved, e.g. 1234C or its Codeforces URL")
        ap.add_argument("report", nargs="*", metavar="TIME|FEEL",
                        help="as for `gitgud done`: time you worked and/or how it felt, either order")
    elif command == "give-up":
        ap.add_argument("time", nargs="?", type=parse_duration, metavar="TIME",
                        help="time you actually worked on it (e.g. 2h)")
    elif command == "note":
        ap.usage = '%(prog)s ["TEXT" [CONFIDENCE]] [options]'
        ap.add_argument("note", nargs="*", metavar="TEXT",
                        help="your thought, in quotes, then optionally how sure you are that it's right (0-100); "
                             "without TEXT, gitgud asks for both")
    if command in ("stats", "solved", "notes"):
        ap.add_argument("--days", type=int, default=0, help="only the last DAYS days (default: 0 = all)")
    if command in REPORT_COMMANDS:
        ap.add_argument("--format", choices=REPORT_FORMATS + (("csv",) if command == "notes" else ()),
                        help="terminal: aligned and colored for reading; markdown: for saving or pasting"
                             + ("; csv: one row per attempt" if command == "notes" else "")
                             + " (default: terminal when printing to one, else markdown)")
    if command == "notes":
        ap.add_argument("--max-break", type=int, default=notes.DEFAULT_MAX_BREAK_MINUTES, metavar="MIN",
                        help="leave solves whose time open exceeds your reported working time by more than MIN "
                             f"minutes out of the timing statistics (default: {notes.DEFAULT_MAX_BREAK_MINUTES})")
    if command == "vc":
        ap.add_argument("contest_id", nargs="?", type=int, metavar="CONTEST_ID",
                        help="analyze your latest virtual contest in this contest (default: your recent ones)")
        ap.add_argument("--limit", type=int, default=5, help="recent virtual contests to analyze (default: 5)")
        ap.add_argument("--list", action="store_true", help="list saved reports instead")
    add_common_options(ap)
    return ap


def parse_args(argv=None):
    """Parse `gitgud [COMMAND] [options]`. The command must come first; config-file options
    are put before the command-line ones so the latter override them."""
    argv = sys.argv[1:] if argv is None else list(argv)
    command = "next"
    if argv and not argv[0].startswith("-"):
        if argv[0] not in COMMANDS:
            command_parser("next").error(
                f"unknown command {argv[0]!r}; choose from {', '.join(COMMANDS)}")
        command, argv = argv[0], argv[1:]
    if command == "mashup" and mashup.wants_report_help(argv):
        mashup.report_help().print_help()
        sys.exit()
    ap = command_parser(command)
    ap.set_defaults(command=command)
    if command == "config":
        return ap.parse_args(argv)  # The file may not exist or may contain invalid options.
    combined = config_args(ap, argv) + argv
    for token in combined:
        flag = token.split("=", 1)[0]
        if flag in RENAMED_FLAGS:
            ap.error(f"{flag} is gone; use `{RENAMED_FLAGS[flag]}` instead")
    args = ap.parse_args(combined)
    if command == "mashup":
        mashup.check_options(ap, args)
        if args.action == "note":
            args.text, args.confidence = parse_note(ap, args.values[1:], "gitgud mashup note B")
    if args.count < 1:
        ap.error("--count must be at least 1")
    if args.training_window < 0 or getattr(args, "days", 0) < 0:
        ap.error("--training-window and --days must be nonnegative")
    if command == "vc" and (args.limit < 1 or (args.contest_id is not None and args.contest_id < 1)):
        ap.error("--limit and CONTEST_ID must be positive")
    if command == "vc" and args.list and args.contest_id is not None:
        ap.error("--list shows saved reports; it doesn't take a CONTEST_ID")
    if args.note_reminder < 0 or getattr(args, "max_break", 0) < 0:
        ap.error("--note-reminder and --max-break must be nonnegative")
    if command in ("done", "log"):
        args.spent, args.felt = parse_report(ap, args.report)
    elif command == "give-up":
        args.spent, args.felt = args.time, None
    elif command == "note":
        args.text, args.confidence = parse_note(ap, args.note)
    return args


def parse_note(ap, words, command="gitgud note"):
    """(text, confidence or None) from `gitgud note TEXT [CONFIDENCE]` (or the words after the
    letter of `gitgud mashup note`); (None, None) without words, so that gitgud asks for them.
    More words mean the note wasn't quoted: refuse rather than guess which word is the confidence."""
    if not words:
        return None, None
    quote = f'put the note in quotes, e.g. {command} "maybe greedy by deadline" 60'
    if len(words) > 2:
        ap.error(f"too many words: {quote}")
    text = notes.clean(words[0])
    if not text:
        ap.error("the note is empty")
    if len(words) == 1:
        return text, None
    try:
        return text, notes.parse_confidence(words[1])
    except ValueError as error:
        ap.error(f"{error}; if it's part of the note, {quote}")


def parse_report(ap, words):
    """(seconds or None, feeling or None) from `gitgud done` arguments, in any order."""
    seconds = felt = None
    for word in words:
        if word.lower() in training.FEELINGS:
            if felt is not None:
                ap.error("give at most one feeling (easy, ok or hard)")
            felt = word.lower()
            continue
        if seconds is not None:
            ap.error(f"unexpected {word!r}: give at most one TIME and one FEEL (easy, ok or hard)")
        try:
            seconds = parse_duration(word)
        except argparse.ArgumentTypeError as error:
            ap.error(f"{word!r} is neither a feeling (easy, ok, hard) nor a time: {error}")
    return seconds, felt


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


def pick(args, tracker, unsolved, profile, suggestions, touched):
    """Suggest problems; the first becomes the active one. Returns it (or None).

    The problem most recently given up or skipped is not suggested again right away
    unless nothing else matches.
    """
    pool = unsolved
    previous = tracker.last_closed()
    if previous and previous["status"] in ("given_up", "replaced"):
        last = tracker.identify(previous["problem"])
        pool = [p for p in unsolved if tracker.identify(p) != last] or unsolved
    preferred = [p for p in pool if p["contestId"] in touched] if args.preserve_unseen else []
    selected = []
    for tier in ([preferred, pool] if preferred else [pool]):
        remaining = args.count - len(selected)
        if not remaining:
            break
        used = {tracker.identify(p) for p in selected}
        # Do not suggest both divisions' copies, including when falling back for --count.
        distinct = {}
        for p in tier:
            identity = tracker.identify(p)
            if identity not in used:
                distinct.setdefault(identity, p)
        choices = list(distinct.values())
        if args.smart:
            selected.extend(tracker.choose(choices, remaining, profile, suggestions))
        else:
            selected.extend(random.sample(choices, min(remaining, len(choices))))
    if not selected:
        print("No unsolved problems match your filters.")
        return None

    picked_at = now_ts()
    # The profile that asked for the problem is kept with it (active, session, suggestions), so
    # sessions can be told apart by profile later; nothing filters on it.
    chosen_with = {"profile": args.profile} if args.profile else {}
    active = {**selected[0], "picked_at": picked_at, **chosen_with}
    tracker.ensure_session(active)
    suggestions.extend({"picked_at": picked_at, **{f: p[f] for f in ("contestId", "index", "name", "rating")},
                        **chosen_with} for p in selected)
    for p in selected:
        print_problem(p, args)
        print()
    if args.smart and args.show_topics:
        print(render.terminal(training.topics_document(profile, terminal=True)) + "\n")
    print(f"Unsolved problems matching your filters: {len(unsolved)}")
    return active


def sync_tracker(args, handle, cache, problemset, contest_by_id, records):
    """Incrementally sync one handle, without closing sessions or picking a new problem."""
    verbose = not args.no_progress
    user = load_user(cache, handle)
    tracker = training.Tracker(user["training"], problemset["problems"], contest_by_id,
                               lambda p: problem_identity(p, contest_by_id), now_ts())
    if args.refresh_solved_cache:
        user["last_checked"] = 0
        tracker.data["submissions"].clear()
    since = user.get("last_checked", 0) if user.get("submission_format") == SUBMISSION_FORMAT else 0
    if not since:
        progress("reading your full submission history (only needed once)", verbose)
    user["last_checked"] = sync_submissions(handle, since, tracker.observe, verbose)
    user["submission_format"] = SUBMISSION_FORMAT
    tracker.now = now_ts()
    mashup.apply_history(tracker, records, handle)
    return user, tracker


# --- Native Codeforces mashups ---------------------------------------------

def generate_mashup(args, history):
    problemset, contests = load_catalog(not args.no_progress, refresh=args.refresh_catalog)
    contest_by_id = index_contests(contests)
    cache = load_json(USER_CACHE)
    notebooks = notes.load_store(NOTES_FILE)
    seen, touched = set(), Counter()
    for handle in args.participants:
        records = history.for_handle(handle)
        user, tracker = sync_tracker(args, handle, cache, problemset, contest_by_id, records)
        exposed, used, _ = mashup.exposure(user, tracker, records, notebooks.get(handle))
        seen.update(exposed)
        if args.preserve_unseen:
            touched.update(used)
    training.save_json(USER_CACHE, cache)
    bounds = min(lo for lo, _ in args.ranges), max(hi for _, hi in args.ranges)
    pool = build_candidates(problemset, contest_by_id, args, bounds)
    record = mashup.generate(args, pool, tracker.identify, round_categories, seen, touched, now_ts())
    history.records.append(record)
    history.save()  # a missing browser or interrupted tab must never cost the selection
    return record


def import_mashup(path, handle, history):
    """An offline import can still check shared tasks and recover source details from disk."""
    with open(path, encoding="utf-8") as source:
        manifest = mashup.decode_manifest(source.read(mashup.MAX_MANIFEST_BYTES + 1))
    cached = load_json(CATALOG_CACHE)
    contests = index_contests(cached.get("contests", []))
    problemset = cached.get("problemset", {})
    wanted = {training.key(p): p["letter"] for p in manifest["problems"]}
    originals, identities = {}, set()
    if problemset:
        counts = solved_counts(problemset)
        for p in problemset["problems"]:
            if "contestId" not in p or training.key(p) not in wanted:
                continue
            letter = wanted[training.key(p)]
            if letter in originals:
                continue
            identity = problem_identity(p, contests)
            if identity in identities:
                raise RuntimeError("this manifest contains two copies of a shared problem")
            identities.add(identity)
            originals[letter] = catalog_problem(p, contests.get(p["contestId"], {}), counts)
    record = history.import_manifest(manifest, handle, now_ts())
    record.setdefault("originals", originals)
    history.save()
    return record


def browse(url):
    """A freshly launched browser would otherwise inherit API credentials from the shell."""
    credentials = {name: os.environ.pop(name) for name in AUTH_ENV if name in os.environ}
    try:
        return webbrowser.open(url, new=2)
    except (OSError, webbrowser.Error):
        return False
    finally:
        os.environ.update(credentials)


def open_creator(record):
    if record["contest_id"]:
        raise RuntimeError("this mashup is already attached. Open it from Codeforces Gym.")
    url = mashup.CREATOR + mashup.FRAGMENT + mashup.encode_manifest(record["manifest"])
    if browse(url):
        print("Confirm creation on Codeforces, then start a native participation. "
              "Afterwards run `gitgud mashup report`.")
    else:
        print("Could not open the browser. Your selection is saved.")
    print("To recover, run `gitgud mashup open` or `gitgud mashup export mashup.json`.")


def sync_mashup_report(args, history, record):
    """(report, whether this run fetched it). A final report is reused without any request until
    `--refresh`, which also brings its later native submissions (upsolves) up to date."""
    handle = args.handle.lower()
    report = record["reports"].get(handle)
    if args.offline:
        if report is None:
            raise RuntimeError("no saved report yet. Run `gitgud mashup report` online first.")
        return report, False
    if report and report["finished"] and not report["pending"] and not args.refresh:
        return report, False
    api = private_api(not args.no_progress)
    if record["contest_id"] is None:
        history.attach(record, mashup_report.discover(record["manifest"], api))
    report = mashup_report.fetch(record, handle, api, now_ts, SUBMISSION_PAGE_SIZE)
    record["reports"][handle] = report
    history.save()
    return report, True


def mashup_practice(args, history, sync):
    """The practice log with attached mashups in original problem coordinates, for upsolves and
    resubmission. It reads the caches as the last run saved them (public upsolves arrive with any
    online gitgud command) and syncs the public history only when `sync(that log)` is true, never
    with --offline. The cached catalog is enough to match shared Div. 1/2 copies, so it is only
    downloaded when missing or with --refresh-catalog."""
    cached = load_json(CATALOG_CACHE)
    problemset, contests = cached.get("problemset") or {"problems": []}, cached.get("contests", [])
    cache = load_json(USER_CACHE)
    records = history.for_handle(args.handle)
    contest_by_id = index_contests(contests)
    user = load_user(cache, args.handle)
    tracker = training.Tracker(user["training"], problemset["problems"], contest_by_id,
                               lambda p: problem_identity(p, contest_by_id), now_ts())
    mashup.apply_history(tracker, records, args.handle)
    if args.offline or not sync(tracker):
        return tracker
    if not cached.get("problemset") or not contests or args.refresh_catalog:
        problemset, contests = load_catalog(not args.no_progress, refresh=args.refresh_catalog)
    _, tracker = sync_tracker(args, args.handle, cache, problemset, index_contests(contests), records)
    training.save_json(USER_CACHE, cache)
    return tracker


def resubmit(args, history, record, report):
    if not report["finished"] or report["pending"]:
        raise RuntimeError("wait for the contest to finish (or solve every problem) and for judging before resubmitting")
    # Today's public ACs decide what is missing, so the public history is always synced here.
    tracker = mashup_practice(args, history, lambda _: True)
    links = mashup_report.resubmission_links(record, tracker)
    if not links:
        native = any(s["verdict"] == "OK" for s in report["submissions"] + report.get("later_submissions", []))
        print("All accepted mashup problems already have a public AC." if native
              else "No accepted mashup submissions to resubmit.")
    for letter, source, submit in links:
        print(f"{letter}  Accepted solution  {source}\n   Submit manually    {submit}")
        if args.open:
            browse(source)
            browse(submit)


def saved_only(method, params=None, verbose=False):
    """Stands in for get_json with --offline: only what is already on disk can be used."""
    raise RuntimeError("not saved on this computer")


def run_mashup(args, history):
    """Local actions, including notes and recovery, don't even need a catalog refresh."""
    action, handle = args.action, args.handle.lower()
    if action == "generate":
        record = generate_mashup(args, history)
        print(mashup.status(record, handle))
        if not args.no_open:
            open_creator(record)
        return
    if action == "list":
        records = history.for_handle(handle)
        print(render.terminal(mashup.list_document(records, handle)) if records else "No saved mashups.")
        return
    if action == "import":
        record = import_mashup(args.values[0], handle, history)
        print(mashup.status(record, handle))
        return

    record = history.find(handle, args.local_id)
    manifest = record["manifest"]
    if action == "open":
        open_creator(record)
    elif action == "export":
        path = Path(args.values[0])
        if path.exists():
            raise RuntimeError(f"{path} already exists. Choose a new export filename.")
        training.save_json(path, manifest)
        print(f"Saved {path} for import on {mashup.CREATOR}. It contains the original problem codes.")
    elif action == "manual":
        print(mashup.CREATOR)
        print(f"{manifest['name']} | {manifest['durationMinutes']} minutes")
        for p in manifest["problems"]:
            print(f"{p['letter']}  {p['contestId']}{p['index']}")
    elif action == "note":
        letter = args.values[0].upper()
        if letter not in {p["letter"] for p in manifest["problems"]}:
            raise RuntimeError(f"this mashup has no problem {letter}")
        text, confidence = note_text(args)  # the letter is checked first: nobody types a note in vain
        if text:
            store, notebook = open_notebook(handle)
            print(notebook.add_mashup(manifest["id"], letter, text, confidence, now_ts()))
            training.save_json(NOTES_FILE, store)
    elif action == "attach":
        history.attach(record, int(args.values[0]))
        print(mashup.status(record, handle))
    elif action == "status":
        if args.refresh:
            sync_mashup_report(args, history, record)
        print(mashup.status(record, handle))
    elif action == "resubmit":
        resubmit(args, history, record, sync_mashup_report(args, history, record)[0])
    else:
        report, fetched = sync_mashup_report(args, history, record)
        # A run that already contacted Codeforces also looks for public upsolves of open letters.
        tracker = mashup_practice(args, history, lambda tracker: fetched and report["finished"]
                                  and mashup_report.open_letters(record, report, tracker))
        later = mashup_report.upsolves(record, report, tracker)
        notebook = open_notebook(handle)[1]
        final = report["finished"] and not report["pending"]
        data = virtual.ContestData(os.path.dirname(USER_CACHE), saved_only if args.offline else get_json,
                                   not args.no_progress)

        def build(terminal):
            comparison = ()
            if final and args.benchmark is not False:
                comparison = mashup_report.benchmark(manifest, report, handle, args.benchmark_range, data,
                                                     args.show_details, terminal, render.bar_style(args.bar_color),
                                                     required=bool(args.benchmark),
                                                     hidden=() if args.show_details
                                                     else mashup_report.open_letters(record, report, tracker))
                if not comparison:
                    progress("no data from the original rounds, so there is no comparison", not args.no_progress)
            return mashup_report.document(record, report, notebook.mashup_notes(manifest["id"]), later,
                                          args.show_details, args.show_topics, terminal, comparison)

        show_report(args, build)
        if args.benchmark and not final:
            raise RuntimeError("benchmarking is available once the contest finishes (or every problem is solved) and judging ends")


def run(args):
    """The single flow of every command: sync, close the active problem if it is finished (with
    --notes, a solve noticed by `next` / `start` gets its postmortem right away), then record / report / pick / start depending on
    `args.command`. Offline commands stop before any sync."""
    if args.command in OFFLINE_COMMANDS:
        run_offline(args)
        return
    history = mashup.History(Path(NOTES_FILE).with_name("mashups.json"))
    if args.command == "mashup":
        run_mashup(args, history)
        return
    if args.seed is not None:
        random.seed(args.seed)
    verbose = not args.no_progress
    command = args.command

    problemset, contests = load_catalog(verbose, refresh=args.refresh_catalog)
    contest_by_id = index_contests(contests)

    cache = load_json(USER_CACHE)
    records = history.for_handle(args.handle)
    user, tracker = sync_tracker(args, args.handle, cache, problemset, contest_by_id, records)
    identify = tracker.identify
    solved = set(tracker.first_accepts())

    active = user.get("active")
    active_solved = bool(active) and identify(active) in solved
    close_as = {"give-up": "given_up", "skip": "replaced"}.get(command)
    closed = tracker.update_active(active, already_solved=active_solved, close_as=close_as)
    if active_solved or closed:
        active = None
    # A solve noticed by `next` / `start` is wrapped up before anything new starts: in a terminal
    # with --notes, the postmortem comes right away, before the next problem is picked (`next`
    # then asks whether to pick one at all).
    wrap_up = (closed if args.notes and command in PICKING_COMMANDS and closed
               and closed["status"] == "solved" and notes.interactive() else None)
    if closed:
        message = training.closing_message(closed)
        if command in ("done", "give-up") and closed["status"] == "solved":
            message = message.split("\n")[0]  # the hint to run `gitgud done` is moot here
        print(message)
    elif close_as and not active:
        print(f"No active problem to {'give up' if command == 'give-up' else 'skip'}.")

    # `done` reports on the last solved or given-up problem even when a new one is active (plain
    # `gitgud` picks one in the run that notices an AC), until you submit to the new one: then
    # `done` must mean that one, which has no Accepted yet.
    previous = None
    if command == "done":
        previous = tracker.last_closed(("solved", "given_up"))
        if active and (tracker.ensure_session(active) or {}).get("attempts"):
            previous = None
    # With --notes, done / give-up end with a postmortem on the problem they report on.
    postmortem = None
    if args.notes and command in ("done", "give-up") and notes.interactive():
        postmortem = closed if command == "give-up" else previous
        if postmortem and postmortem["status"] not in ("solved", "given_up"):
            postmortem = None
    reported = command in ("done", "give-up") and (args.spent is not None or args.felt is not None)

    if command == "done" and active and not (previous and (reported or postmortem)):
        print(f"No Accepted submission on {active['contestId']}{active['index']} yet. "
              "Submit it on Codeforces, then run `gitgud done` again.")
    elif reported:
        if command == "done" or closed:
            print(tracker.record_report(args.spent, args.felt))
    elif command == "done" and not closed and not postmortem:
        print("No active problem; run `gitgud` for one.")

    if command in ("next", "show"):
        _, touched, reserved = mashup.exposure(user, tracker, records)
        unsolved = [p for p in build_candidates(problemset, contest_by_id, args)
                    if identify(p) not in solved and not mashup.has_problem(p, reserved, identify)]
    profile = (tracker.topic_profile(args.min_rating, args.max_rating, args.training_window)
               if (command == "next" and args.smart) or command == "topics" else {})

    if wrap_up:
        user["active"] = None
        training.save_json(USER_CACHE, cache)  # the solve is kept whatever happens during the questions
        run_postmortem(args.handle, wrap_up)

    if command == "next":
        if active:
            print("Your current problem (solve it, or run `gitgud give-up` / `gitgud skip`):")
            print_problem(active, args)
            if not active.get("chosen") and identify(active) not in {identify(p) for p in unsolved}:
                print("It doesn't match your current filters (picked with other options or profile?); "
                      "`gitgud skip` replaces it with one that does.")
            reminder = args.notes and open_notebook(args.handle)[1].reminder(active, tracker.now, args.note_reminder)
            if reminder:
                print(reminder)
        elif closed and notes.interactive() and not confirm("\nPick a new problem? [Y/n] "):
            print("No new problem for now. Run `gitgud` for one, or `gitgud start PROBLEM` to choose one yourself.")
        else:
            active = pick(args, tracker, unsolved, profile, user["suggestions"], touched)
    elif command == "start" and active:
        print(f"You already have a current problem, {active['contestId']}{active['index']}: solve it, or drop it "
              "with `gitgud give-up` / `gitgud skip`, then run `gitgud start` again.")
    elif command == "start":
        active = start_chosen(args, tracker, problemset, contest_by_id, solved)
    elif command == "show":
        print_active(active, args)
        print(f"Unsolved problems matching your filters: {len(unsolved)}")
    elif command == "log":
        print(tracker.log_solve(*args.problem, args.spent, args.felt))
    elif command == "solved":
        show_report(args, lambda terminal: solved_document(tracker, args.days, terminal,
                                                           render.bar_style(args.bar_color)))
    elif command == "stats":
        show_report(args, lambda terminal: tracker.stats_document(args.days, args.show_details, terminal))
    elif command == "topics":
        show_report(args, lambda terminal: training.topics_document(profile, terminal))
    elif command == "vc" and args.list:
        show_report(args, lambda terminal: virtual.history_document(tracker.data))
    elif command == "vc":
        progress("analyzing virtual contests; the first sync can take tens of seconds", verbose)
        reports = virtual.sync_virtuals(tracker, args.handle, get_json, os.path.dirname(USER_CACHE),
                                         contest_id=args.contest_id, limit=args.limit, verbose=verbose)
        for i, report in enumerate(reports):
            if i:
                print()
            show_report(args, lambda terminal: virtual.report_document(
                report, tracker.data.get("baseline", {}), args.show_topics, args.show_details, terminal))

    user["active"] = active
    training.save_json(USER_CACHE, cache)
    if postmortem:
        run_postmortem(args.handle, postmortem)


def show_report(args, build):
    """Print the document `build(terminal)` makes, as terminal text or Markdown (see REPORT_COMMANDS).
    The terminal flag lets a report shorten headers and leave out links."""
    fmt = getattr(args, "format", None) or render.auto_format()
    print(render.render(build(fmt == "terminal"), fmt))


def confirm(question):
    """Ask a yes/no question; Enter means yes, Ctrl-C / Ctrl-D mean no."""
    try:
        answer = input(question).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer in ("", "y", "yes")


def start_chosen(args, tracker, problemset, contest_by_id, solved):
    """`gitgud start PROBLEM`: make a problem the user chose the active one, exactly as if `next`
    had picked it (same session, notes, `done`, postmortem; the clock starts now), whatever the
    filters say. Returns the new active problem, or None after saying why it was refused.

    Refused for a problem already solved, and for one attempted in a contest or virtual contest:
    --smart already counts that attempt, and an upsolve must not turn it into a success.
    """
    contest_id, index = args.problem
    name = f"{contest_id}{index}"
    found = next((p for p in problemset["problems"]
                  if p.get("contestId") == contest_id and p.get("index") == index), None)
    if found is None:
        print(f"{name} isn't in the Codeforces problemset catalog (if it's brand new, "
              "try again with --refresh-catalog).")
        return None
    problem = catalog_problem(found, contest_by_id.get(contest_id, {}), solved_counts(problemset))
    identity = tracker.identify(problem)
    if identity in solved:
        print(f"You already solved {name}.")
        return None
    if tracker.attempted_in_contest(identity):
        print(f"Not started: you attempted {name} in a contest or virtual contest, which --smart already counts.")
        return None
    # `chosen` marks the session as the user's pick (shown in `stats`); `profile` as in pick().
    active = {**problem, "picked_at": now_ts(), "chosen": True,
              **({"profile": args.profile} if args.profile else {})}
    tracker.ensure_session(active)
    print("Your current problem (`gitgud note`, `gitgud done` and the rest work as usual):")
    print_problem(active, args)
    return active


def open_notebook(handle):
    """(the whole notes file, the Notebook of `handle` in it); save the former with save_json."""
    store = notes.load_store(NOTES_FILE)
    return store, notes.Notebook(store.setdefault(handle.lower(), {}))


def run_postmortem(handle, session):
    """Ask the postmortem questions on `session` and save the answers. Runs after the cache is
    saved, so time spent thinking about an answer can't hold back the rest of the run."""
    store, notebook = open_notebook(handle)
    answers = notes.ask_postmortem(session, notebook.sessions.get(session["id"]))
    if notebook.record_postmortem(session, answers):
        training.save_json(NOTES_FILE, store)
        print("Postmortem saved; `gitgud notes` shows it.")


def run_offline(args):
    """Config needs only its own file. Notes use the caches as the last run saved them."""
    if args.command == "config":
        run_config(args)
        return
    user = load_json(USER_CACHE).get(args.handle.lower(), {})
    store, notebook = open_notebook(args.handle)
    if args.command == "note":
        add_note(args, user.get("active"), store, notebook)
        return
    catalog = load_json(CATALOG_CACHE)
    contest_by_id = index_contests(catalog.get("contests", []))
    tracker = training.Tracker(user.get("training", {}), catalog.get("problemset", {}).get("problems", []), contest_by_id,
                               lambda p: problem_identity(p, contest_by_id), now_ts())
    found = notes.attempts(notebook, tracker, args.days)
    if args.format == "csv":
        notes.print_csv(found, args.max_break, args.show_details, args.show_topics)
    else:
        show_report(args, lambda terminal: notes.document(found, tracker.now, args.days, args.max_break,
                                                          args.show_details, args.show_topics, terminal))


def add_note(args, active, store, notebook):
    """`gitgud note`: add a note to the active problem as the cache has it, asking for the text
    when none was given."""
    if not active or not active.get("session_id") or not isinstance(active.get("picked_at"), int):
        print("No active problem to take notes on; run `gitgud` to get one.")
        return
    text, confidence = note_text(args)
    if text:
        print(notebook.add(active, text, confidence, now_ts()))
        training.save_json(NOTES_FILE, store)


def note_text(args):
    """(text, confidence) from the command line, else asked for, as `gitgud note` and
    `gitgud mashup note` both do. Says so and returns ("", None) when nothing was written."""
    if args.text is not None:
        return args.text, args.confidence
    try:
        text, confidence = notes.ask_note()
    except (EOFError, KeyboardInterrupt):
        print()
        text, confidence = "", None
    if not text:
        print("Nothing recorded.")
    return text, confidence


def main(argv=None):
    args = parse_args(argv)
    try:
        run(args)
    except (requests.RequestException, RuntimeError, OSError, ValueError) as error:
        sys.exit(f"gitgud: {error}")


if __name__ == "__main__":
    main()
