"""Reports from native Codeforces mashup standings and submissions.

Keep the contest clock, score and submission timeline independent of the practice cache.
Submissions after the participation ends are kept apart as upsolves: they never change the
saved result. Reports are built once as gitgud_render documents (terminal or Markdown).
Only an explicit benchmark reads original-round standings and prior ratings.
"""

import math
import statistics
from collections import defaultdict
from datetime import datetime

import requests

import gitgud_notes as notes
import gitgud_training as training
from gitgud_hints import hint_label
from gitgud_mashup import source_problems, task_label
from gitgud_render import Span, heading, items, para, table, title

MODES = ("CONTESTANT", "VIRTUAL", "OUT_OF_COMPETITION")
MIN_SAMPLE = 4  # fewer people than this say nothing about quartiles or a whole rating range
BAR_WIDTH = 24  # benchmark bars: the widest that keeps the table within 80 columns
UNAVAILABLE = "unavailable"  # a round without usable data, or that couldn't be loaded
HIDDEN = "hidden"  # a problem still to be solved: how many people solved it is a spoiler
RATINGS_SETTLED = 30 * training.DAY  # rating changes still missing this long after a round never come
BANDS = (-2, -1, 0, 1)  # rating ranges --benchmark also shows, in steps of the target range's size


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


def native_letter(record, p):
    """The mashup letter of a native problem (or of its original code in a Gym copy), else None."""
    cid = record["contest_id"]
    letters = {training.key(q): q["letter"] for q in record["manifest"]["problems"]}
    letter = p["index"] if p.get("contestId", cid) == cid else letters.get(training.key(p))
    return letter if letter in letters.values() else None


def event(s, letter):
    return {"at": s["creationTimeSeconds"], "letter": letter, "id": s["id"], "verdict": s.get("verdict")}


def timeline(record, submissions, start, duration, mode):
    """Exclude practice, other participations and the exclusive end, even for an accepted upsolve."""
    cid = record["contest_id"]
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
        letter = native_letter(record, s["problem"])
        if letter is None:
            raise RuntimeError("unrecognized native problem. Check the attached mashup.")
        events[s["id"]] = event(s, letter)
    return sorted(events.values(), key=lambda s: (s["at"], s["id"]))


def later_submissions(record, submissions, handle, end):
    """The handle's own native submissions once the participation is over, in any mode (practice,
    manager, another virtual): upsolve material, never part of the result. Teams never count."""
    cid = record["contest_id"]
    events = {}
    for s in submissions:
        party = s.get("author", {})
        members = party.get("members", [])
        if (s["creationTimeSeconds"] < end or s.get("contestId", cid) != cid or party.get("teamId")
                or party.get("ghost") or len(members) != 1 or members[0].get("handle", "").lower() != handle):
            continue
        letter = native_letter(record, s["problem"])
        if letter is not None:
            events[s["id"]] = event(s, letter)
    return sorted(events.values(), key=lambda s: (s["at"], s["id"]))


def analyze(record, standings, submissions, handle, now):
    """The saved report of one participation. "finished" means that the result can't change: the
    time is over, or every problem is solved and judged before that (nothing is left to do, so
    the report is final and resubmit / benchmark / details don't wait for the clock)."""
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
    all_solved = not pending and all(p["solved"] for p in problems.values())
    participants = []
    for other in standings["rows"]:
        other_handle = participant(other["party"])
        if not other_handle or (other_handle == handle and other is not row):
            continue
        participants.append({"handle": other_handle, "mode": other["party"]["participantType"],
                             "score": other["points"], "rank": other.get("rank"), "penalty": other.get("penalty")})
    return {"started_at": start, "duration_seconds": duration, "finished": all_solved or now >= start + duration,
            "synced_at": now, "mode": mode, "handle": handle, "score": row["points"],
            "penalty": row.get("penalty"), "problems": problems, "pending": pending,
            "submissions": events, "participants": participants,
            "later_submissions": later_submissions(record, submissions, handle, start + duration)}


