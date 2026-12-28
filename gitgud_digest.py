"""Unified structured context builder (`gitgud digest`) for human review and external AI agents.

All context assembly returns a plain, schema-versioned Python dict (`schema_version: 1`) decoupled
from argparse and terminal I/O so both `--format json` and `--format markdown|terminal` (via
gitgud_render) are built from the exact same structured data, and any future adapter can call
`build_digest(...)` directly.

Invariants enforced here:
- Strictly read-only: never picks a new problem, never closes an active session, never mutates
  training results.
- Strict spoiler protection across EVERY nested object (including URLs, filenames, statements,
  hints, submissions, and benchmark rows): ratings, solve counts and tags stay hidden unless
  `show_details` / `show_topics` are set; unsolved/in-progress blind mashup letters never leak
  their original problem code, title, URL, rating, tags, or benchmark statistics.
- Coaching memory can be left out (`include_coaching=False`, `--no-coaching`), so that an agent can assess the
  practice before reading what earlier ones made of it. `coaching` is then None (left out, not empty); the
  user's own notes, postmortems and recorded hints are evidence and stay.
- Explicit data freshness: distinguishes `cached` vs `refreshed`, reports cache ages, stale
  warnings, and unavailable components with recovery hints.
- Reliable mashup state resolution: distinguishes `latest-generated`, `latest-started`,
  `latest-finished`, and `upsolving` explicitly.
"""

import re
import statistics
from collections import Counter
from datetime import datetime, timezone
from types import SimpleNamespace

import gitgud_artifacts as artifacts
import gitgud_coach as coach
import gitgud_contest_notes as contest_notes
import gitgud_hints as hints
import gitgud_mashup as mashup
import gitgud_mashup_report as mreport
import gitgud_notes as notes
import gitgud_training as training
import gitgud_virtual as virtual
from gitgud_render import Span, fields, heading, items, para, table, title
from gitgud_training import DAY, NotFoundError, ValidationError, date_label, duration_label

SCHEMA_VERSION = 1
STALE_SUBMISSIONS_SECONDS = 6 * 3600
STALE_CATALOG_SECONDS = 24 * 3600
DEFAULT_OVERVIEW_DAYS = 30
DEFAULT_LIMIT = 10
BASELINE_CONTESTS = 10  # rating changes listed with a contest report; all of them would be most of the digest


def iso_utc(timestamp):
    if timestamp is None:
        return None
    return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def rounded(value, digits=4):
    return None if value is None else round(value, digits)


# --- Spoiler sanitization -------------------------------------------------------

def sanitize_problem(problem, show_details=False, show_topics=False, blind=False):
    """Return a spoiler-safe problem dict. For blind mashup letters without show_details,
    returns None so nothing about the original problem can leak."""
    if not problem or (blind and not show_details):
        return None
    out = {}
    for field in ("contestId", "index", "name", "contest", "year"):
        if field in problem and problem[field] is not None:
            out[field] = problem[field]
    if "contestId" in out and "index" in out:
        out["url"] = training.problem_url(out)
    if show_details:
        for field in ("rating", "solvedCount", "points"):
            if field in problem and problem[field] is not None:
                out[field] = problem[field]
    if show_topics:
        out["tags"] = list(problem.get("tags", []))
    return out


def sanitize_submission(sub, show_details=False, show_topics=False, blind=False):
    out = {"id": sub.get("id"), "at": sub.get("creationTimeSeconds", sub.get("at")),
           "verdict": notes.verdict_label(sub.get("verdict")), "raw_verdict": sub.get("verdict")}
    if "passedTestCount" in sub:
        out["passed_test_count"] = sub["passedTestCount"]
    if not blind and "problem" in sub:
        out["problem"] = sanitize_problem(sub["problem"], show_details, show_topics)
    return out


# Problem fields that only show_details reveals, in records other agents wrote (see SpoilerFilter).
DETAIL_FIELDS = ("rating", "solvedCount", "solved_count", "points")
# "1975E", "1975/E", "1975 E", any of them after "CF" ("CF1975E", "cf_1975_E") or a Codeforces problem link,
# inside any text.
PROBLEM_IN_TEXT = re.compile(r"(?<![\w.])(?:https?://(?:\w+\.)?codeforces\.com/(?:contest|problemset/problem|gym)/|(?i:cf)[\s_-]?)?"
                             r"(\d{1,7})(?:/problem)?\s?[/:_-]?\s?([A-Za-z]\d{0,2})(?!\w)")


class SpoilerFilter:
    """Applies the spoiler rules to coaching records, which other agents wrote in their own words.

    A review can carry anything in its refs, scope and evidence: the rating and tags of a problem, or which
    original problem a blind mashup letter is. Without the flags, problem objects lose ratings, solve
    counts and tags, and an original is named by its letter wherever its code, link or title appears. That
    applies to every letter of the mashups a record is about, and elsewhere to problems the user hasn't met
    outside a mashup: their own practice on a problem isn't a secret. Free text can still hint at a problem
    in other words, so the skill tells agents to name open letters by letter only.
    """

    def __init__(self, records, handle, tracker, active, show_details=False, show_topics=False):
        self.show_details, self.show_topics = show_details, show_topics
        self.identify = tracker.identify
        met = [s["problem"] for s in tracker.data["sessions"]] + ([active] if active else [])
        met += [s["problem"] for s in tracker.submissions.values() if "mashupId" not in s]
        self.met = {self.identify(p) for p in met}
        self.originals = {}  # mashup ID -> [(name to show, problem)] of the letters still hidden
        for record in records:
            finished = bool((record["reports"].get(handle) or {}).get("finished"))
            if not (finished and show_details):
                mid = record["manifest"]["id"]
                self.originals[mid] = [(f"{letter} (mashup {mid[:8]})", p)
                                       for letter, p in mashup.source_problems(record, tracker.by_code).items()]

    def record(self, item):
        """A review, objective or evaluation as it may be shown."""
        refs = [item.get("scope") or {}, *item.get("refs", []), *item.get("relevant_refs", []), *coach.evidence_refs(item)]
        about = {ref.get("mashup_id") or (ref.get("id") if ref.get("kind") == "mashup" else None) for ref in refs}
        about.update(ref for e in [item, *item.get("evaluations", [])] for ref in e.get("mashup_refs", []))
        codes, titles = {}, {}
        for mid, letters in self.originals.items():
            named = any(ref and len(str(ref)) >= training.MIN_ID_PREFIX and mid.startswith(str(ref)) for ref in about)  # maybe by its short ID
            for name, p in letters:
                if named or self.identify(p) not in self.met:
                    codes[p["contestId"], p["index"].upper()] = name
                    if p.get("name"):
                        titles[p["name"].casefold()] = name
        # A one-word title can be an ordinary word, so in running text it has to be written the same way.
        words = [(r"(?i:%s)" if " " in title else "%s") % re.escape(original)
                 for title, original in ((p["name"].casefold(), p["name"]) for letters in self.originals.values()
                                         for _, p in letters if p.get("name")) if title in titles]
        in_text = re.compile(r"(?<!\w)(?:" + "|".join(words) + r")(?!\w)") if words else None

        def text(value):
            value = PROBLEM_IN_TEXT.sub(lambda m: codes.get((int(m[1]), m[2].upper()), m[0]), value)
            return in_text.sub(lambda m: titles[m[0].casefold()], value) if in_text else value

        def clean(value, field=None):
            if isinstance(value, str):
                return titles.get(value.strip().casefold()) or text(value)
            if isinstance(value, list):
                return [clean(v, field) for v in value]
            if not isinstance(value, dict):
                return value
            value = dict(value)
            code = value.get("contestId"), str(value.get("index", "")).upper()
            if code in codes:
                for name in ("contestId", "index", "name", "title", "contest", "url"):
                    value.pop(name, None)
                value["problem"] = codes[code]
            # An interpretation's tags are its themes, and a baseline's rating is the user's own.
            if not self.show_details and (field != "baseline" or "problem" in value or "index" in value):
                value = {k: v for k, v in value.items() if k not in DETAIL_FIELDS}
            if not self.show_topics and field != "interpretations":
                value.pop("tags", None)
            return {k: clean(v, k) for k, v in value.items()}

        return clean(item)

    def hint(self, hint):
        """A hint as it may be shown. Only one on a mashup letter can tell which problem that letter is. The others
        stay as they are: marking a problem's code there would say that it is a letter."""
        if hint["target"]["kind"] != "mashup":
            return hint
        about = {"refs": [{"kind": "mashup", "id": hint["target"]["mashup_id"]}]}
        return {**hint, **{field: self.record({**about, "text": hint[field]})["text"] for field in ("text", "evaluation_note") if hint.get(field)}}

    def store(self, store, handle):
        """The coaching store as the read-only commands see it. Filtering before any query matters: a
        search for a problem's code must not find the review of a letter that is that problem."""
        mine = coach.mine(store, handle)
        return {**store, "handles": {handle.lower(): {**mine, "reviews": [self.record(r) for r in mine["reviews"]],
                                                      "objectives": [self.record(o) for o in mine["objectives"]]}}}


