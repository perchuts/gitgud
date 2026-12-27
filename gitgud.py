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

import gitgud_artifacts as artifacts
import gitgud_coach as coach
import gitgud_contest_notes as contest_notes
import gitgud_digest as digest
import gitgud_hints as hints
import gitgud_mashup as mashup
import gitgud_mashup_report as mashup_report
import gitgud_notes as notes
import gitgud_receiver as receiver
import gitgud_render as render
import gitgud_skill as skill
import gitgud_training as training
import gitgud_virtual as virtual

API = "https://codeforces.com/api"
USER_AGENT = "gitgud-script/1.0"
AUTH_ENV = ("GITGUD_CF_KEY", "GITGUD_CF_SECRET")
SUBMISSION_PAGE_SIZE = 1000
BAR_WIDTH = 24  # the longest bar in `gitgud solved`, in characters
API_REQUEST_INTERVAL_SECONDS = 2.0  # Codeforces allows one request every two seconds.
CACHE_DIR = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache"), "gitgud")
USER_CACHE = os.path.join(CACHE_DIR, "solved_cache.json")
CATALOG_CACHE = os.path.join(CACHE_DIR, "catalog_cache.json")
# Earlier versions ignored XDG_CACHE_HOME. Until the configured folder has a practice log, the one they
# left in ~/.cache is read instead (see cache_text), so nobody loses sessions by having that variable
# set. Keyed by the real path: a test that patches USER_CACHE can never reach the user's own log.
OLDER_USER_CACHE = {USER_CACHE: os.path.join(os.path.expanduser("~"), ".cache", "gitgud", "solved_cache.json")}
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


def data_dir():
    return Path(NOTES_FILE).parent


def cache_dir():
    return Path(USER_CACHE).parent


def protected_dirs():
    return (data_dir(), cache_dir(), Path(CONFIG_FILE).parent)


def coaching_file():
    return data_dir() / "coaching.json"


def hints_file():
    return data_dir() / "hints.json"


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


def cache_text():
    """The practice log as it is on disk, "" if there is none (see OLDER_USER_CACHE)."""
    for path in (USER_CACHE, OLDER_USER_CACHE.get(USER_CACHE)):
        try:
            return Path(path).read_text(encoding="utf-8") if path else ""
        except FileNotFoundError:
            continue
    return ""


def parse_cache(text):
    try:
        return json.loads(text)
    except ValueError:  # missing or damaged: a cache starts over
        return {}


def load_cache():
    """(the practice log of every handle, the text it was read from). Pass both to save_cache."""
    text = cache_text()
    return parse_cache(text), text


def save_cache(cache, read):
    """Save what this run changed since it read the text `read`, keeping whatever another gitgud saved
    in the meantime (see training.merge_changes). Returns the `read` to pass to a later save."""
    with training.file_lock(USER_CACHE):
        text = cache_text()
        saved = cache
        if text != read:
            saved = training.merge_changes(parse_cache(read), cache, parse_cache(text))
            for user in saved.values():
                current = (user.get("active") or {}).get("session_id")
                for session in user.get("training", {}).get("sessions", []):
                    if session["status"] == "active" and session["id"] != current:
                        # Two runs picked at once. Only one problem is active, so the other is a skip.
                        session.update(status="replaced", ended_at=now_ts(),
                                       elapsed_seconds=max(0, now_ts() - session["started_at"]))
        training.save_json(USER_CACHE, saved)
    return json.dumps(cache)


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


