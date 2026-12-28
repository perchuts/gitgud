"""What every command stands on: where the files are, the caches, the Codeforces API, the catalog, which problems are the
same one, and a user's practice log (synced, or as it is on disk).

Everything else calls these through the module (`core.get_json`, `core.NOTES_FILE`), so tests replace them in one place.
"""
import hashlib
import json
import os
import re
import secrets
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import requests

import gitgud_mashup as mashup
import gitgud_notes as notes
import gitgud_render as render
import gitgud_training as training

API = "https://codeforces.com/api"
USER_AGENT = "gitgud-script/1.0"
AUTH_ENV = ("GITGUD_CF_KEY", "GITGUD_CF_SECRET")
SUBMISSION_PAGE_SIZE = 1000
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


def contest_year(contest):
    return datetime.fromtimestamp(contest["startTimeSeconds"], timezone.utc).year


def standalone_div2(contest):
    """A plain Div. 2 round that ran alone, so the catalog has all its problems and none is from a harder division."""
    return round_categories(contest["name"]) == {"2"} and not contest.get("parallel")


def reserve_contests(problemset, contest_by_id, divs, from_year, to_year):
    """The IDs of the rounds that --reserve-contests counts: finished, of these divisions and years, and with a problem that a mashup
    could use, whatever its rating (new ones have none). The filters for picking problems (--divs, the preset) don't matter."""
    playable = {p["contestId"] for p in problemset["problems"] if "contestId" in p and mashup.usable(p)}
    return {cid for cid in playable & contest_by_id.keys() for contest in [contest_by_id[cid]]
            if contest.get("phase", "FINISHED") == "FINISHED" and "startTimeSeconds" in contest
            and from_year <= contest_year(contest) <= to_year and round_categories(contest["name"]) & divs}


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
        problem["year"] = contest_year(contest)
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
    tracker = new_tracker(user, problemset["problems"], contest_by_id)
    if args.refresh_solved_cache:
        tracker.data["submissions"].clear()
    tracker.observe(fetched)
    user["last_checked"] = newest if args.refresh_solved_cache else max(newest, user.get("last_checked", 0))
    user["submission_format"] = SUBMISSION_FORMAT
    user["submissions_synced_at"] = now_ts()
    mashup.apply_history(tracker, records, handle)
    return cache, read, user, tracker


def open_notebook(handle):
    """(the whole notes file, the Notebook of `handle` in it); save the former with save_json."""
    store = notes.load_store(NOTES_FILE)
    return store, notes.Notebook(store.setdefault(handle.lower(), {}))


def new_tracker(user, problems, contest_by_id):
    """The practice log in a cache entry (see load_user), on the catalog."""
    return training.Tracker(user["training"], problems, contest_by_id, lambda p: problem_identity(p, contest_by_id), now_ts())


def cached_tracker(handle):
    """(catalog, user, tracker) from the caches as the last run left them (missing ones are empty), without the mashups."""
    catalog = load_json(CATALOG_CACHE)
    user = load_user(load_cache()[0], handle)
    problems = (catalog.get("problemset") or {}).get("problems", [])
    return catalog, user, new_tracker(user, problems, index_contests(catalog.get("contests", [])))


def offline_tracker(handle):
    return cached_tracker(handle)[2]


def load_local(handle):
    """Everything about a user that is on this computer: `handle`, `catalog`, `user` (the cache entry), `tracker` with the
    mashups applied, `history` (every mashup), `records` (theirs) and `notebook`. Never contacts Codeforces."""
    handle = handle.lower()
    catalog, user, tracker = cached_tracker(handle)
    history = mashup.History(data_dir() / "mashups.json")
    records = history.for_handle(handle)
    mashup.apply_history(tracker, records, handle)
    return SimpleNamespace(handle=handle, catalog=catalog, user=user, tracker=tracker, history=history, records=records,
                           notebook=open_notebook(handle)[1])


# --- Printing ---------------------------------------------------------------

def show_report(args, build):
    """Print the document `build(terminal)` makes, as terminal text or Markdown (see REPORT_COMMANDS).
    The terminal flag lets a report shorten headers and leave out links."""
    fmt = getattr(args, "format", None) or render.auto_format()
    print(render.render(build(fmt == "terminal"), fmt))