# --- Mashup state classification & resolution -----------------------------------

POINTERS = ("latest_generated", "latest_started", "latest_finished", "currently_upsolving")


def mashup_state_summary(record, handle, tracker):
    """Classify one mashup's lifecycle state and upsolve activity."""
    m = record["manifest"]
    report = record.get("reports", {}).get(handle.lower())
    attached = record.get("contest_id") is not None
    started = bool(report and report.get("started_at") is not None)
    finished = bool(report and report.get("finished"))
    pending = bool(report and report.get("pending"))
    later = mreport.upsolves(record, report, tracker) if finished else {"letters": {}, "events": []}
    open_letters = [letter for letter, info in later["letters"].items() if info["solved_at"] is None]
    upsolved_letters = [letter for letter, info in later["letters"].items() if info["solved_at"] is not None]
    has_upsolve_activity = bool(later["events"])
    is_upsolving = finished and (bool(open_letters) or has_upsolve_activity)
    solved_count = sum(1 for p in report["problems"].values() if p.get("solved")) if report else 0
    return {
        "local_id": m["id"],
        "contest_id": record.get("contest_id"),
        "gym_url": f"https://codeforces.com/gym/{record['contest_id']}" if attached else None,
        "preset": record.get("preset"),
        "problem_count": len(m["problems"]),
        "duration_minutes": m["durationMinutes"],
        "created_at": record["created_at"],
        "created_at_iso": iso_utc(record["created_at"]),
        "attached": attached,
        "started": started,
        "started_at": report["started_at"] if started else None,
        "started_at_iso": iso_utc(report["started_at"]) if started else None,
        "finished": finished,
        "pending": pending,
        "synced_at": report.get("synced_at") if report else None,
        "solved_count": solved_count if report else None,
        "score": report.get("score") if report else None,
        "penalty": report.get("penalty") if report else None,
        "open_letters": open_letters,
        "upsolved_letters": upsolved_letters,
        "has_upsolve_activity": has_upsolve_activity,
        "is_upsolving": is_upsolving,
    }


def classify_mashups(records, handle, tracker):
    """Explicit pointers distinguishing generated, started, finished, and upsolving mashups."""
    summaries = [mashup_state_summary(r, handle, tracker) for r in records]
    by_created = sorted(summaries, key=lambda s: s["created_at"], reverse=True)
    by_started = sorted((s for s in summaries if s["started"]), key=lambda s: s["started_at"], reverse=True)
    by_finished = sorted((s for s in summaries if s["finished"]), key=lambda s: s["started_at"], reverse=True)
    upsolving = [s for s in by_finished if s["is_upsolving"]]
    return {
        "latest_generated": by_created[0]["local_id"] if by_created else None,
        "latest_started": by_started[0]["local_id"] if by_started else None,
        "latest_finished": by_finished[0]["local_id"] if by_finished else None,
        "currently_upsolving": [s["local_id"] for s in upsolving],
        "summaries": by_created,
    }


# What a selector means, and what to say when no mashup is in that state.
SELECTORS = {
    "latest": ("latest_generated", "no generated mashup found"),
    "latest-generated": ("latest_generated", "no generated mashup found"),
    "latest-started": ("latest_started", "no started/synced mashup found; pass --refresh or run `gitgud mashup report` first"),
    "latest-finished": ("latest_finished", "no finished mashup found; if you just finished one, pass --refresh"),
    "upsolving": ("currently_upsolving", "no finished mashup with open letters or upsolve activity found"),
    "latest-upsolving": ("currently_upsolving", "no finished mashup with open letters or upsolve activity found"),
}


def resolve_mashup(records, handle, selector, tracker):
    """The record a selector means: one of SELECTORS, a local ID (or the start of it), or `gym:CONTEST_ID`."""
    if not records:
        raise NotFoundError("no mashups found for this handle")
    info = classify_mashups(records, handle, tracker)
    by_id = {r["manifest"]["id"]: r for r in records}
    wanted = (selector or "latest").strip().lower()
    if wanted in SELECTORS:
        pointer, nothing = SELECTORS[wanted]
        if not info[pointer]:
            raise NotFoundError(nothing)
        return by_id[info[pointer][0] if pointer == "currently_upsolving" else info[pointer]]
    if wanted.startswith("gym:"):
        if not wanted[4:].isdigit():
            raise ValidationError(f"invalid gym selector {selector!r}; expected gym:CONTEST_ID")
        attached = [r for r in records if r["contest_id"] == int(wanted[4:])]
        if not attached:
            raise NotFoundError(f"no mashup attached to Gym {int(wanted[4:])}")
        return attached[-1]
    matches = [mid for mid in by_id if mid == wanted or len(wanted) >= training.MIN_ID_PREFIX and mid.startswith(wanted)]
    if len(matches) > 1:
        raise ValidationError(f"mashup ID prefix {selector!r} is ambiguous: {', '.join(matches)}")
    if not matches:
        raise NotFoundError(f"no mashup matching {selector!r} (available latest_generated={info['latest_generated']}, "
                            f"latest_finished={info['latest_finished']})")
    return by_id[matches[0]]