def parse_contest(raw):
    """A contest ID, or "latest" (the newest participation)."""
    if raw == "latest":
        return raw
    if not raw.isdigit() or int(raw) < 1:
        raise argparse.ArgumentTypeError(f"{raw!r} is neither a positive CONTEST_ID nor latest")
    return int(raw)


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
    "vc": "virtual contest reports, and your notes while you play one (start, note, notes, finish)",
    "live": "live contest reports (official result, comparison with virtual contests), and your notes during a round",
    "mashup": "generate a blind native Codeforces mashup or review its results",
    "notes": "your practice notes and postmortems, to read or to save as Markdown or CSV (e.g. for an LLM)",
    "digest": "export structured training context for review or external AI agents (Markdown or JSON)",
    "coach": "inspect and record persistent coaching reviews and training objectives",
    "hint": "record, list, evaluate or confirm assistance received while solving",
    "statement": "manage locally captured problem statements",
    "code": "associate and snapshot local solution files for problems",
    "skill": "install, verify or uninstall the portable gitgud Agent Skill",
    "receiver": "save the statements of the problems you open in the browser by themselves (set up once)",
    "config": "open your defaults and profiles in your editor",
}
# Commands that can start a new active problem (and so wrap up a solve they notice first).
PICKING_COMMANDS = ("next", "start")
# Reports are gitgud_render documents: a terminal layout when printing to one, Markdown when piped
# (`--format` overrides; `mashup report` has its own). Other output is always the terminal layout.
REPORT_COMMANDS = ("stats", "solved", "topics", "vc", "live", "notes")
CONTEST_COMMANDS = {"vc": "virtual", "live": "live"}  # -> gitgud_virtual.KINDS
# What `gitgud vc` and `gitgud live` can do with the notes of a contest (see gitgud_contest_notes): action -> (arguments, help).
CONTEST_ACTIONS = {
    "start": ("CONTEST_ID", "open your notes on a contest, a little before or after it begins"),
    "note": ('[CONTEST_ID] PROBLEM ["TEXT" [CONF]]', "add one on problem A, C1... (it asks for what is missing); CONTEST_ID: also later, to upsolve"),
    "status": ("", "which contest is open, since when, and the notes per problem"),
    "notes": ("[CONTEST_ID] [PROBLEM]", "show them: the open contest's, else the latest one's"),
    "grade": ("[CONTEST_ID] [GRADES]", "say which ideas were correct, like 2+ 5-, to check your confidence; without GRADES, gitgud asks"),
    "finish": ("", "close them (optional: reports have the notes anyway, and nothing is deleted)"),
    "move": ("CONTEST_ID NEW_ID|vc|live", "file your latest notes on a contest under another one, after a mistake"),
}
REPORT_FORMATS = ("terminal", "markdown")
AGENT_FORMATS = ("terminal", "markdown", "json")
# Commands that only use the local files and never contact Codeforces (see run_offline; `digest --refresh` syncs read-only).
OFFLINE_COMMANDS = ("note", "notes", "config", "digest", "coach", "hint", "statement", "code", "skill", "receiver")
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
    # Each has a --no-... form, so that a caller can insist on no spoilers whatever the config file says.
    display.add_argument("--show-details", action=argparse.BooleanOptionalAction, default=False,
                         help="show problem ratings and solve counts (default: off)")
    display.add_argument("--show-topics", action=argparse.BooleanOptionalAction, default=False,
                         help="show problem tags and topic analysis (default: off)")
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

    workspace = ap.add_argument_group("workspace (optional defaults for statements and local solution files)")
    workspace.add_argument("--code-dir", metavar="DIR",
                           help="directory where solution files named like 1817C.cpp live")
    workspace.add_argument("--code-file", metavar="PATH",
                           help="default active solution file (e.g. ~/cp/sol.cpp), never used for closed sessions")
    workspace.add_argument("--statement-inbox", metavar="DIR",
                           help="folder to auto-ingest gitgud-statement-*.json downloads from (e.g. ~/Downloads)")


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
    if command == "skill":
        ap.epilog = "Manages the canonical Agent Skill in skills/gitgud/. No handle required."
        ap.add_argument("action", nargs="?", choices=("install", "status", "uninstall", "snippet"), default="status",
                        help="install, status (default), uninstall, or snippet (global instructions snippet)")
        ap.add_argument("--target", metavar="TARGETS",
                        help=f"comma-separated targets ({', '.join(skill.TARGETS)}; default: {', '.join(skill.DEFAULT_TARGETS)})")
        ap.add_argument("--dir", dest="custom_dir", metavar="DIR", help="install/check/uninstall in a custom skills directory")
        ap.add_argument("--copy", action="store_true", help="copy files instead of symlinking")
        ap.add_argument("--force", action="store_true", help="also replace an unrelated skill in the way, or (install and uninstall) discard "
                                                                  "your own edits to an installed copy")
        ap.add_argument("--format", choices=AGENT_FORMATS, help="terminal, markdown or json")
        return ap
    if command == "receiver":
        ap.epilog = "Works with userscripts/gitgud-statement.user.js. No handle required."
        ap.add_argument("action", nargs="?", choices=("install", "status", "uninstall"), default="status",
                        help="install (prints the code to paste into the script), status (default), or uninstall")
        ap.add_argument("--new-key", action="store_true", help="install: replace the secret key, disconnecting the script")
        ap.add_argument("--format", choices=AGENT_FORMATS, help="terminal, markdown or json")
        return ap
    if command == "mashup":
        mashup.add_options(ap)
    elif command == "digest":
        ap.add_argument("--days", type=int, default=digest.DEFAULT_OVERVIEW_DAYS,
                        help=f"days of history for overview digest (default: {digest.DEFAULT_OVERVIEW_DAYS}, 0 = all)")
        ap.add_argument("--limit", type=int, default=digest.DEFAULT_LIMIT,
                        help=f"max recent items per section in overview (default: {digest.DEFAULT_LIMIT})")
        ap.add_argument("--current", action="store_true", help="focused context for the active individual problem")
        ap.add_argument("--mashup", dest="mashup_selector", metavar="SELECTOR",
                        help="mashup selector: latest, latest-generated, latest-started, latest-finished, upsolving, ID or gym:ID")
        ap.add_argument("--problem", metavar="REF|LETTER",
                        help="problem ref (e.g. 1817C), or mashup letter (e.g. D) when combined with --mashup")
        ap.add_argument("--session", dest="session_id", metavar="ID", help="focused context for one session ID")
        ap.add_argument("--vc", dest="vc_contest_id", type=parse_contest, metavar="CONTEST_ID",
                        help="focused context for a virtual contest report, or for the latest one (latest)")
        ap.add_argument("--live", dest="live_contest_id", type=parse_contest, metavar="CONTEST_ID",
                        help="focused context for a live contest report, or for the latest one (latest)")
        ap.add_argument("--include-code", action="store_true", help="include linked/snapshotted local source code")
        ap.add_argument("--include-statement", action="store_true", help="include locally captured problem statement")
        ap.add_argument("--benchmark", action=argparse.BooleanOptionalAction, default=True,
                        help="include original-round benchmark for finished mashups (default: on)")
        ap.add_argument("--coaching", action=argparse.BooleanOptionalAction, default=True,
                        help="include saved coaching reviews and objectives; --no-coaching gives only the training evidence, "
                             "to assess it before reading earlier interpretations (default: on)")
        ap.add_argument("--refresh", action="store_true",
                        help="explicit read-only sync with Codeforces before building the digest")
        ap.add_argument("--offline", action="store_true", help="use only locally cached data (default)")
        ap.add_argument("--format", choices=AGENT_FORMATS, help="terminal, markdown or json")
    elif command == "coach":
        ap.usage = "%(prog)s [ACTION ...] [options]"
        ap.add_argument("action", nargs="*", metavar="ACTION",
                        help="summary (default), history, show ID, objectives, patterns, review add, "
                             "objective add, objective evaluate ID, objective update ID, objective sessions ID")
        ap.add_argument("--json-stdin", action="store_true", help="read structured JSON payload from stdin")
        ap.add_argument("--json-file", metavar="FILE", help="read structured JSON payload from FILE")
        ap.add_argument("--days", type=int, default=0, help="filter history to last DAYS days (0 = all)")
        ap.add_argument("--limit", type=int, default=20, help="max items returned (default: 20, 0 = all)")
        ap.add_argument("--theme", help="filter reviews by theme/keyword")
        ap.add_argument("--problem", help="filter reviews by problem code (e.g. 1817C)")
        ap.add_argument("--mashup", dest="mashup_id", help="filter reviews by mashup local ID")
        ap.add_argument("--active", action="store_true", help="list active objectives only")
        ap.add_argument("--proposed", action="store_true", help="list proposed objectives only")
        ap.add_argument("--due", action="store_true", help="list objectives due for evaluation")
        ap.add_argument("--all", dest="all_objectives", action="store_true", help="list objectives in all statuses")
        ap.add_argument("--status", choices=coach.OBJECTIVE_STATUSES, help="objective status filter or update target")
        ap.add_argument("--summary", help="review or evaluation summary")
        ap.add_argument("--scope", choices=coach.REVIEW_SCOPES, help="review scope kind")
        ap.add_argument("--scope-label", help="human label for review scope")
        ap.add_argument("--fact", action="append", default=[], help="observed fact (repeatable)")
        ap.add_argument("--interpretation", action="append", default=[], help="coach interpretation/hypothesis (repeatable)")
        ap.add_argument("--recommendation", action="append", default=[], help="actionable recommendation (repeatable)")
        ap.add_argument("--title", help="objective title")
        ap.add_argument("--description", help="objective description/rationale")
        ap.add_argument("--intervention", help="concrete behavior/intervention to practice")
        ap.add_argument("--success-criteria", help="measurable success criteria")
        ap.add_argument("--origin-review", help="originating review ID")
        ap.add_argument("--horizon-mashups", type=int, metavar="N", help="evaluate after next N finished mashups")
        ap.add_argument("--horizon-sessions", type=int, metavar="N", help="evaluate after next N finished sessions")
        ap.add_argument("--horizon-days", type=int, metavar="N", help="evaluate after N days")
        ap.add_argument("--agree", action="store_true", help="explicit user agreement to activate an objective")
        ap.add_argument("--verdict", choices=coach.EVALUATION_VERDICTS, help="objective evaluation verdict")
        ap.add_argument("--reason", help="reason for status change")
        ap.add_argument("--conclusion", help="final conclusion on closing an objective")
        ap.add_argument("--follow-up", help="follow-up action after evaluation")
        ap.add_argument("--source-agent", help="agent name (optional provenance)")
        ap.add_argument("--source-model", help="model name (optional provenance)")
        ap.add_argument("--idempotency-key", help="deduplication key for safe retries")
        ap.add_argument("--format", choices=AGENT_FORMATS, help="terminal, markdown or json")
    elif command == "hint":
        ap.add_argument("action", nargs="?", choices=("record", "list", "show", "evaluate", "confirm-independent", "track"),
                        default="list", help="record, list (default), show ID, evaluate ID, confirm-independent, or track")
        ap.add_argument("hint_id", nargs="?", metavar="ID", help="hint ID for show / evaluate")
        ap.add_argument("--level", type=int, choices=tuple(hints.HINT_LEVELS), help="hint intensity 1-5")
        ap.add_argument("--type", dest="category", choices=hints.HINT_CATEGORIES, default="conceptual",
                        help="assistance category (default: conceptual)")
        ap.add_argument("--phase", choices=hints.HINT_PHASES, help="solving, upsolve, or post_solve (auto-inferred if omitted)")
        ap.add_argument("--text", help="hint content or concise summary")
        ap.add_argument("--stdin", action="store_true", help="read hint text from stdin")
        ap.add_argument("--json-stdin", action="store_true", help="read structured JSON payload from stdin")
        ap.add_argument("--json-file", metavar="FILE", help="read structured JSON payload from FILE")
        ap.add_argument("--problem", help="problem ref (e.g. 1817C), or letter when combined with --mashup")
        ap.add_argument("--mashup", dest="mashup_selector", help="mashup selector or local ID")
        ap.add_argument("--session", dest="session_id", help="session ID")
        ap.add_argument("--code-snapshot", help="associated code snapshot ID")
        ap.add_argument("--source-agent", help="agent name")
        ap.add_argument("--source-model", help="model name")
        ap.add_argument("--idempotency-key", help="deduplication key for safe retries")
        ap.add_argument("--days", type=int, default=0, help="filter list to last DAYS days (0 = all)")
        ev = ap.add_mutually_exclusive_group()
        ev.add_argument("--helpful", action="store_true", help="mark hint helpful")
        ev.add_argument("--unhelpful", action="store_true", help="mark hint unhelpful")
        ev.add_argument("--too-revealing", action="store_true", help="mark hint too revealing")
        ev.add_argument("--clear", action="store_true", help="clear hint evaluation")
        ap.add_argument("--note", dest="eval_note", help="optional note when evaluating a hint")
        ap.add_argument("--format", choices=AGENT_FORMATS, help="terminal, markdown or json")
    elif command == "statement":
        ap.add_argument("action", nargs="?", choices=("show", "save", "import", "list"), default="list",
                        help="show, save, import [FILE|DIR], or list (default)")
        ap.add_argument("path", nargs="?", metavar="PATH", help="file or directory for import/save")
        ap.add_argument("--problem", help="problem ref (e.g. 1817C), or letter with --mashup")
        ap.add_argument("--mashup", dest="mashup_selector", help="mashup selector or local ID")
        ap.add_argument("--session", dest="session_id", help="session ID")
        ap.add_argument("--file", dest="source_file", metavar="FILE", help="read statement JSON or markdown from FILE")
        ap.add_argument("--stdin", action="store_true", help="read statement JSON or markdown from stdin")
        ap.add_argument("--clipboard", action="store_true", help="read statement JSON or markdown from clipboard")
        ap.add_argument("--title", help="optional title when saving plain markdown")
        ap.add_argument("--format", choices=AGENT_FORMATS, help="terminal, markdown or json")
    elif command == "code":
        ap.add_argument("action", nargs="?", choices=("link", "snapshot", "show", "list"), default="list",
                        help="link FILE, snapshot [FILE], show, or list (default)")
        ap.add_argument("path", nargs="?", metavar="FILE", help="solution file path for link/snapshot")
        ap.add_argument("--problem", help="problem ref (e.g. 1817C), or letter with --mashup")
        ap.add_argument("--mashup", dest="mashup_selector", help="mashup selector or local ID")
        ap.add_argument("--session", dest="session_id", help="session ID")
        ap.add_argument("--label", default="discussion",
                        help="snapshot label (e.g. current, discussion, rejected, accepted, upsolve)")
        ap.add_argument("--phase", choices=hints.HINT_PHASES, default="solving", help="solving, upsolve, or post_solve")
        ap.add_argument("--submission-id", type=int, help="user-claimed submission ID (stored as unverified)")
        ap.add_argument("--snapshot", dest="snapshot_id", metavar="ID", help="show a specific snapshot ID")
        ap.add_argument("--format", choices=AGENT_FORMATS, help="terminal, markdown or json")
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
    if command in CONTEST_COMMANDS:
        ap.usage = "%(prog)s [CONTEST_ID] [options]\n       %(prog)s ACTION [ARGS...] [options]"
        ap.description += "\n\nactions on your notes (all offline; nothing happens on Codeforces):\n" + "\n".join(
            f"  {f'{action} {arguments}':<42} {text}" for action, (arguments, text) in CONTEST_ACTIONS.items())
        ap.add_argument("words", nargs="*", metavar="CONTEST_ID | ACTION",
                        help=f"analyze your latest {CONTEST_COMMANDS[command]} participation in this contest (default: your recent ones); "
                             "or an action, see above")
        ap.add_argument("--limit", type=int, default=5, help=f"recent {CONTEST_COMMANDS[command]} contests to analyze (default: 5)")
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
    if command in ("config", "skill", "receiver"):
        return ap.parse_args(argv)  # No handle or valid config required.
    combined = config_args(ap, argv) + argv
    for token in combined:
        flag = token.split("=", 1)[0]
        if flag in RENAMED_FLAGS:
            ap.error(f"{flag} is gone; use `{RENAMED_FLAGS[flag]}` instead")
    args = ap.parse_args(combined)
    if command == "mashup":
        mashup.check_options(ap, args)
        if args.action == "note":
            named = f"{args.gym_id} " if args.gym_id is not None else ""
            args.text, args.confidence = parse_note(ap, args.values[1:], f"gitgud mashup note {named}{args.values[0].upper()}")
        elif args.action == "grade":
            args.grades = " ".join(args.values)  # note_grades checks them, knowing how many notes there are
    elif command == "digest":
        if args.refresh and args.offline:
            ap.error("--refresh and --offline can't be used together")
        scopes = sum(bool(x) for x in (args.current, args.mashup_selector, args.session_id, args.vc_contest_id is not None,
                                        args.live_contest_id is not None,
                                        args.problem is not None and not args.mashup_selector))
        if scopes > 1:
            ap.error("choose at most one scope: --current, --mashup, --problem, --session, --vc, or --live")
        if args.limit < 1:
            ap.error("--limit must be at least 1")
    elif command == "coach":
        if args.json_stdin and args.json_file:
            ap.error("use either --json-stdin or --json-file, not both")
        if args.limit < 0:
            ap.error("--limit must be nonnegative")
    elif command == "hint":
        if args.json_stdin and args.json_file:
            ap.error("use either --json-stdin or --json-file, not both")
        if args.action in ("show", "evaluate") and not args.hint_id:
            ap.error(f"usage: gitgud hint {args.action} HINT_ID")
        if args.action == "evaluate" and not (args.helpful or args.unhelpful or args.too_revealing or args.clear):
            ap.error("pass one of --helpful, --unhelpful, --too-revealing, or --clear")
    elif command == "code":
        if args.action == "link" and not args.path:
            ap.error("usage: gitgud code link FILE [target options]")
    if args.count < 1:
        ap.error("--count must be at least 1")
    if args.training_window < 0 or getattr(args, "days", 0) < 0:
        ap.error("--training-window and --days must be nonnegative")
    if command in CONTEST_COMMANDS:
        if args.limit < 1:
            ap.error("--limit must be positive")
        if args.list and args.words:
            ap.error("--list shows saved reports; it doesn't take a CONTEST_ID or an action")
        parse_contest_words(ap, args)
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


