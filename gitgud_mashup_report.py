"""Reports from native Codeforces mashup standings and submissions.

Keep the contest clock, score and submission timeline independent of the practice cache.
Only an explicit benchmark reads original-round standings and prior ratings.
"""

import itertools
import statistics
from collections import Counter, defaultdict

import requests

import gitgud_notes as notes
import gitgud_training as training
from gitgud_mashup import source_problems

MODES = ("CONTESTANT", "VIRTUAL", "OUT_OF_COMPETITION")


def discover(manifest, api):
    """A signed Gym list includes visible private mashups. Never guess from recency."""
    matches = [c["id"] for c in api("contest.list", {"gym": "true"}) if c["name"] == manifest["name"]]
    if len(matches) != 1:
        raise RuntimeError("no unique matching mashup in your Gym list. Run `gitgud mashup attach CONTEST_ID`.")
    return matches[0]


def participant(party):
    members = party.get("members", [])
    if (party.get("participantType") in MODES and not party.get("teamId") and not party.get("ghost")
            and len(members) == 1):
        return members[0].get("handle", "").lower()
    return None


def check_contest(record, standings):
    """Refuse a wrong attachment, a reordered manual import or a partial problem list."""
    contest = standings["contest"]
    manifest = record["manifest"]
    if contest["id"] != record["contest_id"] or contest.get("durationSeconds", 0) <= 0:
        raise RuntimeError("invalid native contest ID or duration")
    expected = [p["letter"] for p in manifest["problems"]]
    if [p["index"] for p in standings["problems"]] != expected:
        raise RuntimeError("the native problem letters don't match this mashup. Check the contest ID and order.")
    originals = record.get("originals", {})
    verified = 0
    for p in standings["problems"]:
        name = originals.get(p["index"], {}).get("name")
        if name and p.get("name"):
            if notes.clean(name) != notes.clean(p["name"]):
                raise RuntimeError(f"native problem {p['index']} doesn't match. Check the contest ID and order.")
            verified += 1
    if contest.get("name") != manifest["name"] and verified != len(expected):
        raise RuntimeError("can't verify this contest. Check the attached ID and generated name.")


def participation(standings, submissions, handle):
    """Resolve the latest solo start. A virtual party may start long after the Gym itself."""
    starts = set()
    for s in submissions:
        party = s["author"]
        if party["participantType"] == "VIRTUAL":
            start = party.get("startTimeSeconds")
            if start is None and isinstance(s.get("relativeTimeSeconds"), int):
                start = s["creationTimeSeconds"] - s["relativeTimeSeconds"]
            if start is not None:
                starts.add(start)

    matches = []
    for row in standings["rows"]:
        party = row["party"]
        if participant(party) != handle:
            continue
        start = party.get("startTimeSeconds")
        if start is None:
            if party["participantType"] != "VIRTUAL":
                start = standings["contest"].get("startTimeSeconds")
            elif len(starts) == 1:
                start = next(iter(starts))
        if isinstance(start, int):
            matches.append((start, row))
    if not matches:
        raise RuntimeError("no timed solo participation found for this handle. Start a Codeforces virtual "
                           "or live participation and retry when the standings are available.")
    return max(matches, key=lambda pair: pair[0])


def timeline(record, submissions, start, duration, mode):
    """Exclude practice, other participations and the exclusive end, even for an accepted upsolve."""
    cid = record["contest_id"]
    mapping = {training.key(p): p["letter"] for p in record["manifest"]["problems"]}
    letters = set(mapping.values())
    events = {}
    for s in submissions:
        party = s["author"]
        at = s["creationTimeSeconds"]
        if (s.get("contestId", cid) != cid or party["participantType"] != mode
                or not start <= at < start + duration or party.get("startTimeSeconds", start) != start):
            continue
        if (mode == "VIRTUAL" and "startTimeSeconds" not in party and "relativeTimeSeconds" in s
                and at - s["relativeTimeSeconds"] != start):
            continue
        p = s["problem"]
        letter = p["index"] if p.get("contestId", cid) == cid else mapping.get(training.key(p))
        if letter not in letters:
            raise RuntimeError("unrecognized native problem. Check the attached mashup.")
        events[s["id"]] = {"at": at, "letter": letter, "id": s["id"], "verdict": s.get("verdict")}
    return sorted(events.values(), key=lambda s: (s["at"], s["id"]))