# --- Freshness ------------------------------------------------------------------

def build_freshness(mode, now, catalog_updated_at, submissions_last_checked, unavailable=None, mashup_synced_at=None,
                    newest_submission_at=None):
    """`submissions_last_checked` is when gitgud last asked Codeforces, not when the user last submitted
    (`newest_submission_at`): after a week without submitting, a sync from a minute ago is still fresh."""
    cat_age = now - catalog_updated_at if isinstance(catalog_updated_at, int) and catalog_updated_at > 0 else None
    sub_age = now - submissions_last_checked if isinstance(submissions_last_checked, int) and submissions_last_checked > 0 else None
    warnings = []
    if mode == "cached":
        if sub_age is None and newest_submission_at:
            warnings.append("the local cache doesn't say when it was last synced (an older gitgud wrote it); "
                            "pass --refresh if you made recent submissions")
        elif sub_age is None:
            warnings.append("no synced submission history in local cache; pass --refresh to sync with Codeforces")
        elif sub_age > STALE_SUBMISSIONS_SECONDS:
            warnings.append(f"submissions cache was last synced {duration_label(sub_age)} ago; pass --refresh if you made recent submissions")
        if cat_age is None:
            warnings.append("problem catalog is not cached locally; pass --refresh to download it")
        elif cat_age > STALE_CATALOG_SECONDS:
            warnings.append(f"problem catalog is {duration_label(cat_age)} old")
    return {
        "mode": mode,
        "generated_at": now,
        "generated_at_iso": iso_utc(now),
        "catalog_updated_at": catalog_updated_at or None,
        "catalog_age_seconds": cat_age,
        "submissions_last_checked": submissions_last_checked or None,
        "submissions_age_seconds": sub_age,
        "newest_submission_at": newest_submission_at or None,
        "mashup_synced_at": mashup_synced_at,
        "stale_warnings": warnings,
        "unavailable": list(unavailable or []),
    }


# --- Structured benchmark helper ------------------------------------------------

def mashup_benchmark_data(record, report, handle, interval, contest_data, show_details, open_letters):
    """Compute structured benchmark data per letter using cached (or refreshed) official standings.
    Never reads or exposes hidden (unsolved, non-upsolved) letters unless show_details is True."""
    hidden = set() if show_details else set(open_letters)
    result = {"target_range": [interval[0], interval[1]], "letters": {}}
    any_available = False
    for p in record["manifest"]["problems"]:
        letter = p["letter"]
        gap = mreport.own_gap(report, letter)
        if letter in hidden:
            result["letters"][letter] = {"status": "hidden", "reason": "unsolved problem hidden without --show-details"}
            continue
        found = mreport.round_references(p, handle, interval, contest_data, report["started_at"])
        if "missing" in found:
            result["letters"][letter] = {"status": "unavailable", "reason": found["missing"], "own_gap_seconds": gap}
            continue
        any_available = True
        target = found["target"]
        faster, ahead = mreport.shares(target, gap)
        median_gap = statistics.median(target["gaps"]) if target["gaps"] else None
        never_submitted = target["n"] - target["solved"] - target["failed"]
        entry = {
            "status": "available",
            "compared_range": list(target["interval"]),
            "shifted_range": target["interval"] != tuple(interval),
            "own_gap_seconds": gap,
            "median_gap_seconds": median_gap,
            "faster_than_solvers": rounded(faster),
            "ahead_of_everyone": rounded(ahead),
            "solved": target["solved"],
            "tried_failed": target["failed"],
            "never_submitted": never_submitted,
            "total_entrants": target["n"],
            "solve_rate": round(target["solved"] / target["n"], 4) if target["n"] else None,
        }
        if show_details:
            if len(target["gaps"]) >= mreport.MIN_SAMPLE:
                q1, _, q3 = statistics.quantiles(target["gaps"], n=4, method="inclusive")
                entry["iqr_seconds"] = [q1, q3]
            entry["first_try_solvers"] = target["first_try"]
            entry["rejection_sample"] = target["rejection_counts"]
            entry["mean_rejections"] = rounded(target["mean_rejections"], 2)
        bands = {}
        for band_interval, ref in zip(mreport.rating_bands(interval), found.get("bands", [])):
            label = mreport.range_label(band_interval)
            if ref is None or ref["n"] < mreport.MIN_SAMPLE:
                bands[label] = None
            elif not report["problems"][letter]["solved"]:
                bands[label] = {"solve_rate": round(ref["solved"] / ref["n"], 4)}
            else:
                bands[label] = {"ahead_of_everyone": rounded(mreport.shares(ref, gap)[1])}
        entry["by_rating_band"] = bands
        result["letters"][letter] = entry
    return result if any_available or hidden else None


# --- The builder -------------------------------------------------------------------

# What a digest reads of the command line: attributes of Digest.options.
OPTIONS = ("days", "limit", "benchmark", "benchmark_range", "min_rating", "max_rating", "training_window", "code_dir", "code_file",
           "include_code", "include_statement", "show_details", "show_topics")
CAPTURE = "capture with gitgud-statement.user.js or `gitgud statement save`"


def build_digest(local, scope, about=None, **context):
    """The digest of one scope as a plain dict (`schema_version: 1`). `local` is from gitgud_core.load_local; see Digest for the rest.

    `about` is what the scope needs: (selector, letter or None) for "mashup", a session ID (or the start of it) for "session",
    (contest ID, index) for "problem", a contest ID or "latest" for "vc" and "live", nothing for "current" and "overview"."""
    digest = Digest(local, **context)
    build = {"overview": digest.overview, "current": digest.current, "session": digest.session, "mashup": digest.mashup,
             "problem": digest.problem, "vc": digest.contest, "live": digest.contest}[scope]
    if scope in ("vc", "live"):
        return build(scope, about)
    return build() if about is None else build(*about) if isinstance(about, tuple) else build(about)