def parse_contest_words(ap, args):
    """What `gitgud vc` / `gitgud live` is asked for: a report (args.action is None) on args.contest_id or on the recent
    contests, or one of CONTEST_ACTIONS with its arguments."""
    words = list(args.words)
    args.action = words.pop(0) if words and words[0] in CONTEST_ACTIONS else None
    args.contest_id = args.index = args.text = args.confidence = args.grades = args.moved_to = None
    command = f"gitgud {args.command}" + (f" {args.action}" if args.action else "")

    def contest(word):
        if not word.isascii() or not word.isdigit() or int(word) < 1:
            ap.error(f"{word!r} isn't a CONTEST_ID, the number in the contest's address"
                     + ("" if args.action else f", nor an action ({', '.join(CONTEST_ACTIONS)})"))
        return int(word)

    def problem(word):
        if not word.isascii() or not mashup.ORIGINAL_INDEX.fullmatch(word.upper()):
            ap.error(f"{word!r} isn't a problem of the contest: write only its letter, and its number if it has one, like C or D1")
        return word.upper()

    def expect(counts):
        if len(words) not in counts:
            ap.error(f"usage: {command} {CONTEST_ACTIONS[args.action][0] if args.action else '[CONTEST_ID]'}".rstrip())

    if args.action in ("note", "notes", "grade") and words:  # they can name a contest first
        together = re.fullmatch(r"([0-9]+)([A-Za-z].*)", words[0])
        if together and args.action != "grade":
            words[:1] = together.groups()  # 2229C is problem C of 2229
        if words[0].isdigit():
            args.contest_id = contest(words.pop(0))
    if args.action == "note":
        if not words:
            expect((1,))
        args.index = problem(words[0])
        named = f"{args.contest_id} " if args.contest_id else ""
        args.text, args.confidence = parse_note(ap, words[1:], f"{command} {named}{args.index}")
    elif args.action == "notes":
        if words:
            args.index = problem(words.pop(0))
        expect((0,))
    elif args.action == "grade":
        args.grades = " ".join(words)
        try:
            notes.parse_grades(args.grades, sys.maxsize)  # how many notes there are is only known later
        except ValueError as error:
            ap.error(str(error))
    elif args.action == "move":
        expect((2,))
        args.contest_id = contest(words[0])
        args.moved_to = ((CONTEST_COMMANDS[words[1]], args.contest_id) if words[1] in CONTEST_COMMANDS
                         else (CONTEST_COMMANDS[args.command], contest(words[1])))
    elif args.action in ("status", "finish"):
        expect((0,))
    else:
        expect((1,) if args.action == "start" else (0, 1))
        args.contest_id = contest(words[0]) if words else None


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
    """Return the cache entry for `handle`, dropping fields older versions stored. A new entry gets
    `created_at`: its log can't say anything about practice before then (the cache may have been
    cleared), which is how coaching objectives know that their evidence is incomplete."""
    user = cache.setdefault(handle.lower(), {"created_at": now_ts()})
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


def sync_tracker(args, handle, problemset, contest_by_id, records):
    """Incrementally sync one handle, without closing sessions or picking a new problem. Returns
    (cache, read, user, tracker); save_cache(cache, read) keeps the result.

    The network comes first and the practice log is read after it, so the seconds (or minutes, for a
    full history) spent waiting never leave this run working on an outdated log.
    """
    verbose = not args.no_progress
    user = load_user(load_cache()[0], handle)
    since = user.get("last_checked", 0) if user.get("submission_format") == SUBMISSION_FORMAT else 0
    if args.refresh_solved_cache:
        since = 0
    if not since:
        progress("reading your full submission history (only needed once)", verbose)
    fetched = []
    newest = sync_submissions(handle, since, fetched.extend, verbose)

    cache, read = load_cache()
    user = load_user(cache, handle)
    tracker = training.Tracker(user["training"], problemset["problems"], contest_by_id,
                               lambda p: problem_identity(p, contest_by_id), now_ts())
    if args.refresh_solved_cache:
        tracker.data["submissions"].clear()
    tracker.observe(fetched)
    user["last_checked"] = newest if args.refresh_solved_cache else max(newest, user.get("last_checked", 0))
    user["submission_format"] = SUBMISSION_FORMAT
    user["submissions_synced_at"] = now_ts()
    mashup.apply_history(tracker, records, handle)
    return cache, read, user, tracker


# --- Native Codeforces mashups ---------------------------------------------

def generate_mashup(args, history):
    problemset, contests = load_catalog(not args.no_progress, refresh=args.refresh_catalog)
    contest_by_id = index_contests(contests)
    notebooks = notes.load_store(NOTES_FILE)
    seen, touched = set(), Counter()
    for handle in args.participants:
        records = history.for_handle(handle)
        cache, read, user, tracker = sync_tracker(args, handle, problemset, contest_by_id, records)
        save_cache(cache, read)
        exposed, used, _ = mashup.exposure(user, tracker, records, notebooks.get(handle))
        seen.update(exposed)
        if args.preserve_unseen:
            touched.update(used)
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


def sync_mashup_report(args, history, record, api=None):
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
    api = api or private_api(not args.no_progress)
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
    records = history.for_handle(args.handle)
    contest_by_id = index_contests(contests)
    user = load_user(load_cache()[0], args.handle)
    tracker = training.Tracker(user["training"], problemset["problems"], contest_by_id,
                               lambda p: problem_identity(p, contest_by_id), now_ts())
    mashup.apply_history(tracker, records, args.handle)
    if args.offline or not sync(tracker):
        return tracker
    if not cached.get("problemset") or not contests or args.refresh_catalog:
        problemset, contests = load_catalog(not args.no_progress, refresh=args.refresh_catalog)
    cache, read, _, tracker = sync_tracker(args, args.handle, problemset, index_contests(contests), records)
    save_cache(cache, read)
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

    record = history.find(handle, args.local_id, args.gym_id)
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
            with training.file_lock(NOTES_FILE):
                store, notebook = open_notebook(handle)
                # Which mashup, because without its ID the note went to the latest one, maybe not the one it is about.
                print(f"{notebook.add_mashup(manifest['id'], letter, text, confidence, now_ts())}\nMashup {mashup.status(record, handle)}")
                training.save_json(NOTES_FILE, store)
    elif action == "grade":
        grade_mashup(args, history, record)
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
        hint_store = hints.load_store(hints_file())
        shown = digest.SpoilerFilter([record], handle.lower(), tracker, None, args.show_details)
        mashup_hints = [shown.hint(h) for h in hints.find_hints(hint_store, handle, mashup_id=manifest["id"])]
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
                                          args.show_details, args.show_topics, terminal, comparison,
                                          hints=mashup_hints)

        show_report(args, build)
        if args.benchmark and not final:
            raise RuntimeError("benchmarking is available once the contest finishes (or every problem is solved) and judging ends")


def grade_mashup(args, history, record):
    """`gitgud mashup grade`: the user says which ideas were correct, offline, by the numbers of the notes. Unless a mashup was
    named, it is the latest one with notes: the next one may have been generated already."""
    handle = args.handle.lower()
    notebook = open_notebook(handle)[1]
    if args.local_id is None and args.gym_id is None:
        record = next((r for r in reversed(history.for_handle(handle)) if notebook.mashup_notes(r["manifest"]["id"])), record)
    local_id, label = record["manifest"]["id"], mashup.label(record)
    seen = notebook.mashup_notes(local_id)
    if not seen:
        raise training.NotFoundError(f"you have no notes on {label}.")
    if not args.grades:
        show_report(args, lambda _: mashup_report.notes_document(label, seen))
    grades = note_grades(args.grades, seen)
    if grades:
        print(training.update_json_file(NOTES_FILE, notes.load_store, lambda store: notes.record_grades(
            notes.Notebook(store.setdefault(handle, {})).mashup_notes(local_id), seen, grades, label)))