def analyze(record, standings, submissions, handle, now):
    contest = standings["contest"]
    duration = contest["durationSeconds"]
    personal = [s for s in submissions if participant(s.get("author", {})) == handle]
    start, row = participation(standings, personal, handle)
    if start > now:
        raise RuntimeError("this participation hasn't started yet")
    mode = row["party"]["participantType"]
    events = timeline(record, personal, start, duration, mode)
    by_letter = defaultdict(list)
    for s in events:
        by_letter[s["letter"]].append({**s, "creationTimeSeconds": s["at"]})
    results = row.get("problemResults", [])
    if len(results) != len(standings["problems"]):
        raise RuntimeError("incomplete native standings. Retry when results are available.")
    pending = bool(contest.get("frozen")) or contest.get("phase") in ("PENDING_SYSTEM_TEST", "SYSTEM_TEST")
    problems = {}
    for p, result in zip(standings["problems"], results):
        letter = p["index"]
        attempts = by_letter[letter]
        summary = training.attempt_summary(attempts)
        has_ac = summary["solved_at"] is not None
        solved = has_ac
        # These endpoints can briefly disagree. Use the native result for the total, but
        # never infer a first AC timestamp or a submission ID from best-score time.
        if contest.get("type") in ("ICPC", "CF") and "points" in result:
            solved = result["points"] > 0
        unsuccessful = sum(s["verdict"] not in training.PENDING | {"OK"} for s in attempts)
        rejected = result.get("rejectedAttemptCount", summary["failed_attempts"])
        incomplete = has_ac != solved or rejected > unsuccessful
        pending |= summary["pending"] or result.get("type") == "PRELIMINARY" or incomplete
        problems[letter] = {**summary, "solved": solved, "incomplete": incomplete, "rejected": rejected,
                            "unsuccessful": unsuccessful, "points": result.get("points")}
    participants = []
    for other in standings["rows"]:
        other_handle = participant(other["party"])
        if not other_handle or (other_handle == handle and other is not row):
            continue
        participants.append({"handle": other_handle, "mode": other["party"]["participantType"],
                             "score": other["points"], "rank": other.get("rank"), "penalty": other.get("penalty")})
    return {"started_at": start, "duration_seconds": duration, "finished": now >= start + duration,
            "synced_at": now, "mode": mode, "handle": handle, "score": row["points"],
            "penalty": row.get("penalty"), "problems": problems, "pending": pending,
            "submissions": events, "participants": participants}


def fetch(record, handle, api, now, page_size):
    """Use the signed API only here and in discover(). Never request source code."""
    cid = record["contest_id"]
    standings = api("contest.standings", {"contestId": cid, "showUnofficial": "true"})
    check_contest(record, standings)
    submissions = []
    while True:
        page = api("contest.status", {"contestId": cid, "handle": handle, "from": len(submissions) + 1,
                                      "count": page_size})
        submissions.extend(page)
        if len(page) < page_size:
            break
    return analyze(record, standings, submissions, handle, now())


def resubmission_links(record, report, tracker):
    """Compare with public ACs only. The normal solved view intentionally includes the mashup."""
    public = set()
    for s in tracker.submissions.values():
        if "mashupId" in s or s.get("verdict") != "OK" or not training.solo(s):
            continue
        p = s["problem"]
        public.add(tracker.identify(p))
        public.add(("key", training.key(p)))
    sources = source_problems(record, tracker.by_code)
    first = {}
    for s in report["submissions"]:
        if s["verdict"] == "OK":
            first.setdefault(s["letter"], s["id"])
    links = []
    for letter, submission_id in sorted(first.items()):
        p = sources[letter]
        if tracker.identify(p) in public or ("key", training.key(p)) in public:
            continue
        links.append((letter, f"https://codeforces.com/gym/{record['contest_id']}/submission/{submission_id}",
                      f"https://codeforces.com/problemset/submit/{p['contestId']}/{p['index']}"))
    return links