class Digest:
    """The data of one run and a method per scope. `coach_store` is None when coaching is left out, and `options` has the OPTIONS.
    `unavailable` collects what is missing and how to get it; the header copies it, so it goes last."""

    def __init__(self, local, now, mode, unavailable, coach_store, hint_store, contest_data, cache_dir, data_dir, protected, **options):
        self.handle, self.user, self.tracker, self.notebook, self.records = (
            local.handle, local.user, local.tracker, local.notebook, local.records)
        self.catalog_updated_at = local.catalog.get("updated_at")
        self.now, self.mode, self.unavailable = now, mode, list(unavailable)
        self.contest_data, self.cache_dir, self.data_dir, self.protected = contest_data, cache_dir, data_dir, protected
        self.options = SimpleNamespace(**options)
        self.reveal = {"show_details": self.options.show_details, "show_topics": self.options.show_topics}
        self.shown = SpoilerFilter(self.records, self.handle, self.tracker, self.user.get("active"), **self.reveal)
        self.coach_store = None if coach_store is None else self.shown.store(coach_store, self.handle)
        self.hint_store, self.hint_record = hint_store, hints.mine(hint_store, self.handle)
        self.practice = self.tracker.practice_sessions()
        self.finished = coach.finished_sessions(self.practice), coach.finished_mashups(self.records, self.handle)

    def header(self, scope, mashup_synced_at=None):
        return {
            "schema_version": SCHEMA_VERSION,
            "handle": self.handle,
            "scope": scope,
            "spoilers": self.reveal,
            "freshness": build_freshness(self.mode, self.now, self.catalog_updated_at, self.user.get("submissions_synced_at"),
                                         self.unavailable, mashup_synced_at, self.user.get("last_checked")),
        }

    def coaching(self, objectives=False, **about):
        """The reviews related to a scope (and the active objectives), or None when coaching is left out."""
        if self.coach_store is None:
            return None
        active = {"active_objectives": coach.list_objectives(self.coach_store, self.handle, *self.finished, self.now, status="active",
                                                             log_since=self.user.get("created_at"))} if objectives else {}
        return {**active, "related_reviews": coach.list_reviews(self.coach_store, self.handle, limit=5, now=self.now, **about)}

    def missing(self, component, reason, recovery):
        self.unavailable.append({"component": component, "reason": reason, "recovery": recovery})

    def public_problem(self, problem):
        return sanitize_problem(problem, **self.reveal)

    def code_context(self, target, **found):
        return artifacts.code_context(self.data_dir, self.handle, target, code_dir=self.options.code_dir,
                                      code_file=self.options.code_file, protected=self.protected, **found)

    # --- Practice: one session, one problem ---

    def session_data(self, session, timeline=True):
        """Build a structured, spoiler-safe representation of one practice session."""
        tracker = self.tracker
        session = tracker.live_session(session)  # an AC synced by this very run is in the numbers, too
        sid = session["id"]
        entry = self.notebook.sessions.get(sid) or {}
        session_hints = hints.of_session(self.hint_record["hints"], session, tracker.identify)
        subs = tracker.session_submissions(session)
        desc = notes.describe(sid, entry, session, subs, tracker.now, session_hints)
        out = {
            "session_id": sid,
            "status": session.get("status"),
            "profile": session.get("profile") or entry.get("profile"),
            "chosen": bool(session.get("chosen")),
            "problem": self.public_problem(tracker.enrich(desc["problem"])),
            "started_at": session.get("started_at"),
            "started_at_iso": iso_utc(session.get("started_at")),
            "ended_at": session.get("ended_at"),
            "ended_at_iso": iso_utc(session.get("ended_at")),
            "elapsed_open_seconds": (tracker.now - session["started_at"] if session.get("status") == "active"
                                     else session.get("elapsed_seconds")),
            "spent_seconds": session.get("spent_seconds"),
            "away_minutes": desc.get("away_minutes"),
            "felt": session.get("felt"),
            "attempts": session.get("attempts", len(subs)),
            "failed_attempts": session.get("failed_attempts", 0),
            **{field: desc.get(field) for field in (
                "first_accepted", "idea_minute", "first_submission_minute", "ac_minute", "idea_to_submission_minutes",
                "submission_to_idea_minutes", "submission_to_ac_minutes", "lesson", "blocker")},
            "assistance": hints.session_assistance(session, self.hint_record["hints"], self.hint_record["tracking_since"],
                                                   self.hint_record["confirmations"], tracker.identify),
            "note_count": len(desc["notes"]),
            "hint_count": len(session_hints),
        }
        if timeline:
            out["notes"] = desc["notes"]
            out["hints"] = [hints.public_hint(h, show_details=self.options.show_details) for h in session_hints]
            out["submissions"] = [sanitize_submission(s, **self.reveal) for s in subs]
            out["timeline"] = desc["timeline"]
        return out

    def attached_session(self, session, whose):
        """session_data with the statement and the code that were asked for."""
        out = self.session_data(session)
        session = self.tracker.live_session(session)
        p = self.tracker.enrich(session["problem"])
        known = "contestId" in p
        if self.options.include_statement:
            statement = artifacts.statement_for_problem(self.cache_dir, p["contestId"], p["index"]) if known else None
            out["statement"] = artifacts.public_statement(statement) if statement else None
            if statement is None:
                self.missing("statement", f"no cached statement for {whose}", CAPTURE)
        if self.options.include_code:
            out["code"] = self.code_context(
                {"kind": "session", "session_id": session["id"],
                 **({"problem": {"contestId": p["contestId"], "index": p["index"]}} if known else {})},
                stems=(f"{p['contestId']}{p['index']}",) if known else (), default_ok=session.get("status") == "active",
                belongs=artifacts.problem_targets(p, {session["id"]}, self.tracker.identify) if known else None,
                opened_at=session.get("started_at"), closed_at=session.get("solved_at") or session.get("ended_at"))
        return out

    def current(self):
        active = self.user.get("active")
        if not active:
            raise NotFoundError("no active individual problem; run `gitgud` to pick one or use another digest scope")
        sid = active.get("session_id")
        session = next((s for s in self.tracker.data["sessions"] if s["id"] == sid), None)
        if session is None:
            session = {"id": sid or "active", "problem": self.tracker.enrich(active),
                       "started_at": active.get("picked_at", self.now), "status": "active",
                       **{field: active[field] for field in ("profile", "chosen") if active.get(field)}}
        data = self.attached_session(session, "active problem")
        code = data.get("code")
        if code and code["current"] is None and not code["snapshots"]:
            self.missing("code", code.get("unavailable") or "no code linked", "link a file with `gitgud code link FILE`")
        p = session["problem"]
        return {
            **self.header({"kind": "current", "session_id": session["id"]}),
            "session": data,
            "coaching": self.coaching(objectives=True, problem=f"{p['contestId']}{p['index']}"),
        }

    def session(self, session_id):
        session = self.tracker.find_session(session_id)
        data = self.attached_session(session, "this session's problem")
        return {
            **self.header({"kind": "session", "session_id": session["id"]}),
            "session": data,
            "coaching": self.coaching(session_id=session["id"]),
        }

    def problem(self, contest_id, index):
        tracker, code = self.tracker, f"{contest_id}{index}"
        enriched = tracker.enrich(tracker.problem_by_code(contest_id, index))
        identity = tracker.identify(enriched)
        sessions = [tracker.live_session(s) for s in tracker.sessions_on(enriched)]
        # Whoever asks about a problem must not learn that it is a letter still to be solved in some mashup.
        mashup_refs, still_open = [], set()
        for r in self.records:
            report = r["reports"].get(self.handle)
            finished = bool(report and report["finished"])
            open_now = mreport.open_letters(r, report, tracker) if finished else None
            for letter, source in mashup.source_problems(r, tracker.by_code).items():
                if tracker.identify(source) != identity:
                    continue
                if self.options.show_details or finished and letter not in open_now:
                    mashup_refs.append({"mashup_id": r["manifest"]["id"], "letter": letter, "finished": finished})
                else:
                    still_open.add(r["contest_id"])
        subs = sorted((s for s in tracker.submissions.values()
                       if training.solo(s) and tracker.identify(s["problem"]) == identity
                       and not ("mashupId" in s and s["mashupId"] in still_open)),
                      key=lambda s: (s["creationTimeSeconds"], s.get("id", 0)))
        attached = {}
        if self.options.include_statement:
            statement = artifacts.statement_for_problem(self.cache_dir, contest_id, index)
            attached["statement"] = artifacts.public_statement(statement) if statement else None
            if statement is None:
                self.missing("statement", f"no cached statement for {code}", CAPTURE)
        if self.options.include_code:
            latest = sessions[-1] if sessions else {}
            attached["code"] = self.code_context(
                {"kind": "problem", "problem": {"contestId": contest_id, "index": index}},
                stems=(code,), default_ok=any(s["status"] == "active" for s in sessions),
                belongs=artifacts.problem_targets(enriched, {s["id"] for s in sessions}, tracker.identify),
                opened_at=latest.get("started_at"), closed_at=latest.get("solved_at") or latest.get("ended_at"))
        return {
            **self.header({"kind": "problem", "problem": code}),
            "problem": self.public_problem(enriched),
            "solved": identity in tracker.first_accepts(),
            "sessions": [self.session_data(s) for s in sessions],
            "submissions": [sanitize_submission(s, **self.reveal) for s in subs],
            "hints": [hints.public_hint(h, show_details=self.options.show_details)
                      for h in hints.for_problem(self.hint_record["hints"], enriched, tracker.identify)],
            "mashups": mashup_refs,
            **attached,
            "coaching": self.coaching(problem=code),
        }

    # --- A mashup, or one letter of it ---

    def mashup(self, selector, letter=None):
        record = resolve_mashup(self.records, self.handle, selector, self.tracker)
        mid, report = record["manifest"]["id"], record["reports"].get(self.handle)
        state = mashup_state_summary(record, self.handle, self.tracker)
        finished = bool(report and report["finished"])
        letters = [p["letter"] for p in record["manifest"]["problems"]]
        if letter is not None:
            letter = letter.strip().upper()
            if letter not in letters:
                raise NotFoundError(f"mashup {mid} has no problem {letter!r} (letters: {', '.join(letters)})")
            letters = [letter]
        found_notes = [{"at": n["at"], "letter": n["letter"], "type": "note", "text": n["text"], "confidence": n.get("confidence"),
                        "correct": n.get("correct"), "number": number}
                       for number, n in enumerate(self.notebook.mashup_notes(mid), 1) if n["letter"] in letters]
        found_hints = [self.shown.hint(h) for h in hints.find_hints(self.hint_store, self.handle, mashup_id=mid, letter=letter)]
        later = mreport.upsolves(record, report, self.tracker) if finished else {"letters": {}, "events": []}
        problems = {name: self.mashup_letter(record, report, name, later["letters"].get(name), found_hints) for name in letters}
        if report is None:
            self.missing("mashup_report", "mashup has no synced participation report yet",
                         "pass --refresh or run `gitgud mashup report` after starting/finishing")
        during, after = mashup_timelines(report, later["events"], found_notes, found_hints, letters)
        benchmark = None
        if self.options.benchmark and finished and not report["pending"]:
            benchmark = mashup_benchmark_data(record, report, self.handle, self.options.benchmark_range, self.contest_data,
                                              self.options.show_details, state["open_letters"])
            if benchmark is None:
                self.missing("benchmark", "original round standings not cached locally", "pass --refresh or run `gitgud mashup report` online")
            else:
                benchmark["letters"] = {name: benchmark["letters"][name] for name in letters}
        participants = report["participants"] if report else []
        return {
            **self.header({"kind": "mashup", "selector": selector, "mashup_id": mid, "letter": letter}, state["synced_at"]),
            "mashup": {
                **state,
                "mode": report["mode"] if report else None,
                "problems": problems,
                "contest_timeline": during,
                "upsolve_timeline": after,
                "benchmark": benchmark,
                "participants": participants if len(participants) > 1 else [],
            },
            # Where the overview has them, too: a newer mashup may be the one that the user means.
            "mashups": {"pointers": {k: v for k, v in classify_mashups(self.records, self.handle, self.tracker).items() if k in POINTERS}},
            "coaching": self.coaching(objectives=True, mashup_id=mid),
        }

    def mashup_letter(self, record, report, letter, upsolve, found_hints):
        """One letter. Which problem it is stays hidden until the contest is over and --show-details asks (its tags: --show-topics)."""
        mid, gym, finished = record["manifest"]["id"], record["contest_id"], bool(report and report["finished"])
        blind = not (finished and self.options.show_details)
        original = mashup.source_problems(record, self.tracker.by_code).get(letter)
        result = report["problems"].get(letter) if report else None
        solved_at = result and result.get("solved_at")
        entry = {
            "letter": letter,
            "gym_problem_url": f"https://codeforces.com/gym/{gym}/problem/{letter}" if gym else None,
            "solved_in_contest": bool(result and result.get("solved")) if report else None,
            "ac_elapsed_seconds": solved_at - report["started_at"] if solved_at is not None else None,
            "since_previous_ac_seconds": mreport.own_gap(report, letter) if report else None,
            "rejected": result.get("rejected") if result else None,
            "attempts": result.get("attempts") if result else None,
            "upsolve": upsolve,
            "hints": [hints.public_hint(h, show_details=self.options.show_details, blind=blind) for h in found_hints
                      if h["target"]["letter"] == letter],
        }
        if not blind:
            entry["original"] = self.public_problem(original)
        elif finished and self.options.show_topics and original:
            entry["tags"] = list(original.get("tags", []))
        if self.options.include_statement:
            statement = artifacts.statement_for_mashup(self.cache_dir, mid, letter, gym_id=gym, original=None if blind else original)
            entry["statement"] = artifacts.public_statement(statement, blind=blind) if statement else None
            if statement is None:
                self.missing(f"statement:{letter}", f"no cached statement for mashup {mid} letter {letter}",
                             "capture from the Gym page with gitgud-statement.user.js or `gitgud statement save`")
        if self.options.include_code:
            entry["code"] = self.code_context(
                {"kind": "mashup", "mashup_id": mid, "letter": letter},
                stems=(f"{mid}/{letter}", f"{gym}{letter}" if gym else letter, letter), default_ok=bool(report and not finished),
                blind=blind, closed_at=report["started_at"] + report["duration_seconds"] if finished else None)
        return entry

    # --- A contest, virtual or live ---

    def contest(self, scope, wanted):
        """`wanted`: a contest ID or "latest". Notes on a contest without a saved report are shown, too, and what is newer than what
        is shown is always mentioned."""
        tracker, kind = self.tracker, "live" if scope == "live" else "virtual"
        report = next((r for r in virtual.saved_reports(tracker.data, kind) if wanted in ("latest", r["contestId"])), None)
        mine, wanted = contest_notes.ContestNotes(self.notebook, kind), None if wanted == "latest" else wanted
        newest, synced = mine.without_report(tracker, wanted), virtual.participations(tracker, kind, wanted)
        if report is None and newest is None:
            which = f"this {kind} contest ({wanted})"
            if wanted is None:
                which = f"your latest {kind} contest ({synced[0][0]})" if synced else f"any {kind} contest (latest)"
            raise NotFoundError(f"no saved report of {which}; refresh it first")
        contest_id = report["contestId"] if report else newest["contest_id"]
        found = contest_notes.evidence(self.notebook, tracker, kind, contest_id, report, self.hint_record["hints"])
        shown_at = found["note_timing"]["started_at"]
        # Later notes must not go unmentioned: on this contest, played again since, or on another one. Without a report, nor must
        # a later participation, because then what is shown is only the latest one with notes.
        later = [(start, contest_id) for start in mine.noted_starts(tracker, contest_id)]
        if newest and newest["contest_id"] != contest_id:
            later.append((newest["started_at"], newest["contest_id"]))
        if report is None:
            later += [(start, cid) for cid, start, _, _ in synced]
        start, cid = max(later, default=(shown_at, contest_id))
        if start > shown_at:
            self.missing(f"contest_report:{cid}",
                         f"{mine.label(cid)}, {date_label(start)}, is later than what is shown here and has no saved report",
                         f"pass --refresh; `{mine.command} notes {cid}` shows any notes on it")
        if report is None:
            self.missing("contest_report", f"no saved report of {mine.label(contest_id)}, only the notes on it",
                         f"pass --refresh or run `{mine.command} {contest_id}` once there is a submission")
            # None, not []: nobody has checked yet which problems the user had seen.
            report = {"contestId": contest_id, "name": tracker.contests.get(contest_id, {}).get("name"), "prior_exposure": None,
                      "started_at": shown_at if found["note_timing"]["source"] == "official" else None}
        if found["unassigned_notes"]:
            self.missing("contest_notes", f"{notes.plural(len(found['unassigned_notes']), 'note')} on this contest can't be tied to a "
                         "participation (unassigned_notes)", "pass --refresh if the contest was played again since the last sync")
        baseline = tracker.data.get("baseline", {})
        history = baseline.get("rating_history", [])
        problems = [{"problem": self.public_problem(p["problem"]),
                     **{field: p.get(field) for field in ("status", "attempts", "failed_attempts", "first_submission_at",
                                                          "solved_elapsed_seconds", "points", "note_count", "upsolve")}}
                    for p in found["problems"]]
        return {
            **self.header({"kind": scope, "contest_id": contest_id}),
            f"{kind}_contest": {
                "contest_id": report["contestId"], "name": report["name"],
                "started_at": report["started_at"], "started_at_iso": iso_utc(report["started_at"]),
                **{field: report.get(field) for field in ("duration_seconds", "finished", "score", "penalty", "scoring_validated")},
                **(virtual.live_fields(report) if scope == "live" else {}),
                **{field: report.get(field) for field in ("rank", "field_size", "performance")},
                "prior_exposure": report.get("prior_exposure", []),
                **found, "problems": problems, "notes": report.get("notes", []),  # `notes` are gitgud's remarks, not the user's
            },
            "baseline": {**baseline, "rated_contests": len(history), "rating_history": history[-BASELINE_CONTESTS:]},
            **({"live_vs_virtual": virtual.live_vs_virtual(tracker.data, self.now)} if scope == "live" else {}),
            "coaching": self.coaching(**{f"{scope}_id": contest_id}),
        }

    # --- Everything of the last days, in short ---

    def overview(self):
        tracker, limit = self.tracker, self.options.limit
        cutoff = self.now - self.options.days * DAY if self.options.days else float("-inf")
        info = classify_mashups(self.records, self.handle, tracker)
        # Virtual and live are separate lists, because only a live one has stakes.
        contests = {kind: [contest_summary(r, kind) for r in virtual.saved_reports(tracker.data, kind) if r["started_at"] >= cutoff][:limit]
                    for kind in virtual.KINDS}
        coaching = None
        if self.coach_store is not None:
            coaching = coach.coaching_summary(self.coach_store, self.handle, *self.finished, self.now, self.user.get("created_at"),
                                              *(coach.played_contests(virtual.saved_reports(tracker.data, kind)) for kind in ("virtual", "live")))
        return {
            **self.header({"kind": "overview", "days": self.options.days, "limit": limit}),
            "active_problem": self.active_problem(),
            "mashups": {
                "pointers": {k: info[k] for k in POINTERS},
                "total": len(info["summaries"]),
                "recent": [m for m in info["summaries"] if m["created_at"] >= cutoff][:limit],
            },
            "practice": self.practice_summary(cutoff),
            "virtual_contests": contests["virtual"],
            "live_contests": contests["live"],
            "live_vs_virtual": virtual.live_vs_virtual(tracker.data, self.now),
            "contest_calibration": self.contest_calibration(),
            "smart_topics": self.smart_topics(),
            "coaching": coaching,
        }

    def active_problem(self):
        active = self.user.get("active")
        if not active:
            return None
        sid = active.get("session_id")
        session = next((self.tracker.live_session(s) for s in self.tracker.data["sessions"] if s["id"] == sid), None)
        given = hints.of_session(self.hint_record["hints"], session, self.tracker.identify) if session else []
        return {
            "session_id": sid,
            "problem": self.public_problem(self.tracker.enrich(active)),
            "picked_at": active.get("picked_at"),
            "elapsed_open_seconds": self.now - active["picked_at"] if active.get("picked_at") else None,
            "profile": active.get("profile"),
            "chosen": bool(active.get("chosen")),
            "note_count": len((self.notebook.sessions.get(sid) or {}).get("notes", [])) if sid else 0,
            "hint_count": len(given),
            "attempts": session.get("attempts", 0) if session else 0,
        }

    def practice_summary(self, cutoff):
        sessions = [s for s in self.practice if s.get("ended_at", self.now) >= cutoff]
        counts = Counter(s["status"] for s in sessions)
        completed = [s for s in sessions if s["status"] == "solved"]
        open_times = [s["elapsed_seconds"] for s in completed if s.get("elapsed_seconds") is not None]
        spent_times = [s["spent_seconds"] for s in completed if "spent_seconds" in s]
        finished = counts["solved"] + counts["given_up"]
        felt = Counter(s["felt"] for s in completed if "felt" in s)
        attempts = notes.attempts(self.notebook, self.tracker, self.options.days, hints=self.hint_record["hints"])
        recent = sorted(sessions, key=lambda s: s.get("started_at", 0), reverse=True)[:self.options.limit]
        return {
            "sessions_in_window": len(sessions),
            "counts": {k: counts[k] for k in ("solved", "given_up", "replaced", "active", "logged")},
            "completion_rate": round(counts["solved"] / finished, 4) if finished else None,
            "median_open_seconds": statistics.median(open_times) if open_times else None,
            "median_reported_seconds": statistics.median(spent_times) if spent_times else None,
            "felt": {f: felt[f] for f in training.FEELINGS},
            "assistance": hints.assistance_stats(sessions, self.hint_store, self.handle, self.tracker.identify),
            "confidence_calibration": [{"bucket": label, "graded": n, "avg_confidence": rounded(avg, 1), "accuracy": rounded(acc)}
                                       for label, n, avg, acc in notes.calibration(attempts)],
            "recent_sessions": [self.session_data(s, timeline=False) for s in recent],
        }

    def contest_calibration(self):
        """Ideas written on contests and mashups: how many are still ungraded goes with it, since failed ones are easily left out."""
        rated = contest_notes.rated_notes(self.notebook, self.tracker, mashup.contest_ends(self.records, self.handle), self.options.days)
        return {where: [{"bucket": label, "graded": n, "ungraded": left, "avg_confidence": rounded(avg, 1) if n else None,
                         "accuracy": rounded(acc) if n else None} for label, n, avg, acc, left in rows]
                for where, rows in notes.contest_calibration(rated).items()}

    def smart_topics(self):
        """--smart priorities, only with show_topics: attempts on a letter that is still open count in them, and with a small sample
        the list is that problem's tags. None says that they were left out."""
        if not self.options.show_topics:
            return None
        profile = self.tracker.topic_profile(self.options.min_rating, self.options.max_rating, self.options.training_window)
        ranked = sorted(profile.items(), key=lambda item: (-item[1]["priority"], item[0]))[:training.TOPICS_SHOWN]
        return [{"topic": t, "priority": round(info["priority"], 3), "observations": info["evidence"]} for t, info in ranked]