def run(args):
    """The single flow of every command: sync, close the active problem if it is finished (with
    --notes, a solve noticed by `next` / `start` gets its postmortem right away), then record / report / pick / start depending on
    `args.command`. Offline commands stop before any sync."""
    if args.command in OFFLINE_COMMANDS:
        run_offline(args)
        return
    if args.command in CONTEST_COMMANDS and args.action:
        run_contest_notes(args)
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

    records = history.for_handle(args.handle)
    cache, read, user, tracker = sync_tracker(args, args.handle, problemset, contest_by_id, records)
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
        if closed["status"] in ("solved", "given_up"):
            artifacts.maybe_auto_snapshot(
                data_dir(), args.handle, {"kind": "session", "session_id": closed["id"], "problem": closed["problem"]},
                trigger="done" if closed["status"] == "solved" else "give-up", phase="solving", now=now_ts(),
                code_file=getattr(args, "code_file", None), protected=protected_dirs(),
                **code_owner(session_target(closed), {"session": closed}, tracker),
            )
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
        read = save_cache(cache, read)  # the solve is kept whatever happens during the questions
        run_postmortem(args.handle, wrap_up, identify)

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
        hint_store = hints.load_store(hints_file())
        window_sessions = tracker.practice_sessions()
        if args.days:
            window_sessions = [s for s in window_sessions if s.get("ended_at", tracker.now) >= tracker.now - args.days * training.DAY]
        assist = hints.assistance_stats(window_sessions, hint_store, args.handle, tracker.identify)
        show_report(args, lambda terminal: tracker.stats_document(args.days, args.show_details, terminal, assistance=assist))
    elif command == "topics":
        show_report(args, lambda terminal: training.topics_document(profile, terminal))
    elif command in CONTEST_COMMANDS and args.list:
        show_report(args, lambda terminal: virtual.history_document(tracker.data, CONTEST_COMMANDS[command], tracker.now))
    elif command in CONTEST_COMMANDS:
        progress("analyzing contests; the first sync can take tens of seconds", verbose)
        kind = CONTEST_COMMANDS[command]
        reports = virtual.sync_contests(tracker, args.handle, get_json, os.path.dirname(USER_CACHE), kind,
                                         contest_id=args.contest_id, limit=args.limit, verbose=verbose)
        notebook, helped = own_records(args.handle)
        for i, report in enumerate(reports):
            if i:
                print()
            found = contest_notes.evidence(notebook, tracker, kind, report["contestId"], report, helped)
            show_report(args, lambda terminal: virtual.report_document(
                report, tracker.data.get("baseline", {}), args.show_topics, args.show_details, terminal,
                virtual.live_vs_virtual(tracker.data, tracker.now))
                + contest_notes.blocks(found, kind, report["contestId"]))
        if not reports and args.contest_id is not None and contest_notes.ContestNotes(notebook, kind).noted(args.contest_id):
            print(f"Your notes on it are saved: `gitgud {command} notes {args.contest_id}`. If it isn't the contest you played, "
                  f"`gitgud {command} move {args.contest_id} CONTEST_ID` corrects it.")

    user["active"] = active
    save_cache(cache, read)
    if postmortem:
        run_postmortem(args.handle, postmortem, identify)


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


def own_records(handle):
    """(the Notebook, the recorded hints) of `handle` for a contest report, which doesn't depend on them: if a file can't be read,
    say so and go on without it."""
    found = []
    for name, read, nothing in (("notes", lambda: open_notebook(handle)[1], notes.Notebook({})),
                                ("recorded hints", lambda: hints.mine(hints.load_store(hints_file()), handle)["hints"], [])):
        try:
            found.append(read())
        except (RuntimeError, OSError) as error:  # damaged, or it can't be opened
            print(f"gitgud: {error}. The report is shown without your {name}.", file=sys.stderr)
            found.append(nothing)
    return found


def run_postmortem(handle, session, identify=None):
    """Ask the postmortem questions on `session` and save the answers. Runs after the cache is
    saved, so time spent thinking about an answer can't hold back the rest of the run. Nothing is locked
    while the user thinks either: the notes are read again to store the answers, so a note written in
    another terminal meanwhile is kept."""
    notebook = open_notebook(handle)[1]
    record = hints.mine(hints.load_store(hints_file()), handle)
    session_hints = hints.of_session(record["hints"], session, identify)
    can_confirm = (session.get("status") == "solved" and record["tracking_since"] is not None
                   and not any(hints.phase_in(h, session) == "solving" for h in session_hints)
                   and f"session|{session['id']}" not in record["confirmations"])
    answers = notes.ask_postmortem(session, notebook.sessions.get(session["id"]), hints=session_hints,
                                   confirm_independent=can_confirm)
    hint_grades = answers.pop("hint_grades", None) or {}
    confirm_indep = answers.pop("confirm_independent", False)
    with training.file_lock(NOTES_FILE):
        store, notebook = open_notebook(handle)
        changed = notebook.record_postmortem(session, answers)
        if changed:
            training.save_json(NOTES_FILE, store)
    for hid, verdict in hint_grades.items():
        hints.evaluate_hint(hints_file(), handle, hid, verdict, None, now_ts())
        changed = True
    if confirm_indep:
        hints.confirm_independent(hints_file(), handle, session_target(session), now_ts(), session, identify)
        changed = True
    if changed:
        print("Postmortem saved; `gitgud notes` shows it.")


def emit_agent(args, payload, build_doc):
    """Print JSON directly from the structured payload, or render the document for terminal/Markdown."""
    if getattr(args, "format", None) == "json":
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return
    show_report(args, build_doc)


def read_json_input(args):
    if getattr(args, "json_stdin", False):
        raw = sys.stdin.read()
    elif getattr(args, "json_file", None):
        try:
            raw = Path(args.json_file).expanduser().read_text(encoding="utf-8")
        except OSError as error:
            raise training.NotFoundError(f"could not read {args.json_file}: {error}") from error
    else:
        return None
    try:
        data = json.loads(raw)
    except ValueError as error:
        raise training.ValidationError(f"invalid JSON input: {error}") from error
    if not isinstance(data, dict):
        raise training.ValidationError("JSON input must be a JSON object")
    return data


def read_clipboard():
    for cmd in (["wl-paste", "--no-newline"], ["xclip", "-selection", "clipboard", "-o"],
                ["xsel", "--clipboard", "--output"], ["pbpaste"]):
        if shutil.which(cmd[0]):
            result = subprocess.run(cmd, capture_output=True, text=True)
            if result.returncode == 0:
                return result.stdout
    raise training.NotFoundError("no clipboard tool found (install wl-paste, xclip, xsel or pbpaste, or use --stdin/--file)")


def load_offline_state(args):
    """Load local caches and durable stores without contacting Codeforces."""
    handle = args.handle.lower()
    catalog = load_json(CATALOG_CACHE)
    problemset = catalog.get("problemset") or {"problems": [], "problemStatistics": []}
    contests = catalog.get("contests", [])
    contest_by_id = index_contests(contests)
    user = load_user(load_cache()[0], handle)
    history = mashup.History(data_dir() / "mashups.json")
    records = history.for_handle(handle)
    tracker = training.Tracker(user["training"], problemset.get("problems", []), contest_by_id,
                               lambda p: problem_identity(p, contest_by_id), now_ts())
    mashup.apply_history(tracker, records, handle)
    notebook = open_notebook(handle)[1]
    return catalog, user, tracker, history, records, notebook


def resolve_cli_target(args, user, tracker, records):
    """Resolve target flags (--mashup/--problem/--session, else active session) into (target_dict, meta).

    `--problem REF` means the practice session on that problem when there is one (the active one, else the
    latest), so whatever is recorded that way lands where plain `gitgud hint` / `gitgud code` would put it.
    """
    handle = args.handle.lower()
    if getattr(args, "mashup_selector", None):
        record = digest.resolve_mashup(records, handle, args.mashup_selector, tracker)
        if not args.problem:
            raise training.ValidationError("specify the mashup problem letter with --problem LETTER")
        letter = args.problem.strip().upper()
        if letter not in [p["letter"] for p in record["manifest"]["problems"]]:
            raise training.NotFoundError(f"mashup {record['manifest']['id']} has no problem {letter}")
        target = {"kind": "mashup", "mashup_id": record["manifest"]["id"], "letter": letter}
        return target, target_meta(target, user, tracker, records, handle)
    if getattr(args, "session_id", None):
        sid = args.session_id
        session = next((s for s in tracker.data["sessions"] if s["id"] == sid), None)
        if session is None:
            matches = [s for s in tracker.data["sessions"] if len(sid) >= 6 and s["id"].startswith(sid)]
            if len(matches) == 1:
                session = matches[0]
            elif len(matches) > 1:
                raise training.ValidationError(f"session ID prefix {sid!r} is ambiguous")
            else:
                raise training.NotFoundError(f"no session matching {sid!r}")
        target = session_target(session)
        return target, target_meta(target, user, tracker, records, handle)
    if getattr(args, "problem", None):
        try:
            p = tracker.problem_by_code(*parse_problem_ref(args.problem))
        except argparse.ArgumentTypeError as error:
            raise training.ValidationError(str(error)) from error
        found = tracker.sessions_on(p)
        current = (user.get("active") or {}).get("session_id")
        target = (session_target(next((s for s in found if s["id"] == current), found[-1])) if found
                  else {"kind": "problem", "problem": {f: p[f] for f in ("contestId", "index", "name") if p.get(f)}})
        return target, {**target_meta(target, user, tracker, records, handle), "problem": p,
                        "session_ids": {s["id"] for s in found}}
    active = user.get("active")
    if active and active.get("session_id"):
        target = {"kind": "session", "session_id": active["session_id"], "problem": active}
        return target, target_meta(target, user, tracker, records, handle)
    raise training.NotFoundError("no active problem; pass --session ID, --problem REF or --mashup SELECTOR --problem LETTER")


def session_target(session):
    return {"kind": "session", "session_id": session["id"], "problem": session["problem"]}


def target_meta(target, user, tracker, records, handle):
    """What is known locally about a target, also one given in a JSON payload: its session as the synced
    submissions have it ("active" if it is the current one), or its mashup record, report and letter."""
    if target.get("kind") == "mashup":
        record = next((r for r in records if r["manifest"]["id"] == target.get("mashup_id")), None)
        return {"record": record, "report": record and record["reports"].get(handle), "letter": target.get("letter")}
    if target.get("kind") != "session":
        return {"problem": target.get("problem")}
    active = user.get("active") or {}
    session = next((s for s in tracker.data["sessions"] if s["id"] == target.get("session_id")), None)
    is_active = bool(active) and active.get("session_id") == target.get("session_id")
    if session is None and is_active:
        session = {"id": active["session_id"], "problem": active, "started_at": active.get("picked_at", now_ts()),
                   "status": "active"}
    return {"session": tracker.live_session(session), "active": is_active} if session else {}