def native_status(record, handle, api, page_size):
    """All of the handle's submissions in the attached Gym, in pages. Never request source code."""
    submissions = []
    while True:
        page = api("contest.status", {"contestId": record["contest_id"], "handle": handle,
                                      "from": len(submissions) + 1, "count": page_size})
        submissions.extend(page)
        if len(page) < page_size:
            return submissions


def fetch(record, handle, api, now, page_size):
    """Use the signed API only here and in discover(). The same contest.status pages give the
    result and the later submissions, so `report --refresh` is also how upsolves are checked."""
    standings = api("contest.standings", {"contestId": record["contest_id"], "showUnofficial": "true"})
    check_contest(record, standings)
    return analyze(record, standings, native_status(record, handle, api, page_size), handle, now())


# --- Upsolves and public ACs, in original problem coordinates -----------------

def letter_index(record, tracker):
    """Map a problem in original coordinates (either division's copy) to its mashup letter."""
    letters = {}
    for letter, p in source_problems(record, tracker.by_code).items():
        letters[tracker.identify(p)] = letter
        letters[("key", training.key(p))] = letter
    return lambda p: letters.get(tracker.identify(p)) or letters.get(("key", training.key(p)))


def upsolves(record, report, tracker):
    """Work after the participation ended on letters it left unsolved, from the native Gym (saved
    later submissions, plus any synced user.status copy) and from the original problem.

    Returns {"letters": {letter: summary}, "events": [...]}: a summary has the first AC after the
    end ("solved_at", None if not yet), its "source" (mashup / original), the submissions up to it
    ("attempts", "failed_attempts") and "pending"; events list those submissions. The contest
    result is never touched. Requires apply_history() on the tracker.
    """
    unsolved = [letter for letter, p in report["problems"].items() if not p["solved"]]
    if not report["finished"] or not unsolved:
        return {"letters": {}, "events": []}
    end = report["started_at"] + report["duration_seconds"]
    letter_of = letter_index(record, tracker)
    by_letter = defaultdict(list)
    for s in tracker.submissions.values():
        # Public submissions have no mashupId; another mashup with a shared task doesn't count.
        if (s["creationTimeSeconds"] < end or not training.solo(s)
                or s.get("mashupId", record["contest_id"]) != record["contest_id"]):
            continue
        letter = letter_of(s["problem"])
        if letter in unsolved:
            by_letter[letter].append(s)
    letters, events = {}, []
    for letter in unsolved:
        ordered = sorted(by_letter[letter], key=lambda s: (s["creationTimeSeconds"], s.get("id", 0)))
        summary = training.attempt_summary(ordered)
        solved_at = summary["solved_at"]
        kept = [s for s in ordered if solved_at is None or s["creationTimeSeconds"] <= solved_at]
        accepted = next((s for s in kept if s.get("verdict") == "OK"), None)
        letters[letter] = {"solved_at": solved_at, "attempts": len(kept),
                           "failed_attempts": summary["failed_attempts"], "pending": summary["pending"],
                           "source": None if accepted is None else source_label(accepted)}
        events += [{**event(s, letter), "source": source_label(s)} for s in kept]
    return {"letters": letters, "events": sorted(events, key=lambda s: (s["at"], s["id"]))}


def source_label(submission):
    return "mashup" if "mashupId" in submission else "original"


def open_letters(record, report, tracker):
    """Letters left unsolved with no upsolve yet: only then is the public history worth a sync."""
    return [letter for letter, info in upsolves(record, report, tracker)["letters"].items()
            if info["solved_at"] is None]


def resubmission_links(record, tracker):
    """The first native AC per letter, in the contest or an upsolve in the Gym, when the original
    (either division) has no public AC. The normal solved view intentionally includes the mashup."""
    letter_of = letter_index(record, tracker)
    public, native = set(), {}
    for s in sorted(tracker.submissions.values(), key=lambda s: (s["creationTimeSeconds"], s.get("id", 0))):
        if s.get("verdict") != "OK" or not training.solo(s):
            continue
        letter = letter_of(s["problem"])
        if letter is None:
            continue
        if "mashupId" not in s:
            public.add(letter)
        elif s["mashupId"] == record["contest_id"]:
            native.setdefault(letter, s["id"])
    sources = source_problems(record, tracker.by_code)
    return [(letter, f"https://codeforces.com/gym/{record['contest_id']}/submission/{submission_id}",
             f"https://codeforces.com/problemset/submit/{sources[letter]['contestId']}/{sources[letter]['index']}")
            for letter, submission_id in sorted(native.items()) if letter not in public]


