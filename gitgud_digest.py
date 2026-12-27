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
            named = any(ref and len(str(ref)) >= 6 and mid.startswith(str(ref)) for ref in about)  # maybe by its short ID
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


def resolve_mashup(records, handle, selector, tracker):
    """Resolve `latest` / `latest-generated` / `latest-started` / `latest-finished` / `upsolving`
    or a local ID (exact or unique >=6-char prefix) or `gym:CONTEST_ID`."""
    if not records:
        raise NotFoundError("no mashups found for this handle")
    info = classify_mashups(records, handle, tracker)
    by_id = {r["manifest"]["id"]: r for r in records}
    sel = (selector or "latest").strip()
    low = sel.lower()
    if low in ("latest", "latest-generated"):
        target_id = info["latest_generated"]
        if not target_id:
            raise NotFoundError("no generated mashup found")
        return by_id[target_id]
    if low == "latest-started":
        target_id = info["latest_started"]
        if not target_id:
            raise NotFoundError("no started/synced mashup found; pass --refresh or run `gitgud mashup report` first")
        return by_id[target_id]
    if low == "latest-finished":
        target_id = info["latest_finished"]
        if not target_id:
            raise NotFoundError("no finished mashup found; if you just finished one, pass --refresh")
        return by_id[target_id]
    if low in ("upsolving", "latest-upsolving"):
        if not info["currently_upsolving"]:
            raise NotFoundError("no finished mashup with open letters or upsolve activity found")
        return by_id[info["currently_upsolving"][0]]
    if low.startswith("gym:"):
        cid_str = low[4:]
        if not cid_str.isdigit():
            raise ValidationError(f"invalid gym selector {selector!r}; expected gym:CONTEST_ID")
        cid = int(cid_str)
        for r in reversed(records):
            if r.get("contest_id") == cid:
                return r
        raise NotFoundError(f"no mashup attached to Gym {cid}")
    if sel in by_id:
        return by_id[sel]
    if len(sel) >= 6:
        matches = [r for mid, r in by_id.items() if mid.startswith(low)]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ValidationError(f"mashup ID prefix {selector!r} is ambiguous: {', '.join(r['manifest']['id'] for r in matches)}")
    raise NotFoundError(f"no mashup matching {selector!r} (available latest_generated={info['latest_generated']}, "
                        f"latest_finished={info['latest_finished']})")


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


# --- Session serialization ------------------------------------------------------

def serialize_session(session, notebook, tracker, hint_store, handle, show_details=False, show_topics=False,
                      include_timeline=True, include_statement=False, include_code=False, env=None):
    """Build a structured, spoiler-safe representation of one practice session."""
    session = tracker.live_session(session)  # an AC synced by this very run is in the numbers, too
    sid = session["id"]
    entry = notebook.sessions.get(sid) or {}
    hint_record = hints.mine(hint_store, handle)
    session_hints = hints.of_session(hint_record["hints"], session, tracker.identify)
    subs = tracker.session_submissions(session)
    desc = notes.describe(sid, entry, session, subs, tracker.now, session_hints)
    enriched = tracker.enrich(desc["problem"])
    assist = hints.session_assistance(session, hint_record["hints"], hint_record["tracking_since"],
                                      hint_record["confirmations"], tracker.identify)
    out = {
        "session_id": sid,
        "status": session.get("status"),
        "profile": session.get("profile") or entry.get("profile"),
        "chosen": bool(session.get("chosen")),
        "problem": sanitize_problem(enriched, show_details, show_topics),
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
        "first_accepted": desc.get("first_accepted"),
        "idea_minute": desc.get("idea_minute"),
        "first_submission_minute": desc.get("first_submission_minute"),
        "ac_minute": desc.get("ac_minute"),
        "idea_to_submission_minutes": desc.get("idea_to_submission_minutes"),
        "submission_to_idea_minutes": desc.get("submission_to_idea_minutes"),
        "submission_to_ac_minutes": desc.get("submission_to_ac_minutes"),
        "lesson": desc.get("lesson"),
        "blocker": desc.get("blocker"),
        "assistance": assist,
        "note_count": len(desc["notes"]),
        "hint_count": len(session_hints),
    }
    if include_timeline:
        out["notes"] = desc["notes"]
        out["hints"] = [hints.public_hint(h, show_details=show_details) for h in session_hints]
        out["submissions"] = [sanitize_submission(s, show_details, show_topics) for s in subs]
        out["timeline"] = desc["timeline"]
    if include_statement and env is not None:
        p = enriched
        stmt = artifacts.statement_for_problem(env["cache_dir"], p["contestId"], p["index"]) if "contestId" in p else None
        out["statement"] = artifacts.public_statement(stmt) if stmt else None
    if include_code and env is not None:
        p = enriched
        code_stem = f"{p['contestId']}{p['index']}" if "contestId" in p else None
        target = {"kind": "session", "session_id": sid,
                  **({"problem": {"contestId": p["contestId"], "index": p["index"]}} if "contestId" in p else {})}
        out["code"] = artifacts.code_context(
            env["data_dir"], handle, target,
            code_dir=env.get("code_dir"), code_file=env.get("code_file"),
            stems=(code_stem,) if code_stem else (),
            default_ok=(session.get("status") == "active"),
            protected=env.get("protected", ()),
            belongs=artifacts.problem_targets(p, {sid}, tracker.identify) if "contestId" in p else None,
            opened_at=session.get("started_at"), closed_at=session.get("solved_at") or session.get("ended_at"),
        )
    return out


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
            "faster_than_solvers": round(faster, 4) if faster is not None else None,
            "ahead_of_everyone": round(ahead, 4) if ahead is not None else None,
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
            entry["mean_rejections"] = round(target["mean_rejections"], 2) if target["mean_rejections"] is not None else None
        bands = {}
        for band_interval, ref in zip(mreport.rating_bands(interval), found.get("bands", [])):
            label = mreport.range_label(band_interval)
            if ref is None or ref["n"] < mreport.MIN_SAMPLE:
                bands[label] = None
            elif not report["problems"][letter]["solved"]:
                bands[label] = {"solve_rate": round(ref["solved"] / ref["n"], 4)}
            else:
                sh = mreport.shares(ref, gap)[1]
                bands[label] = {"ahead_of_everyone": round(sh, 4) if sh is not None else None}
        entry["by_rating_band"] = bands
        result["letters"][letter] = entry
    return result if any_available or hidden else None