def solved_target(meta, tracker, handle):
    """Whether the synced submissions have an AC on a target (see target_meta)."""
    if meta.get("session"):
        return meta["session"]["status"] in ("solved", "already_solved", "logged") or bool(meta["session"].get("solved_at"))
    report = meta.get("report")
    if meta.get("record"):
        return bool(report) and (report["problems"].get(meta["letter"], {}).get("solved", False) or bool(
            mashup_report.upsolves(meta["record"], report, tracker)["letters"].get(meta["letter"], {}).get("solved_at")))
    p = meta.get("problem")
    return bool(p) and tracker.identify(p) in tracker.first_accepts()


def inferred_phase(meta, tracker, handle):
    """The phase of help given now: help after the AC never made the solve easier."""
    if solved_target(meta, tracker, handle):
        return "post_solve"
    over = (meta.get("session") or {}).get("status") == "given_up" or (meta.get("report") or {}).get("finished")
    return "upsolve" if over else "solving"


def code_owner(target, meta, tracker):
    """Whose files count as this target's (gitgud_artifacts), and when it was worked on: the arguments
    code_context and maybe_auto_snapshot share."""
    session, report = meta.get("session"), meta.get("report")
    if target["kind"] == "mashup":
        over = report and report.get("finished")
        return {"closed_at": report["started_at"] + report["duration_seconds"] if over else None}
    p = target["problem"] if session else meta["problem"]
    ids = meta.get("session_ids") or ({session["id"]} if session else set())
    return {"belongs": artifacts.problem_targets(p, ids, tracker.identify),
            "opened_at": session["started_at"] if session else None,
            "closed_at": (session.get("solved_at") or session.get("ended_at")) if session else None}


def hidden_letter(target, meta, show_details):
    """A mashup letter's original problem, and so its files' names, stays hidden until the contest is over
    and the user asks for details."""
    finished = bool(meta.get("report") and meta["report"].get("finished"))
    return target["kind"] == "mashup" and not (finished and show_details)


def hidden_statement(records, handle, show_details):
    """key -> whether a cached statement's title would name a blind letter's original problem. A Gym page
    that no saved mashup claims may be one that isn't attached yet."""
    def hidden(key):
        kind, owner, _ = key.split("_")
        if kind == "cf":
            return False
        record = next((r for r in records if owner in (r["manifest"]["id"], str(r["contest_id"]))), None)
        finished = record is None or bool((record["reports"].get(handle) or {}).get("finished"))
        return not (show_details and finished)
    return hidden


def refresh_mashups(args, history, records, tracker):
    """`digest --mashup SELECTOR --refresh`: sync the mashup the selector means. What it means can depend on
    results that aren't synced yet (a contest that just ended), so for latest-started / latest-finished /
    upsolving the ones without a final report are tried first, newest first, past any that was never
    started, until one matches. Returns what couldn't be synced, for freshness.unavailable: saved results
    are still worth showing, as long as it says that they are old."""
    handle = args.handle.lower()
    selector = args.mashup_selector.strip().lower()
    failed, synced, api = {}, set(), None

    def sync(record):
        nonlocal api
        mid = record["manifest"]["id"]
        if mid in synced or mid in failed:
            return
        try:
            api = api or remember_gym_list(private_api(not args.no_progress))
            sync_mashup_report(args, history, record, api)
            synced.add(mid)
        except (requests.RequestException, RuntimeError, ValueError) as error:
            failed[mid] = str(error)

    if selector in ("latest-started", "latest-finished", "upsolving", "latest-upsolving"):
        for record in reversed(records):
            report = record["reports"].get(handle)
            if report and report["finished"] and not report["pending"]:
                continue
            sync(record)
            report = record["reports"].get(handle)
            if report and (report["finished"] or selector == "latest-started"):
                break
    mashup.apply_history(tracker, records, handle)
    try:
        selected = digest.resolve_mashup(records, handle, args.mashup_selector, tracker)
    except training.NotFoundError as error:
        reasons = "; ".join(dict.fromkeys(failed.values()))
        raise training.NotFoundError(f"{error}" + (f" (syncing failed: {reasons})" if reasons else "")) from error
    sync(selected)
    # A failure on an older mashup than the one shown says nothing about it.
    relevant = [r for r in records if r["manifest"]["id"] in failed and r["created_at"] >= selected["created_at"]]
    saved = selected["reports"].get(handle)
    return [{"component": f"mashup_sync:{r['manifest']['id']}",
             "reason": failed[r["manifest"]["id"]] + (f" (showing the results saved {training.date_label(saved['synced_at'])})"
                                                      if r is selected and saved else ""),
             "recovery": "verify Codeforces API credentials and that a timed participation was started"} for r in relevant]


def refresh_contest(args, tracker, notebook):
    """`digest --vc / --live CONTEST --refresh`: bring that report up to date, as `gitgud vc` / `gitgud live` do, but
    without closing a solved active problem. Returns what couldn't be synced, if an older report or notes on the contest (see
    ContestNotes.without_report) can be shown. Without either it raises, and "you didn't take part" isn't the same error as
    "Codeforces didn't answer"."""
    kind, wanted = ("virtual", args.vc_contest_id) if args.vc_contest_id is not None else ("live", args.live_contest_id)
    said, contest_id = [], None if wanted == "latest" else wanted
    if virtual.sync_contests(tracker, args.handle, get_json, os.path.dirname(USER_CACHE), kind, contest_id, limit=1,
                             verbose=not args.no_progress, say=said.append):
        return []
    saved = any(wanted in ("latest", r["contestId"]) for r in virtual.saved_reports(tracker.data, kind))
    if not saved and not contest_notes.ContestNotes(notebook, kind).without_report(tracker, contest_id):
        failed = virtual.participations(tracker, kind, contest_id)
        raise (training.ApiError if failed else training.NotFoundError)(" ".join(said))
    return [{"component": f"contest_sync:{wanted}", "reason": " ".join(said) + f" (showing {'the saved report' if saved else 'your notes'})",
             "recovery": "check the connection and the contest ID, then retry"}]


def remember_gym_list(api):
    """`api`, asking for the user's Gym contests only once: looking for several mashups in the same list
    needs no request each, and Codeforces allows one every two seconds."""
    listing = None

    def call(method, params):
        nonlocal listing
        if method != "contest.list":
            return api(method, params)
        listing = listing if listing is not None else api(method, params)
        return listing
    return call


def run_digest(args):
    handle = args.handle.lower()
    mode = "cached"
    unavailable = []
    if args.include_statement and getattr(args, "statement_inbox", None):
        inbox = Path(args.statement_inbox).expanduser()
        if inbox.is_dir():
            ingested = artifacts.ingest_inbox(cache_dir(), inbox, now_ts())
            for bad in ingested["invalid"]:
                unavailable.append({"component": f"statement_inbox:{bad['file']}", "reason": bad["reason"],
                                    "recovery": "re-capture the statement from Codeforces"})
    catalog, user, tracker, history, records, notebook = load_offline_state(args)
    if args.refresh:
        try:
            problemset, contests = load_catalog(not args.no_progress, refresh=args.refresh_catalog)
            contest_by_id = index_contests(contests)
            cache, read, user, tracker = sync_tracker(args, handle, problemset, contest_by_id, records)
            try:
                if args.vc_contest_id is not None or args.live_contest_id is not None:
                    unavailable += refresh_contest(args, tracker, notebook)
            finally:
                save_cache(cache, read)  # the submissions are news, whatever became of the contest
        except (requests.RequestException, RuntimeError, ValueError) as error:
            if isinstance(error, training.GitgudError):
                raise
            raise training.ApiError(str(error)) from error
        catalog = load_json(CATALOG_CACHE)
        if args.mashup_selector:
            unavailable += refresh_mashups(args, history, records, tracker)
            records = history.for_handle(handle)
            mashup.apply_history(tracker, records, handle)
        mode = "refreshed"

    coach_store = coach.load_store(coaching_file()) if args.coaching else None
    hint_store = hints.load_store(hints_file())
    cdata = virtual.ContestData(os.path.dirname(USER_CACHE),
                                get_json if args.refresh else saved_only, not args.no_progress)
    env = {
        "handle": handle, "now": now_ts(), "user": user, "tracker": tracker, "notebook": notebook,
        "mashup_records": records, "coach_store": coach_store, "hint_store": hint_store,
        "catalog_updated_at": catalog.get("updated_at"), "submissions_last_checked": user.get("submissions_synced_at"),
        "cache_dir": cache_dir(), "data_dir": data_dir(), "benchmark_range": args.benchmark_range,
        "min_rating": args.min_rating, "max_rating": args.max_rating, "training_window": args.training_window,
        "code_dir": getattr(args, "code_dir", None), "code_file": getattr(args, "code_file", None),
        "protected": protected_dirs(), "contest_data": cdata,
    }
    if args.current:
        scope, problem_ref = "current", None
    elif args.mashup_selector:
        scope, problem_ref = "mashup", args.problem
    elif args.session_id:
        scope, problem_ref = "session", None
    elif args.vc_contest_id is not None:
        scope, problem_ref = "vc", None
    elif args.live_contest_id is not None:
        scope, problem_ref = "live", None
    elif args.problem:
        try:
            problem_ref = parse_problem_ref(args.problem)
        except argparse.ArgumentTypeError as error:
            raise training.ValidationError(str(error)) from error
        scope = "problem"
    else:
        scope, problem_ref = "overview", None
    payload = digest.build_digest(
        env, scope=scope, days=args.days, limit=args.limit,
        mashup_selector=args.mashup_selector, problem_ref=problem_ref,
        session_id=args.session_id, contest_id=args.vc_contest_id if scope == "vc" else args.live_contest_id,
        include_code=args.include_code, include_statement=args.include_statement,
        include_benchmark=bool(args.benchmark), include_coaching=args.coaching, show_details=args.show_details,
        show_topics=args.show_topics, mode=mode, unavailable=unavailable,
    )
    emit_agent(args, payload, lambda terminal: digest.digest_document(payload, terminal=terminal))


def coaching_filter(args, user, tracker, records):
    """How `gitgud coach` and `gitgud hint` may show their records. The commands that write show the whole record they
    changed, which another agent may have started, so they need it as much as the ones that read."""
    return digest.SpoilerFilter(records, args.handle.lower(), tracker, user.get("active"), args.show_details, args.show_topics)