# --- Report documents -----------------------------------------------------------

def elapsed(seconds):
    """1:33:04, or 8:00 under an hour. Seconds matter for the timeline and gaps between ACs."""
    if seconds is None:
        return "—"
    hours, rest = divmod(round(seconds), 3600)
    return f"{hours}:{rest // 60:02}:{rest % 60:02}" if hours else f"{rest // 60}:{rest % 60:02}"


def local_label(timestamp):
    """A contest is remembered by the local clock, unlike the UTC dates of the training log."""
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")


def span(seconds):
    """Upsolves can come days later: h:mm:ss within a day, then days and hours."""
    return elapsed(seconds) if seconds < training.DAY else training.duration_label(seconds)


def verdict_span(verdict):
    if verdict == "OK":
        style = "good"
    elif verdict in training.NON_PENALIZED:  # still judging, compilation errors and the like
        style = "warn"
    else:
        style = "bad"
    return Span(notes.verdict_label(verdict), style)


def note_cells(note):
    confidence = note.get("confidence")
    label = "Note" if confidence is None else f"Note ({confidence}%)"
    return Span(label, "note"), note["text"]


def ac_cell(p, start):
    """The time of the first AC, or why there is none."""
    if p["incomplete"]:
        return Span("solved, no time yet" if p["solved"] else "results pending", "warn")
    if p["solved_at"] is None:
        if p["pending"]:
            return Span("judging", "warn")
        return Span("unsolved", "bad") if p["first_submission_at"] is not None else Span("no submissions", "dim")
    at = elapsed(p["solved_at"] - start)
    return Span(f"{at}, judging", "warn") if p["pending"] else Span(at, "good")


def rejected_cell(report, letter):
    """Native rejections, with what they cost: from the first one to the AC."""
    p = report["problems"][letter]
    if p["incomplete"]:
        return "—"
    first = min((s["at"] for s in report["submissions"] if s["letter"] == letter
                 and s["verdict"] not in training.NON_PENALIZED | {"OK"}), default=None)
    count = str(p["rejected"])
    if not p["rejected"] or first is None:
        return count
    if p["solved_at"] is None:
        return f"{count} (first at {elapsed(first - report['started_at'])})"
    return f"{count} ({elapsed(p['solved_at'] - first)} to fix)" if first < p["solved_at"] else count


def own_gap(report, letter):
    """The user's since_previous_ac() for one letter; None if it or an earlier AC has no time."""
    problems = report["problems"]
    at = problems[letter]["solved_at"]
    others = [p["solved_at"] for other, p in problems.items()
              if other != letter and (p["solved"] or p["solved_at"] is not None)]
    return None if at is None or None in others else since_previous_ac(at, others, report["started_at"])


def time_left(report):
    """What was left for the unsolved letters after the last AC, once the result is final."""
    problems = report["problems"]
    unsolved = [letter for letter, p in problems.items() if not p["solved"]]
    times = [p["solved_at"] for p in problems.values() if p["solved"]]
    if not report["finished"] or report["pending"] or not unsolved or not times or None in times:
        return []
    left = report["started_at"] + report["duration_seconds"] - max(times)
    return [para(f"{elapsed(left)} left for {', '.join(unsolved)} after the last AC.")]


def joined(parts, separator=" · "):
    """Spans separated by `separator`, for a line that mixes links and plain text."""
    line = []
    for part in parts:
        line += [separator, part] if line else [part]
    return line


def hint_cells(hint):
    """A recorded hint as a timeline row: help received, kept apart from the user's own notes."""
    suffix = "" if hint["phase"] == "solving" else ", " + hint["phase"].replace("_", " ")
    graded = f" [{hint['evaluation'].replace('_', ' ')}]" if hint.get("evaluation") else ""
    return Span(hint_label(hint)[:-1] + suffix + ")", "warn"), hint["text"] + graded