def contest_summary(report, kind):
    problems = report.get("problems", [])
    return {"contest_id": report["contestId"], "name": report["name"], "started_at": report["started_at"],
            "started_at_iso": iso_utc(report["started_at"]), "finished": report.get("finished"),
            "solved": sum(p.get("status") == "solved" for p in problems), "total_problems": len(problems),
            "score": report.get("score"), "penalty": report.get("penalty"),
            "performance": report.get("performance"), "prior_exposure": report.get("prior_exposure", []),
            **(virtual.live_fields(report) if kind == "live" else {})}


def mashup_timelines(report, upsolve_events, found_notes, found_hints, letters):
    """(events of the contest, events after it), oldest first. Without a report nobody knows when it ended: everything is in the first."""
    more = found_notes + [{"at": h["created_at"], "letter": h["target"]["letter"], "type": "hint",
                           **{field: h.get(field) for field in ("id", "level", "category", "phase", "text", "evaluation")}}
                          for h in found_hints]
    if report is None:
        return sorted(more, key=lambda e: e["at"]), []
    start, end = report["started_at"], report["started_at"] + report["duration_seconds"]

    def submissions(events, field, since, source=False):
        return [{"at": s["at"], field: s["at"] - since, "letter": s["letter"], "type": "submission",
                 **({"source": s["source"]} if source else {}), "verdict": notes.verdict_label(s.get("verdict")), "submission_id": s.get("id")}
                for s in events if s["letter"] in letters]

    during = submissions(report["submissions"], "elapsed_seconds", start)
    during += [{**e, "elapsed_seconds": e["at"] - start} for e in more if e["at"] < end]
    after = [{**e, "since_end_seconds": e["at"] - end} for e in more if e["at"] >= end]
    after += submissions(upsolve_events, "since_end_seconds", end, source=True)
    return sorted(during, key=lambda e: e["at"]), sorted(after, key=lambda e: e["at"])