def run_coach(args):
    handle = args.handle.lower()
    now = now_ts()
    tokens = args.action or ["summary"]
    head = tokens[0]
    cpath = coaching_file()
    _, user, tracker, _, records, _ = load_offline_state(args)
    shown = coaching_filter(args, user, tracker, records)

    def build_source(payload):
        src = dict(payload.get("source") or {}) if isinstance(payload.get("source"), dict) else {}
        if args.source_agent:
            src["agent"] = args.source_agent
        if args.source_model:
            src["model"] = args.source_model
        if src:
            payload["source"] = src

    def build_horizon(payload):
        if args.horizon_mashups:
            payload["horizon"] = {"kind": "mashups", "target_count": args.horizon_mashups}
        elif args.horizon_sessions:
            payload["horizon"] = {"kind": "sessions", "target_count": args.horizon_sessions}
        elif args.horizon_days:
            payload["horizon"] = {"kind": "days", "target_days": args.horizon_days}

    if head == "review":
        if len(tokens) != 2 or tokens[1] != "add":
            raise training.ValidationError("usage: gitgud coach review add [--json-stdin | --json-file FILE | --summary ...]")
        payload = read_json_input(args) or {}
        if args.summary:
            payload["summary"] = args.summary
        if args.scope:
            payload["scope"] = {"kind": args.scope, **({"label": args.scope_label} if args.scope_label else {})}
        elif "scope" not in payload:
            payload["scope"] = {"kind": "general", **({"label": args.scope_label} if args.scope_label else {})}
        if args.fact:
            payload.setdefault("facts", []).extend(args.fact)
        if args.interpretation:
            payload.setdefault("interpretations", []).extend(args.interpretation)
        if args.recommendation:
            payload.setdefault("recommendations", []).extend(args.recommendation)
        if args.idempotency_key:
            payload["idempotency_key"] = args.idempotency_key
        build_source(payload)
        saved, dup = coach.add_review(cpath, handle, payload, now)
        saved = shown.record(saved)
        out = {"review": saved, "duplicate": dup}
        emit_agent(args, out, lambda _: coach.item_document("review", saved))
        return

    if head == "objective":
        if len(tokens) < 2:
            raise training.ValidationError("usage: gitgud coach objective <add|evaluate|update|sessions> ...")
        sub = tokens[1]
        if sub == "add":
            if len(tokens) != 2:
                raise training.ValidationError("usage: gitgud coach objective add [--json-stdin | --title ... --intervention ...]")
            payload = read_json_input(args) or {}
            if args.title:
                payload["title"] = args.title
            if args.description:
                payload["description"] = args.description
            if args.intervention:
                payload["intervention"] = args.intervention
            if args.success_criteria:
                payload["success_criteria"] = args.success_criteria
            if args.origin_review:
                payload["origin_review_id"] = args.origin_review
            if args.status:
                payload["status"] = args.status
            if args.agree:
                payload["agreed_by_user"] = True
                payload.setdefault("status", "active")
            if args.idempotency_key:
                payload["idempotency_key"] = args.idempotency_key
            build_horizon(payload)
            build_source(payload)
            saved, dup = coach.add_objective(cpath, handle, payload, now)
            saved = shown.record(saved)
            out = {"objective": saved, "duplicate": dup}
            emit_agent(args, out, lambda _: coach.item_document("objective", saved))
            return
        if len(tokens) != 3:
            raise training.ValidationError(f"usage: gitgud coach objective {sub} OBJECTIVE_ID")
        obj_id = tokens[2]
        if sub == "evaluate":
            payload = read_json_input(args) or {}
            if args.verdict:
                payload["verdict"] = args.verdict
            if args.summary:
                payload["summary"] = args.summary
            if args.fact:
                payload.setdefault("facts", []).extend(args.fact)
            if args.interpretation:
                payload["interpretation"] = "; ".join(args.interpretation)
            if args.status:
                payload["new_status"] = args.status
            if args.agree:
                payload["agreed_by_user"] = True
            if args.conclusion:
                payload["conclusion"] = args.conclusion
            if args.follow_up:
                payload["follow_up"] = args.follow_up
            if args.idempotency_key:
                payload["idempotency_key"] = args.idempotency_key
            build_source(payload)
            saved, dup = coach.evaluate_objective(cpath, handle, obj_id, payload, now)
            saved = shown.record(saved)
            out = {"objective_id": obj_id, "evaluation": saved, "duplicate": dup}
            emit_agent(args, out, lambda _: coach.item_document("evaluation", {**saved, "objective_id": obj_id}))
            return
        if sub == "update":
            payload = read_json_input(args) or {}
            if args.status:
                payload["status"] = args.status
            if args.agree:
                payload["agreed_by_user"] = True
            if args.title:
                payload["title"] = args.title
            if args.description:
                payload["description"] = args.description
            if args.intervention:
                payload["intervention"] = args.intervention
            if args.success_criteria:
                payload["success_criteria"] = args.success_criteria
            if args.reason:
                payload["reason"] = args.reason
            if args.conclusion:
                payload["conclusion"] = args.conclusion
            build_horizon(payload)
            saved = shown.record(coach.update_objective(cpath, handle, obj_id, payload, now))
            emit_agent(args, {"objective": saved}, lambda _: coach.item_document("objective", saved))
            return
        if sub == "sessions":
            store = shown.store(coach.load_store(cpath), handle)
            kind, obj = coach.find_item(store, handle, obj_id)
            if kind != "objective":
                raise training.ValidationError(f"{obj_id} is a {kind}, not an objective")
            prog = coach.objective_progress(obj, coach.finished_sessions(tracker.practice_sessions()),
                                            coach.finished_mashups(records, handle), now, user.get("created_at"))
            full = {**obj, "progress": prog}
            emit_agent(args, {"objective_id": obj_id, "title": obj["title"], "progress": prog},
                       lambda _: coach.evidence_document(full))
            return
        raise training.ValidationError(f"unknown objective action {sub!r}")

    # Read-only coach queries
    store = shown.store(coach.load_store(cpath), handle)
    fin_s = coach.finished_sessions(tracker.practice_sessions())
    fin_m = coach.finished_mashups(records, handle)
    played = {"contests": coach.played_contests(tracker.data["virtual_reports"].values()),
              "live": coach.played_contests(tracker.data["live_reports"].values())}

    if head == "summary":
        data = coach.coaching_summary(store, handle, fin_s, fin_m, now, user.get("created_at"), **played)
        emit_agent(args, data, lambda _: coach.summary_document(data))
    elif head == "history":
        reviews = coach.list_reviews(store, handle, days=args.days, limit=args.limit, now=now,
                                     theme=args.theme, problem=args.problem, mashup_id=args.mashup_id)
        emit_agent(args, {"reviews": reviews}, lambda _: coach.reviews_document(reviews))
    elif head == "show":
        if len(tokens) != 2:
            raise training.ValidationError("usage: gitgud coach show ID")
        kind, item = coach.find_item(store, handle, tokens[1])
        if kind == "objective":
            item = {**item, "progress": coach.objective_progress(item, fin_s, fin_m, now, user.get("created_at"))}
        emit_agent(args, {"kind": kind, kind: item}, lambda _: coach.item_document(kind, item))
    elif head == "objectives":
        status_filter = "all" if args.all_objectives else ("active" if args.active else ("proposed" if args.proposed else args.status))
        objs = coach.list_objectives(store, handle, fin_s, fin_m, now, status=status_filter, due_only=args.due,
                                     log_since=user.get("created_at"))
        emit_agent(args, {"objectives": objs}, lambda _: coach.objectives_document(objs))
    elif head == "patterns":
        pats = coach.recurring_patterns(store, handle, limit=args.limit, events=coach.Events(fin_s, fin_m, **played))
        emit_agent(args, {"patterns": pats}, lambda _: coach.patterns_document(pats))
    else:
        raise training.ValidationError(f"unknown coach action {head!r}")