def document(record, report, entries, later, show_details=False, show_topics=False, terminal=False, comparison=(),
             hints=()):
    """The report as a gitgud_render document: `entries` are the mashup notes, `later` is the
    upsolves() view. Only a few headers are shorter in the terminal; the content is the same.
    `comparison` holds the benchmark() blocks: they go right under the result, and the timeline, the
    longest section, moves to the end so that it doesn't separate the two."""
    start, duration = report["started_at"], report["duration_seconds"]
    end = start + duration
    problems = report["problems"]
    count = sum(p["solved"] for p in problems.values())
    solves = sorted((p["solved_at"], letter) for letter, p in problems.items()
                    if p["solved"] and p["solved_at"] is not None)
    state = "finished" if report["finished"] else "in progress"
    if report["finished"] and not report["pending"] and count == len(problems) == len(solves):
        state += f", all solved with {elapsed(end - solves[-1][0])} left"
    if report["pending"]:
        state += ", provisional (judging or standings pending, run the report again)"
    gym = record["contest_id"]
    who = [report["handle"]] if len(record["handles"]) > 1 else []
    who += [report["mode"].lower().replace("_", " ")] if report["mode"] != "VIRTUAL" else []
    totals = [Span(f"Solved {count}/{len(problems)}", "bold")]
    if report["score"] != count:  # an ICPC score is just the number of solves
        totals.append(f"Codeforces score {report['score']:g}")
    if report.get("penalty"):
        totals.append(f"penalty {report['penalty']}")
    totals.append(f"{local_label(start)}, {elapsed(duration)} long")
    if not report["finished"] or report["pending"]:
        totals.append(f"synced {local_label(report['synced_at'])}")
    doc = [title(joined([Span(f"Mashup {gym}", url=f"https://codeforces.com/gym/{gym}"), *who, state])),
           para(joined(totals)),
           table([("" if terminal else "Problem", "<"), ("AC at", ">"), ("Took", ">"), ("Rejected", "<")],
                 [[letter, ac_cell(p, start), elapsed(own_gap(report, letter)), rejected_cell(report, letter)]
                  for letter, p in problems.items()]),
           *time_left(report)]

    timeline_blocks = [heading("Timeline")]
    rows = [(s["at"], [s["letter"], verdict_span(s["verdict"]), ""]) for s in report["submissions"]]
    rows += [(n["at"], [n["letter"], *note_cells(n)]) for n in entries if n["at"] < end]
    rows += [(h["created_at"], [h["target"]["letter"], *hint_cells(h)]) for h in hints if h["created_at"] < end]
    rows.sort(key=lambda row: row[0])  # stable: a submission stays before a note in the same second
    if rows:
        timeline_blocks.append(table([("Elapsed", ">"), ("Problem", "<"), ("Event", "<"), ("Note", "<")],
                                     [[elapsed(at - start) if at >= start else local_label(at), *cells]
                                      for at, cells in rows]))
    else:
        timeline_blocks.append(para("No submissions or notes."))
    doc += comparison or timeline_blocks
    doc += upsolve_blocks(report, [n for n in entries if n["at"] >= end], later,
                          [h for h in hints if h["created_at"] >= end])

    if len(report["participants"]) > 1:
        doc += [heading("Native standings"),
                table([("Handle", "<"), ("Participation", "<"), ("Rank", ">"), ("Score", ">"), ("Penalty", ">")],
                      [[other["handle"], other["mode"].lower(), str(other["rank"] or "—"), f"{other['score']:g}",
                        str(other["penalty"]) if other["penalty"] is not None else "—"]
                       for other in report["participants"]])]
    if report["finished"] and (show_details or show_topics):
        lines = []
        for letter, p in source_problems(record, {}).items():
            details = [letter]
            if show_details:
                details += [Span(notes.problem_name(p), url=training.problem_url(p)),
                            f"rating {p.get('rating', 'unknown')}", f"solvers {p.get('solvedCount', 'unknown')}"]
            if show_topics:
                details.append(", ".join(p.get("tags", [])) or "topics unknown")
            lines.append(joined(details))
        doc += [heading("Original problems"), items(lines)]
    return doc + timeline_blocks if comparison else doc