# --- Document rendering (built from the exact same dict!) -----------------------

def attachment_blocks(entry, label=""):
    """The statement and the code a digest was asked to include, complete, in any scope."""
    doc = []
    for name, blocks in (("statement", artifacts.statement_blocks), ("code", artifacts.code_blocks)):
        if entry.get(name) and (name == "statement" or entry[name]["current"] or entry[name]["snapshots"]):
            doc += [heading(label + name if label else name.capitalize(), 3), *blocks(entry[name], level=4)]
    return doc


def mashup_events(events, header, field):
    """A timeline of a mashup, with the time in `field` under `header`. The confidence and the grade go with each note."""
    return notes.graded_table([(header, ">"), ("Letter", "<"), ("Type", "<"), ("Graded", "<"), ("Detail", "<")],
                              [["—" if e.get(field) is None else duration_label(e[field]), e["letter"],
                                e["type"] + ("" if e.get("confidence") is None else f" ({e['confidence']}%)"),
                                notes.graded_cell(e.get("correct")), e.get("text") or e.get("verdict") or ""] for e in events])


def exposure_label(report):
    """Next to every performance: an estimate on problems seen before doesn't measure a fresh contest. Without a report
    (None) nobody has checked, which isn't the same as "none"."""
    seen = report.get("prior_exposure", [])
    if seen is None:
        return "unknown"
    return f"{', '.join(map(str, seen))} attempted before" if seen else "none"


