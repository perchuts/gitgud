"""Practice tracking: the submission log, gitgud sessions, and --smart topic weighting."""

import json
import os
import random
import statistics
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


DAY = 86400
PENDING = {None, "TESTING", "SUBMITTED"}
NON_PENALIZED = PENDING | {"COMPILATION_ERROR", "REJECTED", "FAILED"}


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


def key(problem):
    return f"{problem['contestId']}:{problem['index']}"


def solo(submission):
    author = submission.get("author", {})
    return not author.get("teamId") and len(author.get("members", [])) <= 1


def attempt_summary(submissions):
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


class Tracker:
    def __init__(self, data, problems, contests, identify, now):
        self.data = data
        self.contests = contests
        self.identify = identify
        self.now = now
        self.catalog = {identify(p): p for p in problems if "contestId" in p and "index" in p}
        for field, default in (("submissions", {}), ("sessions", []), ("virtual_reports", {})):
            data.setdefault(field, default)

    def enrich(self, problem):
        catalog = self.catalog.get(self.identify(problem), {})
        result = {**catalog, **problem}
        for field in ("rating", "tags", "points"):
            if result.get(field) is None and field in catalog:
                result[field] = catalog[field]
        return result

    def observe(self, submissions):
        for submission in submissions:
            p = submission.get("problem", {})
            ts = submission.get("creationTimeSeconds")
            if "contestId" not in p or "index" not in p or not isinstance(ts, int):
                continue
            author = submission.get("author", {})
            identifier = str(submission.get("id", f"{key(p)}:{ts}:{author.get('participantType')}"))
            self.data["submissions"][identifier] = {
                field: submission[field]
                for field in ("id", "creationTimeSeconds", "relativeTimeSeconds", "verdict", "points")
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
        for s in self.data["submissions"].values():
            if s.get("verdict") != "OK":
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
        session = {
            "id": session_id,
            "problem": self.enrich(active),
            "started_at": active["picked_at"],
            "status": "active",
        }
        self.data["sessions"].append(session)
        return session

    def update_active(self, active, already_solved=False, close_as=None):
        session = self.ensure_session(active)
        if session is None or session["status"] != "active":
            return
        identity = self.identify(session["problem"])
        matching = [
            s for s in self.data["submissions"].values()
            if self.identify(s["problem"]) == identity and solo(s)
            and session["started_at"] <= s["creationTimeSeconds"] <= self.now
        ]
        summary = attempt_summary(matching)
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

    def print_stats(self, window_days=0, show_details=False):
        sessions = self.data["sessions"]
        if window_days:
            sessions = [s for s in sessions if s.get("ended_at", self.now) >= self.now - window_days * DAY]
        counts = Counter(s["status"] for s in sessions)
        completed = [s for s in sessions if s["status"] == "solved"]
        times = [s["elapsed_seconds"] for s in completed]
        closed = sum(counts[s] for s in ("solved", "given_up", "replaced"))
        print("Training stats:")
        print(f"  sessions: {len(sessions)}; solved: {counts['solved']}; given up: {counts['given_up']}; "
              f"replaced: {counts['replaced']}; active: {counts['active']}")
        if counts["already_solved"]:
            print(f"  excluded from timing: {counts['already_solved']} already-solved/undated completions")
        if closed:
            print(f"  completion rate: {100 * counts['solved'] / closed:.0f}% of closed sessions")
        if times:
            print(f"  time to AC: median {duration_label(statistics.median(times))}; "
                  f"average {duration_label(statistics.mean(times))}; fastest {duration_label(min(times))}")
        print("  Times measure elapsed time from suggestion to first AC, including breaks.")
        print("  Recent sessions:")
        for s in sorted(sessions, key=lambda s: s["started_at"], reverse=True)[:10]:
            p = s["problem"]
            details = f" | rating {p.get('rating', 'unknown')}" if show_details else ""
            elapsed = s.get("elapsed_seconds")
            if s["status"] == "active":
                elapsed = self.now - s["started_at"]
            print(f"    {p['contestId']}{p['index']}: {s['status']} | {duration_label(elapsed)}"
                  f" | submissions={s.get('attempts', 0)}{details}")
        if not sessions:
            print("    no tracked sessions yet; request a problem to start one")

    def contest_groups(self):
        groups = defaultdict(list)
        for s in self.data["submissions"].values():
            if not solo(s):
                continue
            p, author = s["problem"], s["author"]
            contest = self.contests.get(p["contestId"], {})
            mode = author.get("participantType")
            if mode not in ("CONTESTANT", "VIRTUAL") or not contest.get("durationSeconds"):
                continue
            if mode == "VIRTUAL":
                start = author.get("startTimeSeconds")
                if start is None and isinstance(s.get("relativeTimeSeconds"), int):
                    start = s["creationTimeSeconds"] - s["relativeTimeSeconds"]
            else:
                start = contest.get("startTimeSeconds")
            if not isinstance(start, int):
                continue
            if 0 <= s["creationTimeSeconds"] - start < contest["durationSeconds"]:
                groups[(p["contestId"], start, mode)].append(s)
        return groups

    def topic_profile(self, min_rating, max_rating, window_days=180):
        observations = []
        session_intervals = []
        for session in self.data["sessions"]:
            if session["status"] not in ("solved", "given_up", "replaced"):
                continue
            p = self.enrich(session["problem"])
            ended = session["ended_at"]
            loss = 1.0 if session["status"] != "solved" else min(.4, .1 * session.get("failed_attempts", 0))
            weight = .25 if session["status"] == "replaced" else 1.0
            observations.append((p, ended, loss, weight))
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
                loss = 1.0 if summary["solved_at"] is None else min(.4, .1 * summary["failed_attempts"])
                observations.append((self.enrich(attempts[0]["problem"]), end, loss, 1.0))
        filtered = []
        for p, timestamp, loss, weight in observations:
            if not isinstance(p.get("rating"), int) or not min_rating <= p["rating"] <= max_rating:
                continue
            age = max(0, self.now - timestamp)
            if window_days and age > window_days * DAY:
                continue
            filtered.append((p, loss, weight * 2 ** (-age / (90 * DAY))))
        bands = defaultdict(lambda: [0.0, 0.0])
        for p, loss, weight in filtered:
            band = bands[p["rating"] // 200]
            band[0] += weight * loss
            band[1] += weight
        topics = defaultdict(lambda: {"evidence": 0, "weight": 0.0, "residual": 0.0})
        for p, loss, weight in filtered:
            tags = [tag for tag in p.get("tags", []) if not tag.startswith("*")]
            band = bands[p["rating"] // 200]
            expected = band[0] / band[1]
            for tag in tags:
                topic = topics[tag]
                w = weight / len(tags)
                topic["evidence"] += 1
                topic["weight"] += w
                topic["residual"] += w * (loss - expected)
        for topic in topics.values():
            topic["priority"] = .5 + topic["residual"] / (topic["weight"] + 2)
        return dict(topics)

    def choose(self, candidates, count, profile, suggestions):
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
                priority = statistics.mean(priorities) if priorities else .5
                weight = 1 + 4 * max(0, priority - .5)
                picked = recent.get(self.identify(p))
                if picked is not None and self.now - picked < 14 * DAY:
                    weight *= .2
                weights.append(weight)
            chosen = random.choices(range(len(remaining)), weights=weights, k=1)[0]
            selected.append(remaining.pop(chosen))
        return selected


def print_topics(profile):
    print("Topic practice priorities (attempted problems only; relative to similar-rated attempts):")
    for tag, info in sorted(profile.items(), key=lambda item: (-item[1]["priority"], item[0]))[:10]:
        print(f"  {tag}: priority {info['priority']:.2f}; {info['evidence']} observations")
    if not profile:
        print("  Not enough tagged attempts in this rating range/window; sampling stays random.")