def upsolve_blocks(report, notes_after, later, hints_after=()):
    """Upsolves and notes after the end, kept apart from the result; nothing until there is one. Each
    row gives the time since the native start and since the end; a timeline row is a submission up
    to the upsolve or a note."""
    letters = later["letters"] if later["events"] else {}
    if not letters and not notes_after and not hints_after:
        return []
    start = report["started_at"]
    end = start + report["duration_seconds"]
    blocks = [heading("Upsolves" if letters else "After the contest"),
              para("After the end, so the result above doesn't change.", style="dim")]
    if letters:
        rows = []
        for letter, info in letters.items():
            at = info["solved_at"]
            if at is None:
                status = Span("judging", "warn") if info["pending"] else Span("not yet", "dim")
            else:
                status = Span(f"upsolved ({info['source']})", "upsolve")
            tries = str(info["attempts"]) + (f" ({info['failed_attempts']} rejected)" if info["failed_attempts"] else "")
            rows.append([letter, status, "—" if at is None else span(at - start), "—" if at is None else span(at - end),
                         tries])
        blocks.append(table([("Problem", "<"), ("Upsolve", "<"), ("Since start", ">"), ("Since end", ">"),
                             ("Submissions", "<")], rows))
    events = [(s["at"], [s["letter"], s["source"], verdict_span(s["verdict"]), ""]) for s in later["events"]]
    events += [(n["at"], [n["letter"], "", *note_cells(n)]) for n in notes_after]
    events += [(h["created_at"], [h["target"]["letter"], "", *hint_cells(h)]) for h in hints_after]
    if events:
        events.sort(key=lambda row: row[0])
        blocks.append(table([("Since start", ">"), ("Since end", ">"), ("Problem", "<"), ("Where", "<"),
                             ("Event", "<"), ("Note", "<")],
                            [[span(at - start), span(at - end), *cells] for at, cells in events]))
    return blocks


def since_previous_ac(at, others, start=0):
    """Time from the solver's latest earlier AC (or the start) to this one. Entrants and the user are
    measured the same way, so a late problem doesn't carry the time of everything solved before it."""
    return at - max([start, *(t for t in others if t <= at)])


def entrant_gap(problems, results, column):
    """An official entrant's since_previous_ac() for one column, None when a time is missing.

    Other versions of the same task don't count as the previous AC: F2 minutes after F1 says nothing
    about solving F2 alone, which is what a mashup asks for."""
    at = results[column].get("bestSubmissionTimeSeconds")
    task = task_label(problems[column]["index"])
    others = [r.get("bestSubmissionTimeSeconds") for p, r in zip(problems, results)
              if r.get("points", 0) > 0 and task_label(p["index"]) != task]
    return None if at is None or None in others else since_previous_ac(at, others)


def historical_result(standings, changes, index, handle, interval):
    """Use oldRating at that round and official solo rows only. Neither current ratings
    nor virtual scores are comparable substitutes. Solvers with missing AC times have no gap."""
    contest, problems = standings["contest"], standings["problems"]
    if (contest.get("phase") != "FINISHED" or contest.get("frozen")
            or contest.get("type") not in ("CF", "ICPC")):
        return None
    column = next((i for i, p in enumerate(problems) if p["index"] == index), None)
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
            group[name] = row["problemResults"]
    if not group:
        return None
    solvers = [results for results in group.values() if results[column]["points"] > 0]
    failed = sum(r[column]["points"] <= 0 and r[column].get("rejectedAttemptCount", 0) > 0 for r in group.values())
    gaps = [gap for results in solvers if (gap := entrant_gap(problems, results, column)) is not None]
    rejections = [r[column]["rejectedAttemptCount"] for r in solvers if "rejectedAttemptCount" in r[column]]
    return {"interval": (low, high), "n": len(group), "solved": len(solvers), "failed": failed,
            "gaps": sorted(gaps), "rejection_counts": len(rejections),
            "first_try": sum(count == 0 for count in rejections),
            "mean_rejections": statistics.mean(rejections) if rejections else None}