def run_hint(args):
    handle = args.handle.lower()
    now = now_ts()
    hpath = hints_file()
    _, user, tracker, _, records, _ = load_offline_state(args)
    shown = coaching_filter(args, user, tracker, records)

    def public(hint):
        return shown.hint(hints.public_hint(hint, show_details=args.show_details, blind=(hint["target"]["kind"] == "mashup")))

    if args.action == "track":
        since = hints.start_tracking(hpath, handle, now)
        emit_agent(args, {"tracking_since": since}, lambda _: [render.para(f"Hint tracking active since {training.date_label(since)}.")])
        return
    if args.action == "show":
        store = hints.load_store(hpath)
        found = next((h for h in hints.mine(store, handle)["hints"] if h["id"] == args.hint_id), None)
        if not found:
            raise training.NotFoundError(f"no hint {args.hint_id!r}")
        pub = public(found)
        emit_agent(args, {"hint": pub}, lambda _: hints.hint_document(pub))
        return
    if args.action == "evaluate":
        verdict = None if args.clear else ("helpful" if args.helpful else ("unhelpful" if args.unhelpful else "too_revealing"))
        saved = hints.evaluate_hint(hpath, handle, args.hint_id, verdict, args.eval_note, now)
        pub = public(saved)
        emit_agent(args, {"hint": pub}, lambda _: hints.hint_document(pub))
        return
    if args.action == "confirm-independent":
        if args.mashup_selector or args.session_id or args.problem:
            target, meta = resolve_cli_target(args, user, tracker, records)
        else:  # the active problem once its AC is synced, else the last solve: never one still open
            active = next((s for s in map(tracker.live_session, tracker.data["sessions"])
                           if s["id"] == (user.get("active") or {}).get("session_id") and s.get("solved_at")), None)
            session = active or tracker.last_closed(("solved",))
            if session is None:
                raise training.NotFoundError("no solved problem to confirm (after an AC, run `gitgud done` first)")
            target, meta = session_target(session), {"session": session}
        if not solved_target(meta, tracker, handle):
            raise training.ValidationError(f"can't confirm independent: there is no Accepted on {hints.where({'target': target})} "
                                           "in the synced submissions (if there is one, run `gitgud done` or "
                                           "`gitgud digest --refresh` first)")
        saved, dup = hints.confirm_independent(hpath, handle, target, now, meta.get("session"), tracker.identify)
        emit_agent(args, {"confirmation": saved, "duplicate": dup},
                   lambda _: [render.para(f"Confirmed independent solve on {hints.where({'target': target})}.")])
        return
    if args.action == "record":
        payload = read_json_input(args) or {}
        if args.level is not None:
            payload["level"] = args.level
        if args.category and "category" not in payload:
            payload["category"] = args.category
        if args.text is not None:
            payload["text"] = args.text
        elif args.stdin:
            payload["text"] = sys.stdin.read()
        if args.idempotency_key:
            payload["idempotency_key"] = args.idempotency_key
        if args.code_snapshot:
            payload["code_snapshot_id"] = args.code_snapshot
        src = dict(payload.get("source") or {}) if isinstance(payload.get("source"), dict) else {}
        if args.source_agent:
            src["agent"] = args.source_agent
        if args.source_model:
            src["model"] = args.source_model
        if src:
            payload["source"] = src
        if "target" not in payload:
            payload["target"], meta = resolve_cli_target(args, user, tracker, records)
        else:
            payload["target"] = hints.parse_target(payload["target"])
            meta = target_meta(payload["target"], user, tracker, records, handle)
            if meta.get("session"):  # with its problem, which the hint has to name once the cache is gone
                payload["target"] = session_target(meta["session"])
        # Infer phase and elapsed_seconds cleanly when omitted
        if args.phase:
            payload["phase"] = args.phase
            payload["phase_inferred"] = False
        elif "phase" not in payload:
            payload.update(phase=inferred_phase(meta, tracker, handle), phase_inferred=True)
        if "elapsed_seconds" not in payload:
            if "session" in meta and isinstance(meta["session"].get("started_at"), int):
                payload["elapsed_seconds"] = max(0, now - meta["session"]["started_at"])
            elif "report" in meta and meta["report"] and isinstance(meta["report"].get("started_at"), int):
                payload["elapsed_seconds"] = max(0, now - meta["report"]["started_at"])
        saved, dup = hints.record_hint(hpath, handle, payload, now)
        artifacts.maybe_auto_snapshot(
            data_dir(), handle, saved["target"], trigger="hint", phase=saved["phase"], now=now,
            code_file=getattr(args, "code_file", None) if meta.get("active") else None, protected=protected_dirs(),
            **code_owner(payload["target"], meta, tracker),
        )
        pub = public(saved)
        emit_agent(args, {"hint": pub, "duplicate": dup}, lambda _: hints.hint_document(pub))
        return

    # list
    store = hints.load_store(hpath)
    mid = None
    letter = None
    if args.mashup_selector:
        rec = digest.resolve_mashup(records, handle, args.mashup_selector, tracker)
        mid = rec["manifest"]["id"]
        letter = args.problem.upper() if args.problem else None
    found = hints.find_hints(store, handle, mashup_id=mid, letter=letter, phase=args.phase, days=args.days, now=now)
    if args.session_id and not args.mashup_selector:
        found = hints.of_session(found, resolve_cli_target(args, user, tracker, records)[1]["session"], tracker.identify)
    if args.problem and not args.mashup_selector:
        try:
            cid, index = parse_problem_ref(args.problem)
        except argparse.ArgumentTypeError as error:
            raise training.ValidationError(str(error)) from error
        found = hints.for_problem(found, tracker.problem_by_code(cid, index), tracker.identify)
    pub_list = [public(h) for h in found]
    assist = hints.assistance_stats(tracker.practice_sessions(), store, handle, tracker.identify)
    emit_agent(args, {"hints": pub_list, "assistance": assist}, lambda _: hints.hints_document(pub_list, assist))


def run_statement(args):
    handle = args.handle.lower()
    now = now_ts()
    _, user, tracker, _, records, _ = load_offline_state(args)
    hidden = hidden_statement(records, handle, args.show_details)

    def report(key, saved, status, reason):
        out = {"statement": artifacts.public_statement(saved, blind=hidden(key)), "status": status,
               **({"reason": reason} if reason else {})}
        emit_agent(args, out, lambda _: [render.para(f"Statement {key}: {status}{f' ({reason})' if reason else ''}.")])

    def report_several(res):
        emit_agent(args, res, lambda _: [
            render.para("Imported: " + ", ".join(f"{len(res[name])} {name}" for name in res) + "."),
            *([render.items([f"{item.get('key') or item['file']}: {item['reason']}"
                             for item in res["skipped"] + res["invalid"]])] if res["skipped"] or res["invalid"] else [])])

    if args.action == "list":
        listing = artifacts.list_statements(cache_dir(), hidden)
        emit_agent(args, {"statements": listing}, lambda _: artifacts.statements_document(listing))
        return

    if args.action == "import":
        src = args.path or getattr(args, "statement_inbox", None)
        if not src:
            raise training.ValidationError("pass a captured file/directory or configure --statement-inbox")
        p = Path(src).expanduser()
        if p.is_dir():
            report_several(artifacts.ingest_inbox(cache_dir(), p, now))
            return
        if not p.is_file():
            raise training.NotFoundError(f"no such file or directory: {p}")
        captures = artifacts.captures_in(p.read_text(encoding="utf-8"))
        if len(captures) != 1:
            report_several(artifacts.save_captures(cache_dir(), captures, "file", now))
            return
        capture = artifacts.parse_capture(captures[0])
        key = artifacts.capture_key(capture)
        report(key, *artifacts.save_statement(cache_dir(), key, capture, "file", now))
        return

    if args.action == "save":
        raw = None
        method = "manual"
        if args.source_file or args.path:
            fp = Path(args.source_file or args.path).expanduser()
            if not fp.is_file():
                raise training.NotFoundError(f"no such file: {fp}")
            raw = fp.read_text(encoding="utf-8")
            method = "file"
        elif args.clipboard:
            raw = read_clipboard()
            method = "clipboard"
        elif args.stdin:
            raw = sys.stdin.read()
            method = "stdin"
        else:
            raise training.ValidationError("provide statement input via --file PATH, --stdin, or --clipboard")
        # Accept either userscript JSON capture or plain Markdown text
        stripped = raw.strip()
        if stripped.startswith("{"):
            captures = artifacts.captures_in(stripped)
            if len(captures) != 1:  # a page with every problem: each says which one it is
                if args.mashup_selector or args.problem or args.session_id:
                    raise training.ValidationError("this has the statements of several problems; save it without --problem, --mashup or --session")
                report_several(artifacts.save_captures(cache_dir(), captures, method, now))
                return
            capture = artifacts.parse_capture(captures[0])
        else:
            capture = {"target": None, "title": args.title or "", "time_limit": "", "memory_limit": "",
                       "statement_markdown": stripped, "input_spec": "", "output_spec": "",
                       "samples": [], "notes_section": "", "warnings": [],
                       "flags": {"has_images": False, "image_urls": [], "is_interactive": False, "incomplete": not bool(stripped)},
                       "source_url": None, "captured_at": now}
        if args.mashup_selector or args.problem or args.session_id or capture["target"] is None:
            target, meta = resolve_cli_target(args, user, tracker, records)
            if target["kind"] == "mashup":
                key = artifacts.mashup_key(target["mashup_id"], target["letter"])
            else:
                prob = meta.get("problem") or target["problem"]  # the code that was typed, else the session's
                key = artifacts.problem_key(prob["contestId"], prob["index"])
        else:
            key = artifacts.capture_key(capture)
        report(key, *artifacts.save_statement(cache_dir(), key, capture, method, now))
        return

    # show
    if getattr(args, "statement_inbox", None):
        inbox = Path(args.statement_inbox).expanduser()
        if inbox.is_dir():
            artifacts.ingest_inbox(cache_dir(), inbox, now)
    target, meta = resolve_cli_target(args, user, tracker, records)
    blind = False
    if target["kind"] == "mashup":
        rec = meta["record"]
        rep = meta.get("report")
        finished = bool(rep and rep.get("finished"))
        blind = not (finished and args.show_details)
        orig = mashup.source_problems(rec, tracker.by_code).get(target["letter"]) if (finished and args.show_details) else None
        stmt = artifacts.statement_for_mashup(cache_dir(), target["mashup_id"], target["letter"],
                                              gym_id=rec.get("contest_id"), original=orig)
    else:
        stmt = next((found for p in (meta.get("problem"), target["problem"]) if p and (
            found := artifacts.statement_for_problem(cache_dir(), p["contestId"], p["index"]))), None)
    if stmt is None:
        raise training.NotFoundError("no cached statement for this target; capture it with gitgud-statement.user.js or `gitgud statement save`")
    pub = artifacts.public_statement(stmt, blind=blind, show_details=args.show_details)
    emit_agent(args, {"statement": pub}, lambda _: artifacts.statement_document(pub))