def or_dash(value, label=str):
    return "—" if value is None else label(value)


def solved_cell(m):
    return or_dash(m["solved_count"], lambda count: f"{count}/{m['problem_count']}")


def problem_title(p):
    return f"{p['contestId']}{p['index']} · {p.get('name', '')}"


def digest_document(data, terminal=False):
    """Render any digest dict as a gitgud_render document (Markdown or terminal)."""
    scope, fresh = data["scope"], data["freshness"]
    facts = [("Freshness", f"{fresh['mode']} ({date_label(fresh['generated_at'])})")]
    if fresh["submissions_age_seconds"] is not None:
        facts.append(("Submissions sync", f"{duration_label(fresh['submissions_age_seconds'])} ago"))
    if fresh["stale_warnings"]:
        facts.append(("Warnings", "; ".join(fresh["stale_warnings"])))
    if fresh["unavailable"]:
        facts.append(("Unavailable", "; ".join(f"{u['component']}: {u['reason']}" for u in fresh["unavailable"])))
    if data["coaching"] is None:
        facts.append(("Coaching", "left out (--no-coaching); `gitgud coach` shows it"))
    blocks = {"overview": overview_blocks, "current": session_blocks, "session": session_blocks, "mashup": mashup_blocks,
              "problem": problem_blocks, "vc": contest_blocks, "live": contest_blocks}[scope["kind"]]
    return [title(f"gitgud digest · {data['handle']} · {scope['kind']}"), fields(facts), *blocks(data)]