def elapsed(seconds):
    """Second resolution matters for the submission timeline and gaps between ACs."""
    if seconds is None:
        return "—"
    seconds = round(seconds)
    return f"{seconds // 3600}:{seconds // 60 % 60:02}:{seconds % 60:02}"


def markdown(record, report, entries, show_details=False, show_topics=False):
    start = report["started_at"]
    problems = report["problems"]
    count = sum(p["solved"] for p in problems.values())
    solves = sorted((p["solved_at"], letter) for letter, p in problems.items()
                    if p["solved"] and p["solved_at"] is not None)
    state = "finished" if report["finished"] else "in progress"
    if report["pending"]:
        state += ", provisional (judging or standings pending, run the report again)"
    lines = [f"# {record['manifest']['name']} · {report['handle']}", "",
             (f"[Codeforces Gym {record['contest_id']}](https://codeforces.com/gym/{record['contest_id']}) "
             f"· {report['mode'].lower()} · {state}"), "",
             (f"Started {training.date_label(start)} · duration {elapsed(report['duration_seconds'])} "
             f"· synced {training.date_label(report['synced_at'])}"), "",
             f"**Solved {count}/{len(problems)}** · Codeforces score **{report['score']:g}**", "",
             "Times are h:mm:ss from the native start. Gaps between submissions include time on other problems.",
             "", "| Problem | Result | First submission | First AC | Unsuccessful |",
             "|---|---|---|---|---|"]
    for letter, p in problems.items():
        first, ac = p["first_submission_at"], p["solved_at"]
        status = "solved" if ac is not None else ("attempted, unsolved" if first is not None else "no submissions")
        if p["incomplete"]:
            status = "solved, incomplete timeline" if p["solved"] else "results pending"
        elif p["pending"]:
            status = "judging" if ac is None else "solved, judging"
        unsuccessful = "—" if p["incomplete"] else p["unsuccessful"]
        lines.append(f"| {letter} | {status} | {elapsed(first - start if first is not None else None)} "
                     f"| {elapsed(ac - start if ac is not None else None)} | {unsuccessful} |")
    if count == len(solves) and count >= 2:
        lines += ["", "Time between first ACs", ""]
        for (t1, a), (t2, b) in itertools.pairwise(solves):
            lines.append(f"- {a} → {b} in {elapsed(t2 - t1)}")
    lines += ["", "## Timeline", "", "| Elapsed | Problem | Event |", "|---|---|---|"]
    events = [(s["at"], s["letter"], notes.verdict_label(s["verdict"])) for s in report["submissions"]]
    for note in entries:
        events.append((note["at"], note["letter"], "Note — " + notes.cell(note["text"])))
    for at, letter, event in sorted(events, key=lambda item: item[0]):
        when = elapsed(at - start) if start <= at < start + report["duration_seconds"] else training.date_label(at)
        lines.append(f"| {when} | {letter} | {event} |")
    if not events:
        lines.append("| — | — | No submissions or notes |")
    if len(report["participants"]) > 1:
        lines += ["", "## Native standings", "", "| Handle | Participation | Rank | Score | Penalty |",
                  "|---|---|---|---|---|"]
        for other in report["participants"]:
            penalty = other["penalty"] if other["penalty"] is not None else "—"
            lines.append(f"| {notes.cell(other['handle'])} | {other['mode'].lower()} | {other['rank'] or '—'} "
                         f"| {other['score']:g} | {penalty} |")
    if report["finished"] and (show_details or show_topics):
        lines += ["", "## Original problems", ""]
        for letter, p in source_problems(record, {}).items():
            details = [letter]
            if show_details:
                details += [f"[{notes.problem_name(p)}]({training.problem_url(p)})",
                            f"rating {p.get('rating', 'unknown')}", f"solvers {p.get('solvedCount', 'unknown')}"]
            if show_topics:
                details.append(", ".join(p.get("tags", [])) or "topics unknown")
            lines.append("- " + " · ".join(details))
    return "\n".join(lines)


