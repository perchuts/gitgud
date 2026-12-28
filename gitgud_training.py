"""Practice tracking: the submission log, gitgud sessions, and --smart topic weighting.

Session timing: "time open" (suggestion to first AC) is measured automatically but includes
breaks; how long the user really worked, and how hard the problem felt, are only known from what
they report with `gitgud done TIME FEEL` (or `gitgud give-up TIME`).
Problems solved outside gitgud can be added with `gitgud log PROBLEM TIME FEEL` as "logged"
sessions: they have no time open (nothing was suggested), but feed --smart like any solve.

A session is active until it ends as solved (its first solo AC was synced: never assumed), given_up, replaced (`gitgud skip`,
which isn't a give-up), already_solved (before it was suggested) or logged. The two times never mix: "time open" always says
that it includes breaks, and `spent_seconds` is the user's own estimate. gitgud doesn't look for breaks itself: pause / resume
was tried and dropped, because forgetting to resume made solves look too fast.
"""

import json
import os
import random
import statistics
import tempfile
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from gitgud_render import Span, fields, heading, para, table, title

try:
    import fcntl
except ImportError:  # not POSIX: writes stay atomic, but concurrent writers are not serialized
    fcntl = None

DAY = 86400
MIN_ID_PREFIX = 6  # a shorter start of a mashup or session ID isn't taken for it
PENDING = {None, "TESTING", "SUBMITTED"}
NON_PENALIZED = PENDING | {"COMPILATION_ERROR", "REJECTED", "FAILED"}

# --- --smart tuning ----------------------------------------------------------
# topic_profile() turns past attempts into a "loss" in [0, 1] per problem:
# unsolved / given up = UNSOLVED_LOSS; solved = a wrong-submission part plus a slowness part plus
# a felt part, so even the worst solve (MAX_FAILED_ATTEMPTS_LOSS + SLOW_SOLVE_LOSS +
# FELT_LOSS["hard"]) stays below unsolved.
UNSOLVED_LOSS = 1.0
FAILED_ATTEMPT_LOSS = .1          # per wrong submission before the AC ...
MAX_FAILED_ATTEMPTS_LOSS = .4     # ... capped here
# Slowness uses the time reported with `gitgud done TIME`: SLOW_SOLVE_LOSS * min(1, spent / SLOW_SOLVE_SECONDS),
# so a solve that took SLOW_SOLVE_SECONDS or longer gets the full SLOW_SOLVE_LOSS. Solves without
# a report (including contest solves) get the average slowness of reported solves of similar
# rating, so not reporting never makes a topic look easier or harder.
SLOW_SOLVE_LOSS = .3
SLOW_SOLVE_SECONDS = 3 * 3600
# How a solve felt (`gitgud done easy|ok|hard`) adds FELT_LOSS[feeling]. Like slowness, solves
# without a report get the average of reported feelings at similar ratings, so not
# reporting is neutral.
FEELINGS = ("easy", "ok", "hard")
FELT_LOSS = {"easy": -.15, "ok": 0.0, "hard": .15}
# A skipped problem (`gitgud skip`, status "replaced") is weak evidence, and only after a wrong
# submission: without one, the user may just not have liked it or have switched profiles.
REPLACED_SESSION_WEIGHT = .25
# Older evidence fades: its weight halves every RECENCY_HALF_LIFE_DAYS.
RECENCY_HALF_LIFE_DAYS = 90
# Losses are compared with the other attempts of similar rating, so a topic only counts as weak if
# it went worse than they did (see RatingAverage). An attempt at the same rating counts fully, less
# the further away it is, and not at all from SIMILAR_RATING_RANGE on. The average of all the other
# attempts counts like OVERALL_AVERAGE_WEIGHT attempts more, so that a rating with little or no
# other evidence still has something to be compared with.
SIMILAR_RATING_RANGE = 200
OVERALL_AVERAGE_WEIGHT = 2
# Topic priority = NEUTRAL_PRIORITY + residual / (weight + PRIORITY_PRIOR_WEIGHT): the prior
# weight shrinks topics with little evidence toward neutral.
NEUTRAL_PRIORITY = .5
PRIORITY_PRIOR_WEIGHT = 2
# choose(): a problem's pick weight is 1 + SMART_MAX_BOOST * (priority - neutral) for weak
# topics, so every candidate keeps some chance of being picked.
SMART_MAX_BOOST = 4
# Problems suggested within the cooldown get their pick weight multiplied by RESUGGEST_WEIGHT.
RESUGGEST_COOLDOWN_DAYS = 14
RESUGGEST_WEIGHT = .2

# --- reports -------------------------------------------------------------------
RECENT_SESSIONS = 10   # `gitgud stats` lists this many sessions, newest first
TOPICS_SHOWN = 10      # `gitgud topics` lists this many topics, weakest first
# Session statuses as reports name them ("replaced" is what `gitgud skip` does), and their colors.
STATUS_LABELS = {"active": "active", "solved": "solved", "given_up": "given up", "replaced": "skipped",
                 "already_solved": "already solved", "logged": "logged"}