def overview_blocks(data):
    doc, active, pointers = [], data["active_problem"], data["mashups"]["pointers"]
    if active:
        doc += [heading("Active problem"),
                fields([("Problem", problem_title(active["problem"])),
                        ("Open", duration_label(active["elapsed_open_seconds"]) + " (including breaks)"),
                        ("Notes / Hints", f"{active['note_count']} notes · {active['hint_count']} hints")])]
    doc += [heading("Mashups"),
            fields([("Latest generated", pointers["latest_generated"] or "none"),
                    ("Latest started", pointers["latest_started"] or "none"),
                    ("Latest finished", pointers["latest_finished"] or "none"),
                    ("Upsolving", ", ".join(pointers["currently_upsolving"]) or "none")])]
    if data["mashups"]["recent"]:
        doc.append(table([("ID", "<"), ("Preset", "<"), ("State", "<"), ("Solved", ">"), ("Open", "<")],
                         [[m["local_id"], m["preset"] or "—",
                           "finished" if m["finished"] else ("started" if m["started"] else "generated"),
                           solved_cell(m), ",".join(m["open_letters"]) or "—"] for m in data["mashups"]["recent"]]))
    practice = data["practice"]
    helped = practice["assistance"]
    doc += [heading("Practice summary"),
            fields([("Sessions", f"{practice['sessions_in_window']} ({practice['counts']['solved']} solved, {practice['counts']['given_up']} given up)"),
                    ("Completion rate", or_dash(practice["completion_rate"], lambda rate: f"{100 * rate:.0f}%")),
                    ("Median time", f"reported {duration_label(practice['median_reported_seconds'])} · open {duration_label(practice['median_open_seconds'])} (incl. breaks)"),
                    ("Assistance", f"{helped['independent']} independent · {helped['no_recorded_assistance']} no recorded · {helped['assisted']} assisted · {helped['unknown']} unknown")])]
    if practice["recent_sessions"]:
        doc.append(table([("Session", "<"), ("Problem", "<"), ("Status", "<"), ("Reported", ">"), ("Assist", "<")],
                         [[s["session_id"][:8], f"{s['problem']['contestId']}{s['problem']['index']}", s["status"],
                           or_dash(s["spent_seconds"], duration_label), s["assistance"]["status"]] for s in practice["recent_sessions"]]))
    for name, label, extra, cell in (("live_contests", "Recent live contests", "Rating", virtual.rating_label),
                                     ("virtual_contests", "Recent virtual contests", "Prior exposure", exposure_label)):
        if data[name]:
            doc += [heading(label), table([("Contest", ">"), ("Solved", ">"), ("Perf", ">"), (extra, "<"), ("Name", "<")],
                                          [[str(v["contest_id"]), f"{v['solved']}/{v['total_problems']}",
                                            virtual.performance_label(v) or "—", cell(v), v["name"]] for v in data[name]])]
            doc += virtual.comparison_blocks(data["live_vs_virtual"]) if name == "live_contests" else []
    if data["smart_topics"]:
        doc += [heading("Weak topics (--smart)"),
                table([("Topic", "<"), ("Priority", ">"), ("Obs", ">")],
                      [[t["topic"], f"{t['priority']:.2f}", str(t["observations"])] for t in data["smart_topics"]])]
    if data["coaching"] is not None:
        doc += [heading("Coaching"), *coach.summary_document(data["coaching"])[1:]]
    return doc


def session_blocks(data):
    s = data["session"]
    doc = [heading(problem_title(s["problem"])),
           fields([("Session", s["session_id"]), ("Status", s["status"]),
                   ("Open", duration_label(s["elapsed_open_seconds"]) + " (including breaks)"),
                   ("Reported", or_dash(s["spent_seconds"], duration_label)),
                   ("Assistance", s["assistance"]["status"])])]
    if s["timeline"]:
        doc += [heading("Timeline", 3),
                table([("Min", ">"), ("Type", "<"), ("Detail", "<")],
                      [[str(e.get("minute", "—")), e["type"], e.get("text") or e.get("verdict") or ""] for e in s["timeline"]])]
    return doc + attachment_blocks(s)


def mashup_blocks(data):
    m = data["mashup"]
    results = {True: "solved", False: "unsolved", None: "—"}
    doc = [heading(f"Mashup {m['local_id']} ({m['preset']})"),
           fields([("Gym", str(m["contest_id"] or "unattached")),
                   ("State", "finished" if m["finished"] else ("in progress" if m["started"] else "generated")),
                   ("Solved", solved_cell(m)), ("Open letters", ", ".join(m["open_letters"]) or "none")]),
           table([("Letter", "<"), ("Result", "<"), ("AC", ">"), ("Rej", ">"), ("Upsolve", "<"), ("Hints", ">")],
                 [[letter, results[info["solved_in_contest"]], or_dash(info["ac_elapsed_seconds"], duration_label),
                   or_dash(info["rejected"]), "upsolved" if info["upsolve"] and info["upsolve"]["solved_at"] else "—",
                   str(len(info["hints"]))] for letter, info in m["problems"].items()])]
    if m["contest_timeline"]:
        doc += [heading("Contest timeline", 3), mashup_events(m["contest_timeline"], "Elapsed", "elapsed_seconds")]
    if m["upsolve_timeline"]:
        doc += [heading("Upsolve timeline", 3), mashup_events(m["upsolve_timeline"], "Since end", "since_end_seconds")]
    return doc + [block for letter, info in m["problems"].items() for block in attachment_blocks(info, f"{letter}: ")]


def problem_blocks(data):
    return [heading(problem_title(data["problem"])),
            fields([("Solved", "yes" if data["solved"] else "no"),
                    ("Sessions", str(len(data["sessions"]))), ("Submissions", str(len(data["submissions"]))),
                    ("Hints", str(len(data["hints"])))]), *attachment_blocks(data)]


def contest_blocks(data):
    live = data["scope"]["kind"] == "live"
    contest = data["live_contest" if live else "virtual_contest"]
    doc = [heading(f"{'Live' if live else 'Virtual'} contest {contest['contest_id']}" + (f" · {contest['name']}" if contest["name"] else "")),
           fields([("Performance", virtual.performance_label(contest) or "unavailable"),
                   ("Score / Penalty", f"{contest['score']} / {contest['penalty']}" if contest["score"] is not None else "unavailable"),
                   *([("Rating", virtual.rating_label(contest))] if live else []),
                   ("Prior exposure", exposure_label(contest))])]
    doc += virtual.comparison_blocks(data["live_vs_virtual"]) if live else []
    doc += [items(contest["notes"], style="dim")] if contest["notes"] else []
    return doc + contest_notes.blocks(contest, "live" if live else "virtual", contest["contest_id"])