def run_code(args):
    handle = args.handle.lower()
    now = now_ts()
    _, user, tracker, _, records, _ = load_offline_state(args)

    def hide(target):
        return hidden_letter(target, target_meta(target, user, tracker, records, handle), args.show_details)

    if args.action == "list":
        saved = artifacts.mine(artifacts.load_code_store(artifacts.code_path(data_dir())), handle)
        links, snaps = list(saved["links"].values()), saved["snapshots"]
        if args.mashup_selector or args.problem or args.session_id:
            target, meta = resolve_cli_target(args, user, tracker, records)
            belongs = code_owner(target, meta, tracker).get("belongs") or artifacts.same_target(target)
            links, snaps = ([item for item in group if belongs(item["target"])] for group in (links, snaps))
        links = [artifacts.public_link(link, hide(link["target"])) for link in links]
        snaps = [artifacts.public_snapshot(snap, hide(snap["target"])) for snap in snaps]
        emit_agent(args, {"links": links, "snapshots": snaps},
                   lambda _: artifacts.links_document(links) + artifacts.snapshots_document(snaps))
        return

    if args.action == "show" and args.snapshot_id:
        saved = artifacts.mine(artifacts.load_code_store(artifacts.code_path(data_dir())), handle)
        snap = next((s for s in saved["snapshots"] if s["id"] == args.snapshot_id), None)
        if not snap:
            raise training.NotFoundError(f"no snapshot {args.snapshot_id!r}")
        out = {**artifacts.public_snapshot(snap, hide(snap["target"])),
               "text": artifacts.snapshot_text(data_dir(), snap["sha256"])}
        emit_agent(args, {"snapshot": out}, lambda _: artifacts.snapshot_blocks(out, level=1))
        return

    target, meta = resolve_cli_target(args, user, tracker, records)
    owner = code_owner(target, meta, tracker)
    if args.action == "link":
        link = artifacts.link_code(data_dir(), handle, target, args.path, now, protected=protected_dirs())
        snap, _ = artifacts.snapshot_code(data_dir(), handle, target, args.path, now,
                                          label="current", phase=args.phase, trigger="link", protected=protected_dirs())
        link, snap = artifacts.public_link(link, hide(target)), artifacts.public_snapshot(snap, hide(target))
        emit_agent(args, {"link": link, "snapshot": snap},
                   lambda _: [render.para(f"Linked {link.get('path') or link['file']} (snapshot {snap['id']}).")])
        return

    if args.action == "snapshot":
        file_path = args.path
        if not file_path:
            existing = artifacts.find_link(data_dir(), handle, target, owner.get("belongs"))
            file_path = existing["path"] if existing else (getattr(args, "code_file", None) if meta.get("active") else None)
        if not file_path:
            raise training.NotFoundError("no file passed and none linked for this target; pass FILE or run `gitgud code link FILE`")
        snap, dup = artifacts.snapshot_code(data_dir(), handle, target, file_path, now,
                                            label=args.label, phase=args.phase, trigger="manual",
                                            submission_id=args.submission_id, protected=protected_dirs())
        snap = artifacts.public_snapshot(snap, hide(target))
        emit_agent(args, {"snapshot": snap, "duplicate": dup},
                   lambda _: [render.para(f"Snapshot {snap['id']} ({snap['label']}, {snap['submission_association']}).")])
        return

    # show
    if target["kind"] == "mashup":
        default_ok = bool(meta["report"] and not meta["report"].get("finished"))
        stems = (f"{target['mashup_id']}/{target['letter']}", target["letter"])
    else:
        default_ok = bool(meta.get("active"))
        stems = tuple(dict.fromkeys(f"{p['contestId']}{p['index']}" for p in (meta.get("problem"), target["problem"])
                                    if p and "contestId" in p))
    ctx = artifacts.code_context(
        data_dir(), handle, target, code_dir=getattr(args, "code_dir", None),
        code_file=getattr(args, "code_file", None), stems=stems, default_ok=default_ok,
        blind=hide(target), protected=protected_dirs(), **owner,
    )
    if ctx["current"] is None and not ctx["snapshots"]:
        raise training.NotFoundError(ctx.get("unavailable") or "no code found for this target")
    emit_agent(args, ctx, lambda _: artifacts.code_document(ctx))


def run_skill(args):
    targets = [t.strip() for t in args.target.split(",") if t.strip()] if args.target else None
    if args.action == "snippet":
        text = skill.snippet()
        if args.format == "json":
            print(json.dumps({"snippet": text}, indent=2, ensure_ascii=False))
        else:
            print(text)
        return
    if args.action == "status":
        data = skill.status(targets=targets, custom_dir=args.custom_dir)
        emit_agent(args, data, lambda _: skill.status_document(data))
        return
    if args.action == "install":
        data = skill.install(targets=targets, custom_dir=args.custom_dir, copy=args.copy, force=args.force)
        emit_agent(args, data, lambda _: skill.install_document(data))
        if data["conflicts"]:
            raise training.ValidationError("one or more targets had conflicts and were not overwritten; see the reasons above")
        return
    data = skill.uninstall(targets=targets, custom_dir=args.custom_dir, force=args.force)
    emit_agent(args, data, lambda _: skill.uninstall_document(data))


def run_receiver(args):
    base = Path(CONFIG_FILE).parent
    where = base, base.parent / "systemd" / "user"  # where systemd looks for the user's services
    if args.action == "install":
        data = receiver.install(*where, cache_dir(), new_key=args.new_key, run=receiver.systemctl, probe=receiver.check)
        emit_agent(args, data, lambda _: receiver.install_document(data))
    elif args.action == "uninstall":
        data = receiver.uninstall(*where, run=receiver.systemctl)
        emit_agent(args, data, lambda _: receiver.uninstall_document(data))
    else:
        data = receiver.status(*where, probe=receiver.check)
        emit_agent(args, data, lambda _: receiver.status_document(data))


def run_offline(args):
    """Offline commands: config, skill, receiver, note, notes, digest, coach, hint, statement, code."""
    if args.command == "config":
        run_config(args)
        return
    if args.command == "skill":
        run_skill(args)
        return
    if args.command == "receiver":
        run_receiver(args)
        return
    if args.command == "digest":
        run_digest(args)
        return
    if args.command == "coach":
        run_coach(args)
        return
    if args.command == "hint":
        run_hint(args)
        return
    if args.command == "statement":
        run_statement(args)
        return
    if args.command == "code":
        run_code(args)
        return
    store, notebook = open_notebook(args.handle)
    if args.command == "note":
        add_note(args, load_cache()[0].get(args.handle.lower(), {}).get("active"), store, notebook)
        return
    tracker = offline_tracker(args.handle)
    hint_store = hints.load_store(hints_file())
    found = notes.attempts(notebook, tracker, args.days, hints=hints.mine(hint_store, args.handle)["hints"])
    if args.format == "csv":
        notes.print_csv(found, args.max_break, args.show_details, args.show_topics)
    else:
        records = mashup.History(data_dir() / "mashups.json").for_handle(args.handle)
        rated = contest_notes.rated_notes(notebook, tracker, mashup.contest_ends(records, args.handle), args.days)
        show_report(args, lambda terminal: notes.document(found, tracker.now, args.days, args.max_break,
                                                          args.show_details, args.show_topics, terminal, rated))


def offline_tracker(handle):
    """A Tracker on the caches alone, as they are (missing ones are empty). Unlike load_offline_state, without the mashups."""
    catalog = load_json(CATALOG_CACHE)
    contest_by_id = index_contests(catalog.get("contests", []))
    user = load_cache()[0].get(handle.lower(), {})
    return training.Tracker(user.get("training", {}), catalog.get("problemset", {}).get("problems", []), contest_by_id,
                            lambda p: problem_identity(p, contest_by_id), now_ts())


def add_note(args, active, store, notebook):
    """`gitgud note`: add a note to the active problem as the cache has it, asking for the text
    when none was given."""
    if not active or not active.get("session_id") or not isinstance(active.get("picked_at"), int):
        print("No active problem to take notes on; run `gitgud` to get one.")
        return
    text, confidence = note_text(args)
    if text:
        with training.file_lock(NOTES_FILE):
            store, notebook = open_notebook(args.handle)
            print(notebook.add(active, text, confidence, now_ts()))
            training.save_json(NOTES_FILE, store)
        artifacts.maybe_auto_snapshot(
            data_dir(), args.handle, {"kind": "session", "session_id": active["session_id"], "problem": active},
            trigger="note", phase="solving", now=now_ts(), protected=protected_dirs(),
        )


def run_contest_notes(args):
    """`gitgud vc` / `gitgud live` start, note, status, notes, grade, finish and move. All offline, and what writes reads nothing but
    the notes file (`grade` lists the notes first, unless it was told the grades): quick, whatever state the caches are in."""
    kind, handle = CONTEST_COMMANDS[args.command], args.handle.lower()

    def mine(store):
        return contest_notes.ContestNotes(notes.Notebook(store.setdefault(handle, {})), kind)

    if args.action in ("status", "notes"):
        saved, tracker = mine(notes.load_store(NOTES_FILE)), offline_tracker(handle)
        document = (saved.status_document(tracker) if args.action == "status"
                    else saved.notes_document(tracker, args.contest_id, args.index))
        show_report(args, lambda _: document)
        return
    if args.action == "note":
        saved = mine(notes.load_store(NOTES_FILE))  # checked first: nobody types a note in vain
        context = saved.for_note(args.contest_id, args.index, now_ts(), lambda: offline_tracker(handle))
        text, confidence = note_text(args)
        if not text:
            return
        note = args.index, text, confidence, now_ts()
    elif args.action == "grade":
        saved = mine(notes.load_store(NOTES_FILE))
        args.contest_id, seen = saved.to_grade(args.contest_id, now_ts())
        if not args.grades:
            show_report(args, lambda _: saved.notes_document(offline_tracker(handle), args.contest_id))
        grades = note_grades(args.grades, seen)
        if not grades:
            return
    change = {"start": lambda saved: saved.start(args.contest_id, now_ts()),
              "note": lambda saved: saved.add(context, *note),
              "grade": lambda saved: saved.grade(args.contest_id, seen, grades),
              "finish": lambda saved: saved.finish(now_ts()),
              "move": lambda saved: saved.move(args.contest_id, *args.moved_to, now_ts())}[args.action]
    print(training.update_json_file(NOTES_FILE, notes.load_store, lambda store: change(mine(store))))


def note_text(args):
    """(text, confidence) from the command line, else asked for, as `gitgud note`, `gitgud mashup note` and
    `gitgud vc note` all do. Says so and returns ("", None) when nothing was written."""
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


def note_grades(raw, seen):
    """{number: True / False / None} for the notes in `seen`: from `raw`, what a `grade` action was given, else asked for, once
    they have been listed. Says so and returns {} when nothing was graded."""
    if raw:
        try:
            return notes.parse_grades(raw, len(seen))
        except ValueError as error:
            raise training.ValidationError(str(error)) from error
    print("\nJudge the idea, not the code: one that was right but badly implemented is correct.")
    try:
        grades = notes.ask_grades(seen)
    except (EOFError, KeyboardInterrupt):
        print()
        grades = notes.SKIP
    if grades is notes.SKIP:
        print("Nothing graded.")
        return {}
    return grades


def main(argv=None):
    args = parse_args(argv)
    try:
        run(args)
    except training.GitgudError as error:  # the exit code tells agents what kind of failure it was
        print(f"gitgud: {error}", file=sys.stderr)
        sys.exit(error.exit_code)
    except (requests.RequestException, RuntimeError, OSError, ValueError) as error:
        sys.exit(f"gitgud: {error}")


if __name__ == "__main__":
    main()