# --- Main digest builder --------------------------------------------------------

def build_digest(env, scope="overview", days=DEFAULT_OVERVIEW_DAYS, limit=DEFAULT_LIMIT,
                 mashup_selector=None, problem_ref=None, session_id=None, contest_id=None,
                 include_code=False, include_statement=False, include_benchmark=True, include_coaching=True,
                 show_details=False, show_topics=False, mode="cached", unavailable=None):
    """Assemble the complete structured context dict (`schema_version: 1`).

    `env` is a dict of already-loaded components:
      handle, now, user, tracker, notebook, mashup_records, coach_store, hint_store,
      catalog_updated_at, submissions_last_checked, cache_dir, data_dir,
      benchmark_range, min_rating, max_rating, training_window,
      code_dir, code_file, protected, contest_data
    Without include_coaching, coach_store isn't used and may be None.
    """
    handle = env["handle"].lower()
    now = env["now"]
    tracker = env["tracker"]
    notebook = env["notebook"]
    records = env["mashup_records"]
    shown = SpoilerFilter(records, handle, tracker, env["user"].get("active"), show_details, show_topics)
    coach_store = shown.store(env["coach_store"], handle) if include_coaching else None
    hint_store = env["hint_store"]
    unavailable = list(unavailable or [])

    base_sessions = tracker.practice_sessions()
    fin_sessions = coach.finished_sessions(base_sessions)
    fin_mashups = coach.finished_mashups(records, handle)

    def coaching(objectives=False, **about):
        """The reviews related to a scope (and the active objectives), or None when coaching is left out."""
        if not include_coaching:
            return None
        active = {"active_objectives": coach.list_objectives(coach_store, handle, fin_sessions, fin_mashups, now, status="active",
                                                             log_since=env["user"].get("created_at"))} if objectives else {}
        return {**active, "related_reviews": coach.list_reviews(coach_store, handle, limit=5, now=now, **about)}

    def make_header(scope_obj, mashup_synced_at=None):
        return {
            "schema_version": SCHEMA_VERSION,
            "handle": handle,
            "scope": scope_obj,
            "spoilers": {"show_details": show_details, "show_topics": show_topics},
            "freshness": build_freshness(mode, now, env.get("catalog_updated_at"),
                                         env.get("submissions_last_checked"), unavailable, mashup_synced_at,
                                         env["user"].get("last_checked")),
        }

    # --- Scope: current active individual problem ---
    if scope == "current":
        active = env["user"].get("active")
        if not active:
            raise NotFoundError("no active individual problem; run `gitgud` to pick one or use another digest scope")
        sid = active.get("session_id")
        session = next((s for s in tracker.data["sessions"] if s["id"] == sid), None)
        if session is None:
            session = {"id": sid or "active", "problem": tracker.enrich(active),
                       "started_at": active.get("picked_at", now), "status": "active",
                       **({"profile": active["profile"]} if active.get("profile") else {}),
                       **({"chosen": True} if active.get("chosen") else {})}
        sdata = serialize_session(session, notebook, tracker, hint_store, handle,
                                  show_details=show_details, show_topics=show_topics,
                                  include_timeline=True, include_statement=include_statement,
                                  include_code=include_code, env=env)
        if include_statement and sdata.get("statement") is None:
            unavailable.append({"component": "statement", "reason": "no cached statement for active problem",
                                "recovery": "capture with gitgud-statement.user.js or `gitgud statement save`"})
        if include_code and sdata.get("code", {}).get("current") is None and not sdata.get("code", {}).get("snapshots"):
            unavailable.append({"component": "code", "reason": sdata["code"].get("unavailable") or "no code linked",
                                "recovery": "link a file with `gitgud code link FILE`"})
        p = session["problem"]
        return {
            **make_header({"kind": "current", "session_id": session["id"]}),
            "session": sdata,
            "coaching": coaching(objectives=True, problem=f"{p['contestId']}{p['index']}"),
        }

    # --- Scope: specific session ---
    if scope == "session":
        session = next((s for s in tracker.data["sessions"] if s["id"] == session_id), None)
        if session is None:
            # Also allow prefix match >= 6 chars
            matches = [s for s in tracker.data["sessions"] if len(session_id or "") >= 6 and s["id"].startswith(session_id)]
            if len(matches) == 1:
                session = matches[0]
            elif len(matches) > 1:
                raise ValidationError(f"session ID prefix {session_id!r} is ambiguous")
            else:
                raise NotFoundError(f"no session matching {session_id!r}")
        sdata = serialize_session(session, notebook, tracker, hint_store, handle,
                                  show_details=show_details, show_topics=show_topics,
                                  include_timeline=True, include_statement=include_statement,
                                  include_code=include_code, env=env)
        if include_statement and sdata.get("statement") is None:
            unavailable.append({"component": "statement", "reason": "no cached statement for this session's problem",
                                "recovery": "capture with gitgud-statement.user.js or `gitgud statement save`"})
        return {
            **make_header({"kind": "session", "session_id": session["id"]}),
            "session": sdata,
            "coaching": coaching(session_id=session["id"]),
        }

    # --- Scope: mashup (full or single letter) ---
    if scope == "mashup":
        record = resolve_mashup(records, handle, mashup_selector, tracker)
        mid = record["manifest"]["id"]
        state = mashup_state_summary(record, handle, tracker)
        report = record.get("reports", {}).get(handle)
        letters_all = [p["letter"] for p in record["manifest"]["problems"]]
        filter_letter = None
        if problem_ref is not None:
            letter = str(problem_ref).strip().upper()
            if letter not in letters_all:
                raise NotFoundError(f"mashup {mid} has no problem {letter!r} (letters: {', '.join(letters_all)})")
            filter_letter = letter
        target_letters = [filter_letter] if filter_letter else letters_all

        m_notes = [{"at": n["at"], "letter": n["letter"], "type": "note", "text": n["text"], "confidence": n.get("confidence"),
                    "correct": n.get("correct"), "number": number}
                   for number, n in enumerate(notebook.mashup_notes(mid), 1) if filter_letter in (None, n["letter"])]
        m_hints = [shown.hint(h) for h in hints.find_hints(hint_store, handle, mashup_id=mid, letter=filter_letter)]
        later = mreport.upsolves(record, report, tracker) if report and report.get("finished") else {"letters": {}, "events": []}
        sources = mashup.source_problems(record, tracker.by_code)

        # Build per-letter spoiler-safe problem entries
        problems_out = {}
        for letter in target_letters:
            prob_report = report["problems"].get(letter) if report else None
            solved_in_contest = bool(prob_report and prob_report.get("solved"))
            upsolve_info = later["letters"].get(letter)
            upsolved = bool(upsolve_info and upsolve_info.get("solved_at") is not None)
            finished = bool(report and report.get("finished"))
            # Original problem identity stays blind unless finished AND --show-details (or --show-topics for tags only)
            is_blind = not (finished and show_details)
            letter_hints = [h for h in m_hints if h["target"].get("letter") == letter]
            entry = {
                "letter": letter,
                "gym_problem_url": (f"https://codeforces.com/gym/{record['contest_id']}/problem/{letter}"
                                    if record.get("contest_id") else None),
                "solved_in_contest": solved_in_contest if report else None,
                "ac_elapsed_seconds": (prob_report["solved_at"] - report["started_at"]
                                       if report and prob_report and prob_report.get("solved_at") is not None else None),
                "since_previous_ac_seconds": mreport.own_gap(report, letter) if report else None,
                "rejected": prob_report.get("rejected") if prob_report else None,
                "attempts": prob_report.get("attempts") if prob_report else None,
                "upsolve": upsolve_info,
                "hints": [hints.public_hint(h, show_details=show_details, blind=is_blind) for h in letter_hints],
            }
            if finished and (show_details or show_topics):
                orig = sources.get(letter)
                if show_details:
                    entry["original"] = sanitize_problem(orig, show_details=True, show_topics=show_topics)
                elif show_topics and orig:
                    entry["tags"] = list(orig.get("tags", []))
            if include_statement:
                orig_for_lookup = sources.get(letter) if (finished and show_details) else None
                stmt = artifacts.statement_for_mashup(env["cache_dir"], mid, letter,
                                                      gym_id=record.get("contest_id"), original=orig_for_lookup)
                entry["statement"] = artifacts.public_statement(stmt, blind=is_blind) if stmt else None
                if stmt is None:
                    unavailable.append({"component": f"statement:{letter}",
                                        "reason": f"no cached statement for mashup {mid} letter {letter}",
                                        "recovery": "capture from the Gym page with gitgud-statement.user.js or `gitgud statement save`"})
            if include_code:
                stems = (f"{mid}/{letter}", f"{record['contest_id']}{letter}" if record.get("contest_id") else letter, letter)
                closed_at = (report["started_at"] + report["duration_seconds"]) if (report and report.get("finished")) else None
                entry["code"] = artifacts.code_context(
                    env["data_dir"], handle, {"kind": "mashup", "mashup_id": mid, "letter": letter},
                    code_dir=env.get("code_dir"), code_file=env.get("code_file"),
                    stems=stems, default_ok=bool(report and not report.get("finished")),
                    blind=is_blind, protected=env.get("protected", ()), closed_at=closed_at,
                )
            problems_out[letter] = entry

        # Contest & upsolve timelines
        contest_timeline = []
        upsolve_timeline = []
        if report:
            start = report["started_at"]
            end = start + report["duration_seconds"]
            for s in report.get("submissions", []):
                if filter_letter and s["letter"] != filter_letter:
                    continue
                contest_timeline.append({"at": s["at"], "elapsed_seconds": s["at"] - start, "letter": s["letter"],
                                         "type": "submission", "verdict": notes.verdict_label(s.get("verdict")),
                                         "submission_id": s.get("id")})
            for n in m_notes:
                if n["at"] < end:
                    contest_timeline.append({**n, "elapsed_seconds": n["at"] - start})
                else:
                    upsolve_timeline.append({**n, "since_end_seconds": n["at"] - end})
            for h in m_hints:
                ev = {"at": h["created_at"], "letter": h["target"]["letter"], "type": "hint",
                      "id": h["id"], "level": h["level"], "category": h["category"],
                      "phase": h["phase"], "text": h["text"], "evaluation": h.get("evaluation")}
                if h["created_at"] < end:
                    ev["elapsed_seconds"] = h["created_at"] - start
                    contest_timeline.append(ev)
                else:
                    ev["since_end_seconds"] = h["created_at"] - end
                    upsolve_timeline.append(ev)
            for s in later.get("events", []):
                if filter_letter and s["letter"] != filter_letter:
                    continue
                upsolve_timeline.append({"at": s["at"], "since_end_seconds": s["at"] - end, "letter": s["letter"],
                                         "type": "submission", "source": s.get("source"),
                                         "verdict": notes.verdict_label(s.get("verdict")), "submission_id": s.get("id")})
            contest_timeline.sort(key=lambda r: r["at"])
            upsolve_timeline.sort(key=lambda r: r["at"])
        else:
            unavailable.append({"component": "mashup_report",
                                "reason": "mashup has no synced participation report yet",
                                "recovery": "pass --refresh or run `gitgud mashup report` after starting/finishing"})
            contest_timeline += m_notes
            for h in m_hints:
                contest_timeline.append({"at": h["created_at"], "letter": h["target"]["letter"], "type": "hint",
                                         "id": h["id"], "level": h["level"], "category": h["category"],
                                         "phase": h["phase"], "text": h["text"], "evaluation": h.get("evaluation")})
            contest_timeline.sort(key=lambda r: r["at"])

        benchmark_out = None
        if include_benchmark and report and report.get("finished") and not report.get("pending"):
            open_ls = [l for l in state["open_letters"]]
            benchmark_out = mashup_benchmark_data(record, report, handle, env["benchmark_range"],
                                                  env["contest_data"], show_details, open_ls)
            if filter_letter and benchmark_out:
                benchmark_out["letters"] = {k: v for k, v in benchmark_out["letters"].items() if k == filter_letter}
            if benchmark_out is None:
                unavailable.append({"component": "benchmark",
                                    "reason": "original round standings not cached locally",
                                    "recovery": "pass --refresh or run `gitgud mashup report` online"})

        return {
            **make_header({"kind": "mashup", "selector": mashup_selector, "mashup_id": mid, "letter": filter_letter},
                          mashup_synced_at=state["synced_at"]),
            "mashup": {
                **state,
                "mode": report.get("mode") if report else None,
                "problems": problems_out,
                "contest_timeline": contest_timeline,
                "upsolve_timeline": upsolve_timeline,
                "benchmark": benchmark_out,
                "participants": report.get("participants", []) if report and len(report.get("participants", [])) > 1 else [],
            },
            # Where the overview has them, too: a newer mashup may be the one that the user means.
            "mashups": {"pointers": {k: v for k, v in classify_mashups(records, handle, tracker).items() if k in POINTERS}},
            "coaching": coaching(objectives=True, mashup_id=mid),
        }

    # --- Scope: single problem ---
    if scope == "problem":
        cid, index = problem_ref
        code_str = f"{cid}{index}"
        enriched = tracker.enrich(tracker.problem_by_code(cid, index))
        identity = tracker.identify(enriched)
        matching_sessions = [tracker.live_session(s) for s in tracker.sessions_on(enriched)]
        # Whoever asks about a problem must not learn that it is a letter still to be solved in some mashup.
        mashup_refs, still_open = [], set()
        for r in records:
            rep = r.get("reports", {}).get(handle)
            finished = bool(rep and rep.get("finished"))
            open_now = mreport.open_letters(r, rep, tracker) if finished else None
            for letter, sp in mashup.source_problems(r, tracker.by_code).items():
                if tracker.identify(sp) != identity:
                    continue
                if show_details or finished and letter not in open_now:
                    mashup_refs.append({"mashup_id": r["manifest"]["id"], "letter": letter, "finished": finished})
                else:
                    still_open.add(r.get("contest_id"))
        subs = sorted((s for s in tracker.submissions.values()
                       if training.solo(s) and tracker.identify(s["problem"]) == identity
                       and not ("mashupId" in s and s["mashupId"] in still_open)),
                      key=lambda s: (s["creationTimeSeconds"], s.get("id", 0)))
        hint_record = hints.mine(hint_store, handle)
        prob_hints = hints.for_problem(hint_record["hints"], enriched, tracker.identify)
        serialized_sessions = [serialize_session(s, notebook, tracker, hint_store, handle,
                                                 show_details=show_details, show_topics=show_topics,
                                                 include_timeline=True, include_statement=False,
                                                 include_code=False, env=env) for s in matching_sessions]
        stmt_out = None
        if include_statement:
            stmt = artifacts.statement_for_problem(env["cache_dir"], cid, index)
            stmt_out = artifacts.public_statement(stmt) if stmt else None
            if stmt is None:
                unavailable.append({"component": "statement", "reason": f"no cached statement for {code_str}",
                                    "recovery": "capture with gitgud-statement.user.js or `gitgud statement save`"})
        code_out = None
        if include_code:
            latest = matching_sessions[-1] if matching_sessions else {}
            is_active = any(s["status"] == "active" for s in matching_sessions)
            code_out = artifacts.code_context(
                env["data_dir"], handle, {"kind": "problem", "problem": {"contestId": cid, "index": index}},
                code_dir=env.get("code_dir"), code_file=env.get("code_file"),
                stems=(code_str,), default_ok=is_active, protected=env.get("protected", ()),
                belongs=artifacts.problem_targets(enriched, {s["id"] for s in matching_sessions}, tracker.identify),
                opened_at=latest.get("started_at"), closed_at=latest.get("solved_at") or latest.get("ended_at"),
            )
        return {
            **make_header({"kind": "problem", "problem": code_str}),
            "problem": sanitize_problem(enriched, show_details, show_topics),
            "solved": identity in tracker.first_accepts(),
            "sessions": serialized_sessions,
            "submissions": [sanitize_submission(s, show_details, show_topics) for s in subs],
            "hints": [hints.public_hint(h, show_details=show_details) for h in prob_hints],
            "mashups": mashup_refs,
            **({"statement": stmt_out} if include_statement else {}),
            **({"code": code_out} if include_code else {}),
            "coaching": coaching(problem=code_str),
        }

    # --- Scope: single contest, virtual or live ---
    if scope in ("vc", "live"):
        kind = "live" if scope == "live" else "virtual"
        rep = next((r for r in virtual.saved_reports(tracker.data, kind) if contest_id in ("latest", r["contestId"])), None)
        mine, wanted = contest_notes.ContestNotes(notebook, kind), None if contest_id == "latest" else contest_id
        newest, synced = mine.without_report(tracker, wanted), virtual.participations(tracker, kind, wanted)
        if rep is None and newest is None:
            which = f"this {kind} contest ({contest_id})"
            if wanted is None:
                which = f"your latest {kind} contest ({synced[0][0]})" if synced else f"any {kind} contest (latest)"
            raise NotFoundError(f"no saved report of {which}; refresh it first")
        contest_id = rep["contestId"] if rep else newest["contest_id"]
        found = contest_notes.evidence(notebook, tracker, kind, contest_id, rep, hints.mine(hint_store, handle)["hints"])
        shown_at = found["note_timing"]["started_at"]
        # Later notes must not go unmentioned: on this contest, played again since, or on another one. Without a report, nor must
        # a later participation, because then what is shown is only the latest one with notes.
        later = [(start, contest_id) for start in mine.noted_starts(tracker, contest_id)]
        if newest and newest["contest_id"] != contest_id:
            later.append((newest["started_at"], newest["contest_id"]))
        if rep is None:
            later += [(start, cid) for cid, start, _, _ in synced]
        start, cid = max(later, default=(shown_at, contest_id))
        if start > shown_at:
            unavailable.append({"component": f"contest_report:{cid}",
                                "reason": f"{mine.label(cid)}, {date_label(start)}, is later than what is shown here and has no saved report",
                                "recovery": f"pass --refresh; `{mine.command} notes {cid}` shows any notes on it"})
        if rep is None:
            unavailable.append({"component": "contest_report", "reason": f"no saved report of {mine.label(contest_id)}, only the notes on it",
                                "recovery": f"pass --refresh or run `{mine.command} {contest_id}` once there is a submission"})
            # None, not []: nobody has checked yet which problems the user had seen.
            rep = {"contestId": contest_id, "name": tracker.contests.get(contest_id, {}).get("name"), "prior_exposure": None,
                   "started_at": shown_at if found["note_timing"]["source"] == "official" else None}
        if found["unassigned_notes"]:
            unavailable.append({"component": "contest_notes",
                                "reason": f"{notes.plural(len(found['unassigned_notes']), 'note')} on this contest can't be tied to a participation (unassigned_notes)",
                                "recovery": "pass --refresh if the contest was played again since the last sync"})
        baseline = tracker.data.get("baseline", {})
        history = baseline.get("rating_history", [])
        probs = []
        for pr in found["problems"]:
            probs.append({
                "problem": sanitize_problem(pr["problem"], show_details, show_topics),
                "status": pr.get("status"),
                "attempts": pr.get("attempts"),
                "failed_attempts": pr.get("failed_attempts"),
                "first_submission_at": pr.get("first_submission_at"),
                "solved_elapsed_seconds": pr.get("solved_elapsed_seconds"),
                "points": pr.get("points"),
                "note_count": pr["note_count"],
                "upsolve": pr["upsolve"],
            })
        return {
            **make_header({"kind": scope, "contest_id": contest_id}),
            f"{kind}_contest": {
                "contest_id": rep["contestId"], "name": rep["name"],
                "started_at": rep["started_at"], "started_at_iso": iso_utc(rep["started_at"]),
                "duration_seconds": rep.get("duration_seconds"), "finished": rep.get("finished"),
                "score": rep.get("score"), "penalty": rep.get("penalty"), "scoring_validated": rep.get("scoring_validated"),
                **(virtual.live_fields(rep) if scope == "live" else {}),
                "rank": rep.get("rank"), "field_size": rep.get("field_size"),
                "performance": rep.get("performance"), "prior_exposure": rep.get("prior_exposure", []),
                **found, "problems": probs, "notes": rep.get("notes", []),  # `notes` are gitgud's remarks, not the user's
            },
            "baseline": {**baseline, "rated_contests": len(history), "rating_history": history[-BASELINE_CONTESTS:]},
            **({"live_vs_virtual": virtual.live_vs_virtual(tracker.data, now)} if scope == "live" else {}),
            "coaching": coaching(**{f"{scope}_id": contest_id}),
        }

    # --- Default Scope: compact longitudinal overview ---
    cutoff = now - days * DAY if days else None
    window_sessions = [s for s in base_sessions if cutoff is None or s.get("ended_at", now) >= cutoff]
    counts = Counter(s["status"] for s in window_sessions)
    completed = [s for s in window_sessions if s["status"] == "solved"]
    open_times = [s["elapsed_seconds"] for s in completed if s.get("elapsed_seconds") is not None]
    spent_times = [s["spent_seconds"] for s in completed if "spent_seconds" in s]
    finished_n = counts["solved"] + counts["given_up"]
    felt_counts = Counter(s["felt"] for s in completed if "felt" in s)
    assist_stats = hints.assistance_stats(window_sessions, hint_store, handle, tracker.identify)

    # Confidence calibration from practice notes in window
    note_attempts = notes.attempts(notebook, tracker, days, hints=hints.mine(hint_store, handle)["hints"])
    cal_rows = [{"bucket": label, "graded": n, "avg_confidence": round(avg, 1) if avg is not None else None,
                 "accuracy": round(acc, 4) if acc is not None else None}
                for label, n, avg, acc in notes.calibration(note_attempts)]

    # Ideas written on contests and mashups: how many are still ungraded goes with it, since failed ones are easily left out
    rated = contest_notes.rated_notes(notebook, tracker, mashup.contest_ends(records, handle), days)
    contest_cal = {where: [{"bucket": label, "graded": n, "ungraded": left, "avg_confidence": round(avg, 1) if n else None,
                            "accuracy": round(acc, 4) if n else None} for label, n, avg, acc, left in rows]
                   for where, rows in notes.contest_calibration(rated).items()}

    recent_sessions = [
        serialize_session(s, notebook, tracker, hint_store, handle, show_details=show_details,
                          show_topics=show_topics, include_timeline=False)
        for s in sorted(window_sessions, key=lambda s: s.get("started_at", 0), reverse=True)[:limit]
    ]

    # Active problem compact summary
    active = env["user"].get("active")
    active_out = None
    if active:
        sid = active.get("session_id")
        active_session = next((tracker.live_session(s) for s in tracker.data["sessions"] if s["id"] == sid), None)
        active_out = {
            "session_id": sid,
            "problem": sanitize_problem(tracker.enrich(active), show_details, show_topics),
            "picked_at": active.get("picked_at"),
            "elapsed_open_seconds": now - active["picked_at"] if active.get("picked_at") else None,
            "profile": active.get("profile"),
            "chosen": bool(active.get("chosen")),
            "note_count": len((notebook.sessions.get(sid) or {}).get("notes", [])) if sid else 0,
            "hint_count": len(hints.of_session(hints.mine(hint_store, handle)["hints"], active_session, tracker.identify))
                          if active_session else 0,
            "attempts": active_session.get("attempts", 0) if active_session else 0,
        }

    # Mashups pointers + recent summaries
    mashup_info = classify_mashups(records, handle, tracker)
    recent_mashups = [m for m in mashup_info["summaries"] if cutoff is None or m["created_at"] >= cutoff][:limit]

    # Recent contests: virtual and live are separate lists, because only a live one has stakes
    recent_contests = {kind: [
        {"contest_id": r["contestId"], "name": r["name"], "started_at": r["started_at"],
         "started_at_iso": iso_utc(r["started_at"]), "finished": r.get("finished"),
         "solved": sum(1 for p in r.get("problems", []) if p.get("status") == "solved"),
         "total_problems": len(r.get("problems", [])), "score": r.get("score"), "penalty": r.get("penalty"),
         "performance": r.get("performance"), "prior_exposure": r.get("prior_exposure", []),
         **(virtual.live_fields(r) if kind == "live" else {})}
        for r in virtual.saved_reports(tracker.data, kind) if cutoff is None or r["started_at"] >= cutoff
    ][:limit] for kind in virtual.KINDS}

    # --smart topic priorities, only with show_topics: attempts on a letter that is still open count in
    # them, and with a small sample the list is that problem's tags. None says that they were left out.
    topics_out = None
    if show_topics:
        profile = tracker.topic_profile(env["min_rating"], env["max_rating"], env["training_window"])
        ranked_topics = sorted(profile.items(), key=lambda item: (-item[1]["priority"], item[0]))[:training.TOPICS_SHOWN]
        topics_out = [{"topic": t, "priority": round(info["priority"], 3), "observations": info["evidence"]}
                      for t, info in ranked_topics]

    return {
        **make_header({"kind": "overview", "days": days, "limit": limit}),
        "active_problem": active_out,
        "mashups": {
            "pointers": {k: mashup_info[k] for k in POINTERS},
            "total": len(mashup_info["summaries"]),
            "recent": recent_mashups,
        },
        "practice": {
            "sessions_in_window": len(window_sessions),
            "counts": {k: counts[k] for k in ("solved", "given_up", "replaced", "active", "logged")},
            "completion_rate": round(counts["solved"] / finished_n, 4) if finished_n else None,
            "median_open_seconds": statistics.median(open_times) if open_times else None,
            "median_reported_seconds": statistics.median(spent_times) if spent_times else None,
            "felt": {f: felt_counts[f] for f in training.FEELINGS},
            "assistance": assist_stats,
            "confidence_calibration": cal_rows,
            "recent_sessions": recent_sessions,
        },
        "virtual_contests": recent_contests["virtual"],
        "live_contests": recent_contests["live"],
        "live_vs_virtual": virtual.live_vs_virtual(tracker.data, now),
        "contest_calibration": contest_cal,
        "smart_topics": topics_out,
        "coaching": coach.coaching_summary(coach_store, handle, fin_sessions, fin_mashups, now, env["user"].get("created_at"),
                                           coach.played_contests(virtual.saved_reports(tracker.data, "virtual")),
                                           coach.played_contests(virtual.saved_reports(tracker.data, "live")))
                    if include_coaching else None,
    }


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