def historical_result(standings, changes, index, handle, interval):
    """Use oldRating at that round and official solo rows only. Neither current ratings
    nor virtual scores are comparable substitutes. Missing AC times stay unknown."""
    contest = standings["contest"]
    if (contest.get("phase") != "FINISHED" or contest.get("frozen")
            or contest.get("type") not in ("CF", "ICPC")):
        return None
    column = next((i for i, p in enumerate(standings["problems"]) if p["index"] == index), None)
    if column is None:
        return None
    low, high = interval
    rated = {c["handle"].lower() for c in changes if c.get("oldRating", 0) > 0
             and low <= c["oldRating"] <= high}
    rated.discard(handle.lower())
    group = {}
    for row in standings["rows"]:
        party = row["party"]
        name = participant(party)
        if party["participantType"] != "CONTESTANT" or name not in rated or column >= len(row["problemResults"]):
            continue
        result = row["problemResults"][column]
        if result.get("type") != "PRELIMINARY" and "points" in result:
            group[name] = result
    if not group:
        return None
    successes = [r for r in group.values() if r["points"] > 0]
    times = [r["bestSubmissionTimeSeconds"] for r in successes if r.get("bestSubmissionTimeSeconds") is not None]
    rejected = Counter(r["rejectedAttemptCount"] for r in group.values() if "rejectedAttemptCount" in r)
    return {"n": len(group), "solved": len(successes), "timed": len(times),
            "median": statistics.median(times) if times else None, "rejected": rejected}


def benchmark(manifest, report, handle, interval, data):
    """The only mashup code path reading historical data. Reuse the public VC disk cache."""
    lines = ["", f"## Original rounds · pre-contest rating {interval[0]}–{interval[1]}", "",
             ("Official solo entrants with a published prior rating, excluding you. Rejections are shown "
             "as attempts × people across the whole group. Your count uses the native attempt summary."),
             "", ("AC times use contest clocks. The historical proxy is time to best score. Round length, "
             "problem order and other tasks vary, so these times cannot measure isolated work or a performance rating."),
             "", "| Problem | Solved / group | Median AC (timed) | Rejections | You |",
             "|---|---|---|---|---|"]
    for p in manifest["problems"]:
        letter, cid = p["letter"], p["contestId"]
        try:
            standings = data.load(cid, "standings")
            changes = data.load(cid, "ratingChanges")
            reference = historical_result(standings, changes, p["index"], handle, interval)
        except (requests.RequestException, RuntimeError, OSError, ValueError, KeyError, TypeError):
            reference = None
        mine = report["problems"][letter]
        at = mine["solved_at"]
        own = "unsolved" if mine["attempts"] else "no submissions"
        if at is not None:
            own = elapsed(at - report["started_at"])
        if reference:
            median = reference["median"]
            if at is not None and median is not None:
                delta = at - report["started_at"] - median
                own += f" ({delta:+g}s vs median)"
            n, solved = reference["n"], reference["solved"]
            rate = f"{solved}/{n} ({solved / n:.1%})"
            time = f"{elapsed(median)} ({reference['timed']})"
            counts = ", ".join(f"{k} × {v}" for k, v in sorted(reference["rejected"].items())) or "—"
        else:
            rate, time, counts = "unavailable", "—", "—"
        lines.append(f"| {letter} | {rate} | {time} | {counts} | {own}, {mine['rejected']} rejected |")
    return "\n".join(lines)