def reachable_interval(changes, interval):
    """The target range, or the closest one of its size below it that the round's best rating
    reaches: nobody rated 2300 enters a Div. 2 round officially, but its top entrants still tell a lot."""
    low, high = interval
    size = high - low + 1
    top = max((c.get("oldRating", 0) for c in changes), default=0)
    shift = max(0, math.ceil((low - top) / size)) * size
    return low - shift, high - shift


def round_references(p, handle, interval, data, now):
    """What one original round says about problem `p`: {"target": result, "bands": [result or None]},
    or {"missing": why} when it says nothing."""
    try:
        standings = data.load(p["contestId"], "standings")
        contest = standings["contest"]
        end = contest.get("startTimeSeconds", now) + contest.get("durationSeconds", 0)
        changes = data.load(p["contestId"], "ratingChanges", settled=end + RATINGS_SETTLED < now)
        if not changes:
            return {"missing": "unrated round"}
        target = historical_result(standings, changes, p["index"], handle, reachable_interval(changes, interval))
        if target is None:
            return {"missing": UNAVAILABLE}
        return {"target": target, "bands": [historical_result(standings, changes, p["index"], handle, band)
                                            for band in rating_bands(interval)]}
    except (requests.RequestException, RuntimeError, OSError, ValueError, KeyError, TypeError):
        return {"missing": UNAVAILABLE}


def rating_bands(interval):
    low, high = interval
    return [(low + step * (high - low + 1), high + step * (high - low + 1)) for step in BANDS]


def range_label(interval):
    return f"{interval[0]}–{interval[1]}"


def benchmark(manifest, report, handle, interval, data, show_details=False, terminal=False, bar_style=None,
              required=False, hidden=()):
    """The only mashup code path reading historical data. Reuse the public VC disk cache. Without any
    usable round (offline, say) there is nothing to show, unless the comparison is `required`.
    The rounds of the `hidden` letters aren't even read, so nothing about them can slip out.

    Speed among solvers flatters or punishes on its own: being slower than most of the few who
    solved a hard problem still beats everyone who didn't. So each row shows both shares and a bar
    of the whole range."""
    rounds = {p["letter"]: {"missing": HIDDEN} if p["letter"] in hidden
              else round_references(p, handle, interval, data, report["started_at"]) for p in manifest["problems"]}
    if not required and {found.get("missing") for found in rounds.values()} in ({UNAVAILABLE}, {UNAVAILABLE, HIDDEN}):
        return []
    problem = ("" if terminal else "Problem", "<")
    rows, notes_below = [], []
    if hidden:
        notes_below.append(f"{', '.join(hidden)}: hidden until you solve {'it' if len(hidden) == 1 else 'them'}, "
                     "or use --show-details.")
    for letter, found in rounds.items():
        gap = own_gap(report, letter)
        you = elapsed(gap) if gap is not None else "solved" if report["problems"][letter]["solved"] else "unsolved"
        if "missing" in found:
            rows.append([letter, you, "—", "—", "—", "", Span(found["missing"], "dim")])
            continue
        target = found["target"]
        mark = "*" if target["interval"] != tuple(interval) else ""
        if mark:
            notes_below.append(f"{letter}*: nobody rated {range_label(interval)} entered officially, "
                         f"compared with {range_label(target['interval'])}.")
        rows.append([letter + mark, you,
                     elapsed(statistics.median(target["gaps"])) if target["gaps"] else "—",
                     *(("—" if share is None else f"{share:.0%}") for share in shares(target, gap)),
                     Span(bar(target, gap), bar_style), f"{target['solved']}/{target['n']} ({target['solved'] / target['n']:.0%})"])
    doc = [heading(f"Compared with {range_label(interval)} in the original rounds"),
           table([problem, ("You", ">"), ("Median", ">"), ("Faster", ">"), ("Ahead", ">"),
                  ("" if terminal else "Everyone", "<"), ("Solved by", "<")], rows),
           para([Span("█", bar_style), " as fast as you or faster  ", Span("▓", bar_style), " slower  ",
                 Span("░", bar_style), " tried and failed  ", Span("·", bar_style), " never submitted"],
                "Faster: than solvers. Ahead: of everyone, counting ░ and · as behind you.",
                "You and Median: time since the previous AC.",
                *notes_below, style="dim")]
    doc += band_blocks(rounds, report, interval, problem)
    if show_details:
        doc += detail_blocks(rounds, interval, problem)
    return doc