STATUS_STYLES = {"active": "warn", "solved": "good", "given_up": "bad", "replaced": "dim", "already_solved": "dim"}


class GitgudError(RuntimeError):
    """An expected failure with an exit code agents can rely on: 1 = other, 2 = invalid arguments or
    input, 3 = nothing matches or the data isn't available locally, 4 = Codeforces API / key problem.
    Subclasses RuntimeError, so code that already catches that keeps working."""
    exit_code = 1


class ValidationError(GitgudError):
    exit_code = 2


class NotFoundError(GitgudError):
    exit_code = 3


class ApiError(GitgudError):
    exit_code = 4


@contextmanager
def file_lock(path):
    """Serialize writers of one durable file across processes (an advisory lock on a sibling file),
    so two agents saving at the same time never lose each other's records."""
    if fcntl is None:
        yield
        return
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(f".{path.name}.lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def update_json_file(path, load, mutate):
    """Read-modify-write a durable JSON file under file_lock: `load(path)` must raise on an
    unreadable file (never start over from an empty store), `mutate(data)` changes it in place and
    returns the result of the call. The file is written atomically, and only when it changed."""
    with file_lock(path):
        data = load(path)
        before = json.dumps(data, sort_keys=True)
        result = mutate(data)
        if json.dumps(data, sort_keys=True) != before:
            save_json(path, data)
        return result


def load_handles(path, what, version=1):
    """A durable store of records per handle ({"version", "handles"}); empty only if the file doesn't exist. An unreadable or unknown
    file raises: starting over would overwrite what can't be rebuilt. `what` it holds is for the message."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {"version": version, "handles": {}}
    except (OSError, ValueError) as error:
        raise GitgudError(f"can't read your {what} in {path} ({error}); "
                          "fix or move that file (gitgud won't overwrite it)") from error
    if not isinstance(data, dict) or data.get("version") != version or not isinstance(data.get("handles"), dict):
        raise GitgudError(f"{path} doesn't have {what} this gitgud understands (expected version {version}); "
                          "fix or move that file (gitgud won't overwrite it)")
    return data


MISSING = object()  # a key one side of merge_changes doesn't have


def record_id(item):
    """What tells two saved records apart: a mashup's manifest ID, a session's (or submission's) ID, or
    the session of an active problem. None for anything else."""
    if not isinstance(item, dict):
        return None
    manifest = item.get("manifest")
    return manifest.get("id") if isinstance(manifest, dict) else item.get("id", item.get("session_id"))


def merge_changes(base, mine, disk):
    """What to save when the file changed while this process worked on its own copy: `base` is what it
    read, `mine` what it made of it, `disk` what the file says now. Only what this process changed is
    applied to `disk`, so a run that waited on the network or on the user can't undo what another
    terminal saved meanwhile. If both changed the same value, this process wins.

    Records are never blended: two different ones (say, two active problems) are taken whole, and of
    two syncs of the same mashup report the newer one stays.
    """
    if mine == base:
        return disk
    if disk == base:
        return mine
    if isinstance(mine, dict) and isinstance(disk, dict):
        if record_id(mine) != record_id(disk):
            return mine
        if mine.get("synced_at") != disk.get("synced_at"):
            return max(mine, disk, key=lambda report: report.get("synced_at") or 0)
        base = base if isinstance(base, dict) else {}
        merged = {name: merge_changes(*(side.get(name, MISSING) for side in (base, mine, disk)))
                  for name in [*disk, *(name for name in mine if name not in disk)]}
        return {name: value for name, value in merged.items() if value is not MISSING}
    if isinstance(mine, list) and isinstance(disk, list):
        base = base if isinstance(base, list) else []
        by_id = [{record_id(item): item for item in side} for side in (base, mine, disk)]
        if all(None not in ids and len(ids) == len(side) for ids, side in zip(by_id, (base, mine, disk))):
            return list(merge_changes(*by_id).values())
        if mine[:len(base)] == base == disk[:len(base)]:  # a log both only added to, like the suggestions
            return disk + mine[len(base):]
    return mine


def save_json(path, data):
    """Replace caches atomically so an interrupted write retains the previous file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=f".{path.name}.", delete=False) as output:
            temporary = Path(output.name)
            json.dump(data, output, ensure_ascii=False, indent=2, sort_keys=True)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def duration_label(seconds):
    if seconds is None:
        return "unknown"
    minutes = max(0, int(seconds)) // 60
    if minutes >= 1440:
        return f"{minutes // 1440}d {minutes % 1440 // 60}h"
    if minutes >= 60:
        return f"{minutes // 60}h {minutes % 60}m"
    return f"{minutes}m {max(0, int(seconds)) % 60}s"


def date_label(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def local_label(timestamp):
    """A contest is remembered by the local clock, unlike the UTC dates of the training log."""
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")


def key(problem):
    return f"{problem['contestId']}:{problem['index']}"


def problem_url(p):
    return f"https://codeforces.com/contest/{p['contestId']}/problem/{p['index']}"


def solo(submission):
    author = submission.get("author", {})
    return not author.get("teamId") and len(author.get("members", [])) <= 1


def attempt_loss(solved, failed_attempts, slowness=0.0, felt=0.0):
    """How badly an attempt went, below UNSOLVED_LOSS for any solve (see the --smart tuning constants).

    `slowness` in [0, 1] is how slow a solve was (see slowness()); `felt` is a FELT_LOSS value.
    Both are ignored when unsolved.
    """
    if not solved:
        return UNSOLVED_LOSS
    return (min(MAX_FAILED_ATTEMPTS_LOSS, FAILED_ATTEMPT_LOSS * failed_attempts)
            + SLOW_SOLVE_LOSS * slowness + felt)


def slowness(spent_seconds):
    """A reported working time as a fraction of SLOW_SOLVE_SECONDS, capped at 1."""
    return min(1.0, spent_seconds / SLOW_SOLVE_SECONDS)


def attempt_summary(submissions):
    """Summarize one person's submissions to one problem (any order).

    attempts / failed_attempts count submissions up to the first AC (compile errors and
    similar don't count as failed); times are unix timestamps or None.
    """
    ordered = sorted(submissions, key=lambda s: (s["creationTimeSeconds"], s.get("id", 0)))
    accepted = [s for s in ordered if s.get("verdict") == "OK"]
    first_ac = accepted[0]["creationTimeSeconds"] if accepted else None
    before_ac = [s for s in ordered if first_ac is None or s["creationTimeSeconds"] <= first_ac]
    first = ordered[0]["creationTimeSeconds"] if ordered else None
    return {
        "attempts": len(before_ac),
        "failed_attempts": sum(s.get("verdict") not in NON_PENALIZED | {"OK"} for s in before_ac),
        "first_submission_at": first,
        "solved_at": first_ac,
        "submission_span_seconds": first_ac - first if first_ac is not None else None,
        "pending": any(s.get("verdict") in PENDING for s in ordered),
    }


def later_work(submissions):
    """(summary, the submissions it covers, oldest first) of an upsolve: one person's submissions to one problem after a contest, up
    to the first AC. `solved_at` is None if there is none yet."""
    summary = attempt_summary(submissions)
    solved_at = summary["solved_at"]
    kept = sorted((s for s in submissions if solved_at is None or s["creationTimeSeconds"] <= solved_at),
                  key=lambda s: (s["creationTimeSeconds"], s.get("id", 0)))
    return {field: summary[field] for field in ("solved_at", "attempts", "failed_attempts", "pending")}, kept


class RatingAverage:
    """What to expect of an attempt at some rating, from (rating, value, weight) samples: their
    average, weighted by how close their rating is and pulled toward the overall average.

    There are no rating bands: a lone failure at the top of someone's range would be alone in its
    band, equal to its own average, and never count.
    """

    def __init__(self, samples):
        self.by_rating = defaultdict(lambda: [0.0, 0.0])  # rating -> [sum of weights, weighted sum of values]
        for rating, value, weight in samples:
            self.by_rating[rating][0] += weight
            self.by_rating[rating][1] += weight * value

    def at(self, rating, default, leave_out=None):
        """The average at `rating`, or `default` without samples. `leave_out` = the (value, weight)
        of a sample at that rating to compare with the others, so that it can't hide itself."""
        value, weight = leave_out or (0.0, 0.0)
        near_weight = near_sum = all_weight = all_sum = 0.0
        for other, (total, weighted) in self.by_rating.items():
            if other == rating:
                total, weighted = max(0.0, total - weight), weighted - weight * value
            similarity = max(0.0, 1 - abs(other - rating) / SIMILAR_RATING_RANGE)
            near_weight += similarity * total
            near_sum += similarity * weighted
            all_weight += total
            all_sum += weighted
        if all_weight < 1e-9:  # only rounding is left of the sample taken out
            return default
        return ((near_sum + OVERALL_AVERAGE_WEIGHT * all_sum / all_weight)
                / (near_weight + OVERALL_AVERAGE_WEIGHT))


class Tracker:
    """The practice log for one handle, stored in solved_cache.json under "training".

    `data` is the mutable cache dict (submissions, sessions, virtual_reports, live_reports, baseline);
    `identify` maps a problem to its identity (Div.1/Div.2 copies compare equal);
    `now` is the reference time for "active" sessions and recency weighting.
    """

    def __init__(self, data, problems, contests, identify, now):
        self.data = data
        self.contests = contests
        self.identify = identify
        self.now = now
        self.by_code = {key(p): p for p in problems if "contestId" in p and "index" in p}
        self.catalog = {identify(p): p for p in self.by_code.values()}
        for field, default in (("submissions", {}), ("sessions", []), ("virtual_reports", {}), ("live_reports", {})):
            data.setdefault(field, default)
        # The raw cache stays in Codeforces coordinates. After sync a mashup can supply an
        # in-memory view in original problem coordinates, including private submissions.
        self.submissions = data["submissions"]

    def enrich(self, problem):
        """`problem` with what the catalog knows and it doesn't: a problem started right after its
        round was saved without a rating and with an empty list of tags."""
        catalog = self.catalog.get(self.identify(problem), {})
        result = {**catalog, **problem}
        for field in ("rating", "tags", "points"):
            if not result.get(field) and field in catalog:
                result[field] = catalog[field]
        return result

    def problem_by_code(self, contest_id, index):
        """What is known about a problem from its code: the catalog's entry, else (the catalog lists a
        shared task under one division only) the problem as a session or a submission has it."""
        code = f"{contest_id}:{index}"
        if code in self.by_code:
            return self.by_code[code]
        met = (item["problem"] for item in [*self.data["sessions"], *self.submissions.values()])
        return next((p for p in met if key(p) == code), {"contestId": contest_id, "index": index})

    def sessions_on(self, problem):
        """Every session on a problem, whichever division's code it was picked under, oldest first."""
        identity = self.identify(problem)
        return sorted((s for s in self.data["sessions"] if self.identify(s["problem"]) == identity),
                      key=lambda s: s["started_at"])

    def find_session(self, session_id):
        """A session by its ID, or by the start of it."""
        found = [s for s in self.data["sessions"] if s["id"] == session_id]
        if not found and len(session_id) >= MIN_ID_PREFIX:
            found = [s for s in self.data["sessions"] if s["id"].startswith(session_id)]
        if len(found) > 1:
            raise ValidationError(f"session ID prefix {session_id!r} is ambiguous")
        if not found:
            raise NotFoundError(f"no session matching {session_id!r}")
        return found[0]

    def observe(self, submissions):
        for submission in submissions:
            p = submission.get("problem", {})
            ts = submission.get("creationTimeSeconds")
            if "contestId" not in p and "contestId" in submission:
                p = {**p, "contestId": submission["contestId"]}
            if "contestId" not in p or "index" not in p or not isinstance(ts, int):
                continue
            if not p.get("name") and key(p) in self.by_code:
                p = {**self.by_code[key(p)], **p}
            author = submission.get("author", {})
            identifier = str(submission.get("id", f"{key(p)}:{ts}:{author.get('participantType')}"))
            self.data["submissions"][identifier] = {
                field: submission[field]
                for field in ("id", "contestId", "creationTimeSeconds", "relativeTimeSeconds", "verdict", "points",
                              "passedTestCount")
                if field in submission
            }
            stored = self.data["submissions"][identifier]
            stored["problem"] = {
                field: p[field]
                for field in ("contestId", "index", "name", "type", "rating", "tags", "points")
                if field in p
            }
            stored["author"] = {
                field: author[field]
                for field in ("participantType", "startTimeSeconds", "teamId", "members")
                if field in author
            }

    def first_accepts(self):
        """The earliest accepted submission for each solved problem, keyed by identity."""
        first = {}
        for s in self.submissions.values():
            if s.get("verdict") != "OK" or not solo(s):
                continue
            identity = self.identify(s["problem"])
            if identity not in first or s["creationTimeSeconds"] < first[identity]["creationTimeSeconds"]:
                first[identity] = s
        return first

    def ensure_session(self, active):
        """Return the practice session for the active problem, creating it if needed."""
        if not active or not isinstance(active.get("picked_at"), int):
            return None
        session_id = active.setdefault("session_id", uuid4().hex)
        for session in self.data["sessions"]:
            if session["id"] == session_id:
                return session
        problem = self.enrich(active)
        session = {
            "id": session_id,
            "problem": problem,
            "started_at": active["picked_at"],
            "status": "active",
        }
        if problem.get("profile"):  # the config profile that picked it; see gitgud.pick
            session["profile"] = problem.pop("profile")
        if problem.pop("chosen", False):  # chosen by the user with `gitgud start`, not picked
            session["chosen"] = True
        self.data["sessions"].append(session)
        return session

    def submissions_by_problem(self):
        """Solo submissions grouped by problem identity (both divisions' copies together).
        Team submissions are left out: they never count as personal attempts."""
        groups = defaultdict(list)
        for s in self.submissions.values():
            if solo(s) and "mashupId" not in s:
                groups[self.identify(s["problem"])].append(s)
        return groups

    def session_submissions(self, session, by_problem=None):
        """A session's solo submissions, oldest first: those to its problem from the suggestion
        until the session ended (until now while it is active). Pass submissions_by_problem()
        as `by_problem` when looking at many sessions, so it is computed once."""
        if by_problem is None:
            by_problem = self.submissions_by_problem()
        end = session.get("ended_at", self.now)
        return sorted((s for s in by_problem.get(self.identify(session["problem"]), [])
                       if session["started_at"] <= s["creationTimeSeconds"] <= end),
                      key=lambda s: (s["creationTimeSeconds"], s.get("id", 0)))

    def live_session(self, session):
        """A copy of an active session with what the synced submissions say by now (attempts, first
        submission, AC). Only update_active stores that, and read-only commands never call it."""
        if session["status"] != "active":
            return session
        return {**session, **attempt_summary(self.session_submissions(session))}

    def update_active(self, active, already_solved=False, close_as=None):
        """Refresh the active problem's session from synced submissions; close it when solved,
        or as `close_as` (given_up / replaced). Returns the session if this call closed it."""
        session = self.ensure_session(active)
        if session is None or session["status"] != "active":
            return None
        summary = attempt_summary(self.session_submissions(session))
        session.update(summary)
        if summary["solved_at"] is not None:
            session.update(status="solved", ended_at=summary["solved_at"],
                           elapsed_seconds=summary["solved_at"] - session["started_at"])
        elif already_solved:
            # An old active problem may have been solved before it was suggested.
            # Do not turn that into a negative or invented solve time.
            session.update(status="already_solved", ended_at=self.now)
        elif close_as:
            session.update(status=close_as, ended_at=self.now,
                           elapsed_seconds=max(0, self.now - session["started_at"]))
        return session if session["status"] != "active" else None

    def last_closed(self, statuses=("solved", "given_up", "replaced", "already_solved")):
        """The most recently closed session with one of `statuses`, or None."""
        closed = [(s["ended_at"], i, s) for i, s in enumerate(self.data["sessions"]) if s["status"] in statuses]
        return max(closed, key=lambda item: item[:2], default=(None, None, None))[2]  # ties: latest in the log

    def log_solve(self, contest_id, index, seconds=None, felt=None):
        """Record a problem solved outside gitgud as a "logged" session, so --smart learns from
        it like from a gitgud solve. Returns a message for the user.

        Like every solve, it must be backed by a solo Accepted in the synced submissions. It has
        no time open (nothing was suggested), so `seconds` is not capped; started_at / ended_at are
        the first submission / first AC. Logging the same problem again overwrites the report.
        Refused for a problem gitgud already tracked as a solved session (use `gitgud done`) or
        one attempted in a contest / virtual contest, which --smart already counts (an upsolve
        must not turn that attempt into a success).
        """
        name = f"{contest_id}{index}"
        known = [s for s in self.submissions.values()
                 if s["problem"]["contestId"] == contest_id and s["problem"]["index"] == index]
        if not known:
            return f"Not logged: no submissions to {name} in your Codeforces history."
        identity = self.identify(known[0]["problem"])
        matching = [s for s in self.submissions.values()
                    if self.identify(s["problem"]) == identity and solo(s)]
        summary = attempt_summary(matching)
        if summary["solved_at"] is None:
            return f"Not logged: you have no Accepted solo submission on {name} yet."
        for session in self.data["sessions"]:
            if self.identify(session["problem"]) == identity and session["status"] == "solved":
                return (f"Not logged: {session_label(session)} is already a gitgud session; "
                        "report on it with `gitgud done TIME FEEL` instead.")
        if self.attempted_in_contest(identity):
            return (f"Not logged: you attempted {name} in a contest or virtual contest, "
                    "which --smart already counts.")
        session = next((s for s in self.data["sessions"]
                        if s["status"] == "logged" and self.identify(s["problem"]) == identity), None)
        if session is None:
            session = {"id": uuid4().hex, "problem": self.enrich(known[0]["problem"]), "status": "logged"}
            self.data["sessions"].append(session)
        session.update(summary, started_at=summary["first_submission_at"], ended_at=summary["solved_at"])
        recorded = [f"{summary['failed_attempts']} wrong submission(s) before AC"]
        recorded += self._apply_report(session, seconds, felt)
        return f"Logged {session_label(session)}: {', '.join(recorded)}. --smart will learn from it."

    def mashup_attempts(self):
        """Identities submitted to during a mashup participation. An attached mashup may be present
        in user.status before its duration and standings are synced, so this doesn't wait for
        them. Upsolves carry a practice author (see gitgud_mashup.apply_history) and don't count."""
        return {self.identify(s["problem"]) for s in self.submissions.values()
                if "mashupId" in s and solo(s)
                and s["author"].get("participantType") in ("VIRTUAL", "CONTESTANT", "OUT_OF_COMPETITION")}

    def attempted_in_contest(self, identity):
        """Whether the user submitted to this problem during a live or virtual contest."""
        if identity in self.mashup_attempts():  # don't turn that attempt into a separate logged session
            return True
        return any(self.identify(s["problem"]) == identity
                   for group in self.contest_groups().values() for s in group)

    def _apply_report(self, session, seconds, felt):
        """Store a working time and/or feeling on `session`; returns what was recorded, as text."""
        recorded = []
        if seconds is not None:
            session["spent_seconds"] = seconds
            recorded.append(f"{duration_label(seconds)} of work")
        if felt is not None:
            session["felt"] = felt
            recorded.append(f"felt {felt}")
        return recorded

    def record_report(self, seconds=None, felt=None):
        """Store the user's own report on their last finished (solved or given-up) problem:
        working time and/or how it felt. Returns a message for the user.

        The tool can't tell thinking from sleeping, so for "how hard was this for me" the user's
        report beats any timer. The time may not exceed how long the problem was open (then
        nothing is recorded); reporting again overwrites.
        """
        session = self.last_closed(("solved", "given_up"))
        if session is None:
            return "No solved or given-up problem to report on yet."
        label = session_label(session)
        if seconds is not None and seconds > session["elapsed_seconds"]:
            return (f"Not recorded: {duration_label(seconds)} is longer than the "
                    f"{duration_label(session['elapsed_seconds'])} that {label} was open.")
        recorded = self._apply_report(session, seconds, felt)
        return f"Recorded {' and '.join(recorded)} on {label}."

    def practice_sessions(self):
        """A public AC can be logged before the private contest is attached. Preserve the entry on
        disk, but once the mashup participation is known, its attempt is the evidence: a public
        solve of the same problem, even the upsolve of a letter left unsolved, adds no success."""
        sessions = self.data["sessions"]
        if not any(s["status"] == "logged" for s in sessions):
            return sessions
        attempted = self.mashup_attempts()
        return [s for s in sessions if s["status"] != "logged" or self.identify(s["problem"]) not in attempted]

    def stats_document(self, window_days=0, show_details=False, terminal=False, assistance=None):
        """`gitgud stats` as a gitgud_render document. Ratings only with show_details (no spoilers).
        `assistance` (gitgud_hints.assistance_stats) adds how many solves were independent, assisted
        or of unknown assistance; it never changes --smart."""
        sessions = self.practice_sessions()
        if window_days:
            sessions = [s for s in sessions if s.get("ended_at", self.now) >= self.now - window_days * DAY]
        scope = f"last {window_days} days" if window_days else "all time"
        doc = [title(f"Training stats ({scope})")]
        if not sessions:
            return doc + [para("No tracked sessions yet; request a problem to start one.")]
        counts = Counter(s["status"] for s in sessions)
        completed = [s for s in sessions if s["status"] == "solved"]
        times = [s["elapsed_seconds"] for s in completed]
        reported = [s["spent_seconds"] for s in completed if "spent_seconds" in s]
        finished = counts["solved"] + counts["given_up"]  # a skip is not a give-up, so it isn't in the rate
        facts = [("Sessions", f"{len(sessions)} (" + ", ".join(f"{counts[status]} {STATUS_LABELS[status]}" for status in
                                                             ("solved", "given_up", "replaced", "active")) + ")")]
        if counts["logged"]:
            facts.append(("Logged solves", [f"{counts['logged']} from outside gitgud (", Span("gitgud log", "code"),
                                            "), not in the rate or times"]))
        if counts["already_solved"]:
            facts.append(("Not timed", f"{counts['already_solved']} already solved or undated"))
        if finished:
            facts.append(("Completion rate", f"{100 * counts['solved'] / finished:.0f}% of solved and given-up sessions"))
        felt = Counter(s["felt"] for s in completed if "felt" in s)
        if felt:
            facts.append(("Felt", " · ".join(f"{feeling} {felt[feeling]}" for feeling in FEELINGS)
                          + f" ({sum(felt.values())} of {plural_solves(len(completed))} reported)"))
        if assistance and assistance["tracking_since"] is not None and assistance["total_solved"]:
            parts = [f"{assistance['independent']} confirmed independent",
                     f"{assistance['no_recorded_assistance']} no recorded assistance",
                     f"{assistance['assisted']} assisted",
                     f"{assistance['unknown']} unknown"]
            facts.append(("Assistance", " · ".join(parts) + f" (tracked since {date_label(assistance['tracking_since'])})"))
        doc.append(fields(facts))
        rows = [[label, *(duration_label(f(values)) for f in (statistics.median, statistics.mean, min)), solves]
                for label, values, solves in (("You reported", reported, f"{len(reported)} of {len(times)}"),
                                              ("Time open", times, str(len(times)))) if values]
        if rows:
            doc.append(table([("Time to AC", "<"), ("Median", ">"), ("Average", ">"), ("Fastest", ">"),
                              ("Solves", ">")], rows))
        doc.append(para(["Time open runs from the suggestion to the first AC, including breaks; report the time "
                         "you actually worked with ", Span("gitgud done TIME", "code"), "."],
                        style="dim" if terminal else None))

        recent = []
        for s in sorted(sessions, key=lambda s: s["started_at"], reverse=True)[:RECENT_SESSIONS]:
            p = s["problem"]
            elapsed = self.now - s["started_at"] if s["status"] == "active" else s.get("elapsed_seconds")
            picked = ", ".join((["your choice"] if s.get("chosen") else [])
                               + ([f"profile {s['profile']}"] if s.get("profile") else []))
            recent.append([f"{p['contestId']}{p['index']}",
                           Span(STATUS_LABELS[s["status"]], STATUS_STYLES.get(s["status"])),
                           duration_label(elapsed) if elapsed is not None else "not timed",
                           duration_label(s["spent_seconds"]) if "spent_seconds" in s else "—",
                           str(s.get("attempts", 0)), s.get("felt", "—"),
                           *([str(p.get("rating", "unknown"))] if show_details else []), picked])
        columns = [("Problem", "<"), ("Status", "<"), ("Open", ">"), ("Reported", ">"),
                   ("Subs" if terminal else "Submissions", ">"), ("Felt", "<"),
                   *([("Rating", ">")] if show_details else []), ("Picked", "<")]
        return doc + [heading("Recent sessions"), table(columns, recent)]

    def contest_groups(self, unofficial=False):
        """Solo submissions made during a live or virtual participation, grouped by
        (contestId, participation start, participantType). `unofficial`: also live rounds entered out of
        competition, which contest reports show but --smart doesn't learn from."""
        modes = ("CONTESTANT", "VIRTUAL", "MASHUP") + (("OUT_OF_COMPETITION",) if unofficial else ())
        groups = defaultdict(list)
        for s in self.submissions.values():
            if not solo(s):
                continue
            p, author = s["problem"], s["author"]
            contest_id = s.get("mashupId", p["contestId"])
            contest = self.contests.get(contest_id, {})
            mode = author.get("participantType")
            if "mashupId" in s:
                # Keep these attempts in --smart, but out of the public VC rating model.
                mode = "MASHUP" if mode in ("VIRTUAL", "CONTESTANT", "OUT_OF_COMPETITION") else None
            if mode not in modes or not contest.get("durationSeconds"):
                continue
            if mode in ("VIRTUAL", "MASHUP"):
                start = author.get("startTimeSeconds")
                if start is None and isinstance(s.get("relativeTimeSeconds"), int):
                    start = s["creationTimeSeconds"] - s["relativeTimeSeconds"]
            else:
                start = contest.get("startTimeSeconds")
            if not isinstance(start, int):
                continue
            if 0 <= s["creationTimeSeconds"] - start < contest["durationSeconds"]:
                groups[(contest_id, start, mode)].append(s)
        return groups

    def topic_profile(self, min_rating, max_rating, window_days=180):
        """Per tag: how much worse attempts with this tag went than other attempts of similar
        rating. Evidence: finished gitgud sessions, `gitgud log` solves, contest/virtual attempts that weren't
        already gitgud sessions, within [min_rating, max_rating] and the window, recency-weighted.
        Returns {tag: {evidence, weight, residual, priority}}; priority > NEUTRAL_PRIORITY = weak.
        """
        observations = []
        session_intervals = []
        for session in self.practice_sessions():
            if session["status"] not in ("solved", "given_up", "replaced", "logged"):
                continue
            if session["status"] == "replaced" and not session.get("failed_attempts"):
                continue
            p = self.enrich(session["problem"])
            ended = session["ended_at"]
            solved = session["status"] in ("solved", "logged")
            slow = slowness(session["spent_seconds"]) if solved and "spent_seconds" in session else None
            felt = FELT_LOSS[session["felt"]] if solved and session.get("felt") in FELT_LOSS else None
            weight = REPLACED_SESSION_WEIGHT if session["status"] == "replaced" else 1.0
            observations.append((p, ended, solved, session.get("failed_attempts", 0), slow, felt, weight))
            session_intervals.append((self.identify(p), session["started_at"], ended))
        for (contest_id, start, _mode), submissions in self.contest_groups().items():
            end = start + self.contests[contest_id]["durationSeconds"]
            if end > self.now:
                continue
            by_problem = defaultdict(list)
            for s in submissions:
                by_problem[self.identify(s["problem"])].append(s)
            for identity, attempts in by_problem.items():
                if any(identity == i and a <= start <= b for i, a, b in session_intervals):
                    continue
                summary = attempt_summary(attempts)
                if summary["pending"]:
                    continue
                observations.append((self.enrich(attempts[0]["problem"]), end, summary["solved_at"] is not None,
                                     summary["failed_attempts"], None, None, 1.0))
        kept = []
        for p, timestamp, solved, failed, slow, felt, weight in observations:
            if not isinstance(p.get("rating"), int) or not min_rating <= p["rating"] <= max_rating:
                continue
            age = max(0, self.now - timestamp)
            if window_days and age > window_days * DAY:
                continue
            kept.append((p, solved, failed, [slow, felt], weight * 2 ** (-age / (RECENCY_HALF_LIFE_DAYS * DAY))))
        # Unreported slowness / feeling = the average of reports at similar ratings.
        reported = [RatingAverage((p["rating"], reports[i], weight) for p, _, _, reports, weight in kept
                                  if reports[i] is not None) for i in range(2)]
        filtered = []
        for p, solved, failed, reports, weight in kept:
            slow, felt = (average.at(p["rating"], 0.0) if value is None else value
                          for value, average in zip(reports, reported))
            filtered.append((p, attempt_loss(solved, failed, slow, felt), weight))
        losses = RatingAverage((p["rating"], loss, weight) for p, loss, weight in filtered)
        topics = defaultdict(lambda: {"evidence": 0, "weight": 0.0, "residual": 0.0})
        for p, loss, weight in filtered:
            tags = [tag for tag in p.get("tags", []) if not tag.startswith("*")]
            expected = losses.at(p["rating"], loss, leave_out=(loss, weight))
            for tag in tags:
                topic = topics[tag]
                w = weight / len(tags)
                topic["evidence"] += 1
                topic["weight"] += w
                topic["residual"] += w * (loss - expected)
        for topic in topics.values():
            topic["priority"] = NEUTRAL_PRIORITY + topic["residual"] / (topic["weight"] + PRIORITY_PRIOR_WEIGHT)
        return dict(topics)

    def choose(self, candidates, count, profile, suggestions):
        """Weighted random pick of `count` distinct candidates (--smart): weak topics are
        favored, recently suggested problems are damped, nothing has zero chance."""
        recent = {}
        for p in suggestions:
            if "contestId" in p and "index" in p:
                identity = self.identify(self.enrich(p))
                recent[identity] = max(recent.get(identity, 0), p.get("picked_at", 0))
        remaining = list(candidates)
        selected = []
        for _ in range(min(count, len(remaining))):
            weights = []
            for p in remaining:
                priorities = [profile[t]["priority"] for t in p.get("tags", []) if t in profile]
                priority = statistics.mean(priorities) if priorities else NEUTRAL_PRIORITY
                weight = 1 + SMART_MAX_BOOST * max(0, priority - NEUTRAL_PRIORITY)
                picked = recent.get(self.identify(p))
                if picked is not None and self.now - picked < RESUGGEST_COOLDOWN_DAYS * DAY:
                    weight *= RESUGGEST_WEIGHT
                weights.append(weight)
            chosen = random.choices(range(len(remaining)), weights=weights, k=1)[0]
            selected.append(remaining.pop(chosen))
        return selected


def plural_solves(count):
    return f"{count} solve" + ("" if count == 1 else "s")


def topics_document(profile, terminal=False):
    """What --smart has learned (`gitgud topics`), weakest topics first."""
    doc = [title("Topic practice priorities")]
    if not profile:
        return doc + [para("Not enough tagged attempts in this rating range and window; sampling stays random.")]
    ranked = sorted(profile.items(), key=lambda item: (-item[1]["priority"], item[0]))[:TOPICS_SHOWN]
    return doc + [
        para(f"Attempted problems only, compared with attempts of similar rating. Above {NEUTRAL_PRIORITY:.2f}, "
             "a topic went worse than usual and --smart picks it more often.", style="dim" if terminal else None),
        table([("Topic", "<"), ("Priority", ">"), ("Observations", ">")],
              [[tag, Span(f"{info['priority']:.2f}", "warn" if info["priority"] > NEUTRAL_PRIORITY else None),
                str(info["evidence"])] for tag, info in ranked])]


def session_label(session):
    """e.g. "1234C (Some Title, solved)"."""
    p = session["problem"]
    return f"{p['contestId']}{p['index']} ({p.get('name', '')}, {session['status'].replace('_', ' ')})"


def closing_message(session):
    """What to tell the user when a run closes their active problem."""
    p = session["problem"]
    name = f"{p['contestId']}{p['index']}"
    open_for = duration_label(session.get("elapsed_seconds", 0))
    if session["status"] == "solved":
        return (f"Solved {name} after {open_for} open (including breaks). Nice!\n"
                "Tell gitgud how it went, e.g. `gitgud done 40m hard` (time worked; easy / ok / hard).")
    if session["status"] == "given_up":
        return f"Gave up on {name} after {open_for} open."
    if session["status"] == "replaced":
        return f"Skipped {name}; it doesn't count as a give-up."
    return f"{name} was already solved before gitgud suggested it; closed without a time."