def digest_document(data, terminal=False):
    """Render any digest dict as a gitgud_render document (Markdown or terminal)."""
    scope = data["scope"]
    fresh = data["freshness"]
    doc = [title(f"gitgud digest · {data['handle']} · {scope['kind']}")]
    fresh_fields = [("Freshness", f"{fresh['mode']} ({date_label(fresh['generated_at'])})")]
    if fresh["submissions_age_seconds"] is not None:
        fresh_fields.append(("Submissions sync", f"{duration_label(fresh['submissions_age_seconds'])} ago"))
    if fresh["stale_warnings"]:
        fresh_fields.append(("Warnings", "; ".join(fresh["stale_warnings"])))
    if fresh["unavailable"]:
        fresh_fields.append(("Unavailable", "; ".join(f"{u['component']}: {u['reason']}" for u in fresh["unavailable"])))
    if data["coaching"] is None:
        fresh_fields.append(("Coaching", "left out (--no-coaching); `gitgud coach` shows it"))
    doc.append(fields(fresh_fields))

    kind = scope["kind"]
    if kind == "overview":
        if data["active_problem"]:
            ap = data["active_problem"]
            p = ap["problem"]
            doc += [heading("Active problem"),
                    fields([("Problem", f"{p['contestId']}{p['index']} · {p.get('name', '')}"),
                            ("Open", duration_label(ap["elapsed_open_seconds"]) + " (including breaks)"),
                            ("Notes / Hints", f"{ap['note_count']} notes · {ap['hint_count']} hints")])]
        ptrs = data["mashups"]["pointers"]
        doc += [heading("Mashups"),
                fields([("Latest generated", ptrs["latest_generated"] or "none"),
                        ("Latest started", ptrs["latest_started"] or "none"),
                        ("Latest finished", ptrs["latest_finished"] or "none"),
                        ("Upsolving", ", ".join(ptrs["currently_upsolving"]) or "none")])]
        if data["mashups"]["recent"]:
            doc.append(table([("ID", "<"), ("Preset", "<"), ("State", "<"), ("Solved", ">"), ("Open", "<")],
                             [[m["local_id"], m["preset"] or "—",
                               "finished" if m["finished"] else ("started" if m["started"] else "generated"),
                               f"{m['solved_count']}/{m['problem_count']}" if m["solved_count"] is not None else "—",
                               ",".join(m["open_letters"]) or "—"] for m in data["mashups"]["recent"]]))
        pr = data["practice"]
        a = pr["assistance"]
        doc += [heading("Practice summary"),
                fields([("Sessions", f"{pr['sessions_in_window']} ({pr['counts']['solved']} solved, {pr['counts']['given_up']} given up)"),
                        ("Completion rate", f"{100 * pr['completion_rate']:.0f}%" if pr["completion_rate"] is not None else "—"),
                        ("Median time", f"reported {duration_label(pr['median_reported_seconds'])} · open {duration_label(pr['median_open_seconds'])} (incl. breaks)"),
                        ("Assistance", f"{a['independent']} independent · {a['no_recorded_assistance']} no recorded · {a['assisted']} assisted · {a['unknown']} unknown")])]
        if pr["recent_sessions"]:
            doc.append(table([("Session", "<"), ("Problem", "<"), ("Status", "<"), ("Reported", ">"), ("Assist", "<")],
                             [[s["session_id"][:8], f"{s['problem']['contestId']}{s['problem']['index']}",
                               s["status"], duration_label(s["spent_seconds"]) if s["spent_seconds"] is not None else "—",
                               s["assistance"]["status"]] for s in pr["recent_sessions"]]))
        if data["live_contests"]:
            doc += [heading("Recent live contests"),
                    table([("Contest", ">"), ("Solved", ">"), ("Perf", ">"), ("Rating", "<"), ("Name", "<")],
                          [[str(v["contest_id"]), f"{v['solved']}/{v['total_problems']}",
                            f"{v['performance']['bound']}{v['performance']['rating']}" if v.get("performance") else "—",
                            virtual.rating_label(v), v["name"]] for v in data["live_contests"]]),
                    *virtual.comparison_blocks(data["live_vs_virtual"])]
        if data["virtual_contests"]:
            doc += [heading("Recent virtual contests"),
                    table([("Contest", ">"), ("Solved", ">"), ("Perf", ">"), ("Prior exposure", "<"), ("Name", "<")],
                          [[str(v["contest_id"]), f"{v['solved']}/{v['total_problems']}",
                            f"{v['performance']['bound']}{v['performance']['rating']}" if v.get("performance") else "—",
                            exposure_label(v), v["name"]] for v in data["virtual_contests"]])]
        if data["smart_topics"]:
            doc += [heading("Weak topics (--smart)"),
                    table([("Topic", "<"), ("Priority", ">"), ("Obs", ">")],
                          [[t["topic"], f"{t['priority']:.2f}", str(t["observations"])] for t in data["smart_topics"]])]
        if data["coaching"] is not None:
            doc += [heading("Coaching"), *coach.summary_document(data["coaching"])[1:]]
        return doc

    if kind in ("current", "session"):
        s = data["session"]
        p = s["problem"]
        doc += [heading(f"{p['contestId']}{p['index']} · {p.get('name', '')}"),
                fields([("Session", s["session_id"]), ("Status", s["status"]),
                        ("Open", duration_label(s["elapsed_open_seconds"]) + " (including breaks)"),
                        ("Reported", duration_label(s["spent_seconds"]) if s["spent_seconds"] is not None else "—"),
                        ("Assistance", s["assistance"]["status"])])]
        if s.get("timeline"):
            doc += [heading("Timeline", 3),
                    table([("Min", ">"), ("Type", "<"), ("Detail", "<")],
                          [[str(ev.get("minute", "—")), ev["type"],
                            ev.get("text") or ev.get("verdict") or ""] for ev in s["timeline"]])]
        return doc + attachment_blocks(s)

    if kind == "mashup":
        m = data["mashup"]
        doc += [heading(f"Mashup {m['local_id']} ({m['preset']})"),
                fields([("Gym", str(m["contest_id"] or "unattached")),
                        ("State", "finished" if m["finished"] else ("in progress" if m["started"] else "generated")),
                        ("Solved", f"{m['solved_count']}/{m['problem_count']}" if m["solved_count"] is not None else "—"),
                        ("Open letters", ", ".join(m["open_letters"]) or "none")])]
        rows = []
        for letter, info in m["problems"].items():
            ac = duration_label(info["ac_elapsed_seconds"]) if info["ac_elapsed_seconds"] is not None else "—"
            up = "upsolved" if info.get("upsolve") and info["upsolve"].get("solved_at") else "—"
            rows.append([letter, "solved" if info["solved_in_contest"] else ("unsolved" if info["solved_in_contest"] is False else "—"),
                         ac, str(info["rejected"]) if info["rejected"] is not None else "—", up, str(len(info["hints"]))])
        doc.append(table([("Letter", "<"), ("Result", "<"), ("AC", ">"), ("Rej", ">"), ("Upsolve", "<"), ("Hints", ">")], rows))
        if m["contest_timeline"]:
            doc += [heading("Contest timeline", 3), mashup_events(m["contest_timeline"], "Elapsed", "elapsed_seconds")]
        if m["upsolve_timeline"]:
            doc += [heading("Upsolve timeline", 3), mashup_events(m["upsolve_timeline"], "Since end", "since_end_seconds")]
        return doc + [block for letter, info in m["problems"].items() for block in attachment_blocks(info, f"{letter}: ")]

    if kind == "problem":
        p = data["problem"]
        doc += [heading(f"{p['contestId']}{p['index']} · {p.get('name', '')}"),
                fields([("Solved", "yes" if data["solved"] else "no"),
                        ("Sessions", str(len(data["sessions"]))), ("Submissions", str(len(data["submissions"]))),
                        ("Hints", str(len(data["hints"])))])]
        return doc + attachment_blocks(data)

    if kind in ("vc", "live"):
        vc = data["live_contest" if kind == "live" else "virtual_contest"]
        perf = vc.get("performance")
        doc += [heading(f"{'Live' if kind == 'live' else 'Virtual'} contest {vc['contest_id']}" + (f" · {vc['name']}" if vc["name"] else "")),
                fields([("Performance", f"{perf['bound']}{perf['rating']}" if perf else "unavailable"),
                        ("Score / Penalty", f"{vc['score']} / {vc['penalty']}" if vc["score"] is not None else "unavailable"),
                        *([("Rating", virtual.rating_label(vc))] if kind == "live" else []),
                        ("Prior exposure", exposure_label(vc))])]
        doc += virtual.comparison_blocks(data["live_vs_virtual"]) if kind == "live" else []
        doc += [items(vc["notes"], style="dim")] if vc["notes"] else []
        return doc + contest_notes.blocks(vc, "live" if kind == "live" else "virtual", vc["contest_id"])

    return doc