def shares(reference, own):
    """(share of the solvers, share of everyone) the user was faster than, or (None, None) without
    a time. Someone who didn't solve it is behind; solvers without a time are left out."""
    if own is None or not reference["gaps"]:
        return None, None
    slower, timed = sum(gap > own for gap in reference["gaps"]), len(reference["gaps"])
    missed = reference["n"] - reference["solved"]
    return slower / timed, (slower + missed) / (timed + missed)


def bar(reference, own):
    """The whole range as one bar. A tie isn't slower than the user, so the ▓ part agrees with
    "Faster". Every solver is ahead of a user who didn't solve the problem.
    Those who never submitted are kept apart: they may have been stuck or out of time, so when they
    are most of the range, "ahead of everyone" says little."""
    solved, failed = reference["solved"], reference["failed"]
    never = reference["n"] - solved - failed
    timed = len(reference["gaps"])
    parts = ([solved, 0, failed, never] if own is None
             else [ahead := sum(gap <= own for gap in reference["gaps"]), timed - ahead, failed, never])
    text, done, total = "", 0, sum(parts)
    for mark, part in zip("█▓░·", parts):  # round the running total, so the widths always add up
        done += part
        text += mark * (round(BAR_WIDTH * done / total) - len(text)) if total else ""
    return text


def band_blocks(rounds, report, interval, problem):
    """The same "ahead of everyone" share for nearby rating ranges, from the same cached rounds. An
    unsolved problem shows how many solved it instead."""
    rows = []
    for letter, found in rounds.items():
        gap = own_gap(report, letter)
        cells = []
        for reference in found.get("bands", []):
            if reference is None or reference["n"] < MIN_SAMPLE:
                cells.append("—")
            elif not report["problems"][letter]["solved"]:
                cells.append(f"{reference['solved'] / reference['n']:.0%} solved")
            else:
                share = shares(reference, gap)[1]
                cells.append("—" if share is None else f"{share:.0%}")
        if set(cells) - {"—"}:
            rows.append([letter, *cells])
    if not rows:
        return []
    return [heading("Ahead of everyone, by rating", 3),
            table([problem, *((range_label(band), ">") for band in rating_bands(interval))], rows)]


def detail_blocks(rounds, interval, problem):
    """--show-details: how the compared range got there (* = a lower range, as in benchmark())."""
    rows = []
    for letter, found in rounds.items():
        if "missing" in found:
            continue
        r = found["target"]
        middle = "—"
        if len(r["gaps"]) >= MIN_SAMPLE:
            low, _, high = statistics.quantiles(r["gaps"], n=4, method="inclusive")
            middle = f"{elapsed(low)}–{elapsed(high)}"
        rows.append([letter + ("*" if r["interval"] != tuple(interval) else ""), middle, f"{r['first_try']}/{r['rejection_counts']}" if r["rejection_counts"] else "—",
                     "—" if r["mean_rejections"] is None else f"{r['mean_rejections']:.1f}",
                     str(r["failed"]), str(r["n"] - r["solved"] - r["failed"])])
    if not rows:
        return []
    return [heading("Attempts in the compared range", 3),
            table([problem, ("Middle half", ">"), ("First try", ">"), ("Avg. rejected", ">"),
                   ("Tried, failed", ">"), ("Never tried", ">")], rows),
            para("Middle half: the times of the solvers from 25% to 75%. First try and average: solvers only.",
                 style="dim")]
