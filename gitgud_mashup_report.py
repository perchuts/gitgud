"""Reports from native Codeforces mashup standings and submissions.

Keep the contest clock, score and submission timeline independent of the practice cache.
Submissions after the participation ends are kept apart as upsolves: they never change the
saved result. Reports are built once as gitgud_render documents (terminal or Markdown).
Only an explicit benchmark reads original-round standings and prior ratings.
"""

import itertools
import statistics
from collections import defaultdict

import requests

import gitgud_notes as notes
import gitgud_training as training
from gitgud_mashup import source_problems
from gitgud_render import Span, heading, items, para, table, title

MODES = ("CONTESTANT", "VIRTUAL", "OUT_OF_COMPETITION")
MIN_QUARTILE_SAMPLE = 4  # fewer benchmark solvers than this say nothing about quartiles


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
    """Second resolution matters for the submission timeline and gaps between ACs."""
    if seconds is None:
        return "—"
    seconds = round(seconds)
    return f"{seconds // 3600}:{seconds // 60 % 60:02}:{seconds % 60:02}"


def signed(seconds):
    return ("-" if seconds < 0 else "+") + elapsed(abs(seconds))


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


RESULT_STYLES = {"solved": "good", "attempted, unsolved": "bad", "no submissions": "dim"}


def result_span(p):
    first, ac = p["first_submission_at"], p["solved_at"]
    status = "solved" if ac is not None else ("attempted, unsolved" if first is not None else "no submissions")
    if p["incomplete"]:
        status = "solved, incomplete timeline" if p["solved"] else "results pending"
    elif p["pending"]:
        status = "judging" if ac is None else "solved, judging"
    return Span(status, RESULT_STYLES.get(status, "warn"))


def joined(parts, separator=" · "):
    """Spans separated by `separator`, for a line that mixes links and plain text."""
    line = []
    for part in parts:
        line += [separator, part] if line else [part]
    return line


def document(record, report, entries, later, show_details=False, show_topics=False, terminal=False):
    """The report as a gitgud_render document: `entries` are the mashup notes, `later` is the
    upsolves() view. Only a few headers are shorter in the terminal; the content is the same."""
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
    penalty = f" · penalty {report['penalty']}" if report.get("penalty") else ""
    doc = [title(f"{record['manifest']['name']} · {report['handle']}"),
           para([Span(f"Codeforces Gym {gym}", url=f"https://codeforces.com/gym/{gym}"),
                 f" · {report['mode'].lower()} · {state}"],
                f"Started {training.date_label(start)} · duration {elapsed(duration)} "
                f"· synced {training.date_label(report['synced_at'])}",
                [Span(f"Solved {count}/{len(problems)}", "bold"), " · Codeforces score ",
                 Span(f"{report['score']:g}", "bold"), penalty]),
           para("Times are h:mm:ss from the native start. Gaps between submissions include time on other problems.",
                style="dim")]

    def since_start(at):
        return elapsed(at - start) if at is not None else "—"

    doc.append(table([("Problem", "<"), ("Result", "<"), ("First sub." if terminal else "First submission", ">"),
                      ("First AC", ">"), ("Unsuccessful", ">")],
                     [[letter, result_span(p), since_start(p["first_submission_at"]), since_start(p["solved_at"]),
                       "—" if p["incomplete"] else str(p["unsuccessful"])] for letter, p in problems.items()]))
    if count == len(solves) and count >= 2:
        doc += [para("Time between first ACs"),
                items([f"{a} → {b} in {elapsed(t2 - t1)}" for (t1, a), (t2, b) in itertools.pairwise(solves)])]

    doc.append(heading("Timeline"))
    rows = [(s["at"], [s["letter"], verdict_span(s["verdict"]), ""]) for s in report["submissions"]]
    rows += [(n["at"], [n["letter"], *note_cells(n)]) for n in entries if n["at"] < end]
    rows.sort(key=lambda row: row[0])  # stable: a submission stays before a note in the same second
    if rows:
        doc.append(table([("Elapsed", ">"), ("Problem", "<"), ("Event", "<"), ("Note", "<")],
                         [[elapsed(at - start) if at >= start else training.date_label(at), *cells]
                          for at, cells in rows]))
    else:
        doc.append(para("No submissions or notes."))
    doc += upsolve_blocks(report, [n for n in entries if n["at"] >= end], later)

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
    return doc


def upsolve_blocks(report, notes_after, later):
    """Upsolves and notes after the end, kept apart from the result. Each row gives the time since
    the native start and since the end; a timeline row is a submission up to the upsolve or a note."""
    letters = later["letters"]
    if not letters and not notes_after:
        return []
    start = report["started_at"]
    end = start + report["duration_seconds"]
    blocks = [heading("Upsolves" if letters else "After the contest"),
              para("After the participation ended, so the result above doesn't change. "
                   "Times count from the native start and from its end.", style="dim")]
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


def task_label(index):
    """F1 and F2 are versions of one task: F."""
    return index.rstrip("0123456789") or index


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
    gaps = [gap for results in solvers if (gap := entrant_gap(problems, results, column)) is not None]
    rejections = [r[column]["rejectedAttemptCount"] for r in solvers if "rejectedAttemptCount" in r[column]]
    return {"n": len(group), "solved": len(solvers), "gaps": sorted(gaps), "rejection_counts": len(rejections),
            "first_try": sum(count == 0 for count in rejections),
            "mean_rejections": statistics.mean(rejections) if rejections else None}


def benchmark(manifest, report, handle, interval, data, terminal=False):
    """The only mashup code path reading historical data. Reuse the public VC disk cache."""
    gaps, results = [], []
    for p in manifest["problems"]:
        letter, cid = p["letter"], p["contestId"]
        try:
            standings = data.load(cid, "standings")
            changes = data.load(cid, "ratingChanges")
            reference = historical_result(standings, changes, p["index"], handle, interval)
        except (requests.RequestException, RuntimeError, OSError, ValueError, KeyError, TypeError):
            reference = None
        gaps.append(gap_row(letter, reference, report))
        results.append(result_row(letter, reference, report))
    problem = ("" if terminal else "Problem", "<")
    return [heading(f"Original rounds · pre-contest rating {interval[0]}–{interval[1]}"),
            para("Official solo entrants with a published prior rating, excluding you.", style="dim"),
            para([Span("Time since the previous AC", "bold")]),
            table([problem, ("Solvers", ">"), ("25%", ">"), ("Median", ">"), ("75%", ">"), ("You", ">"),
                   ("vs median", ">"), ("Faster than", ">")], gaps),
            para("From a solver's latest earlier AC on any problem, or from the start for their first, to this AC. "
                 "Yours is measured the same way in the mashup. Another version of the same task (F1 for F2) doesn't "
                 "count as the previous AC.",
                 "25% / 75%: a quarter / three quarters of the solvers took at most this long "
                 f"(needs {MIN_QUARTILE_SAMPLE} solvers). Faster than: the solvers who took longer than you. "
                 "Entrants who didn't solve the problem have no time and aren't counted.", style="dim"),
            para([Span("Solves and rejections", "bold")]),
            table([problem, ("Solved", ">"), ("First try", ">"), ("Avg. rejections", ">"), ("You", "<")], results),
            para("First try: solvers without a rejected attempt. Avg. rejections: rejected attempts per solver. "
                 "Yours come from the native results.",
                 "Time spent on other problems in between is included, and round length, problem order and other "
                 "tasks vary, so none of this measures isolated work or gives a performance rating.", style="dim")]


def own_status(mine):
    if mine["solved_at"] is not None:
        return "solved"
    return "unsolved" if mine["attempts"] else "no submissions"


def gap_row(letter, reference, report):
    problems = report["problems"]
    at = problems[letter]["solved_at"]
    own = None if at is None else since_previous_ac(
        at, [p["solved_at"] for other, p in problems.items() if other != letter and p["solved_at"] is not None],
        report["started_at"])
    you = own_status(problems[letter]) if own is None else elapsed(own)
    if not reference:
        return [letter, "unavailable", "—", "—", "—", you, "—", "—"]
    gaps = reference["gaps"]
    if not gaps:
        return [letter, "0", "—", "—", "—", you, "—", "—"]
    median = statistics.median(gaps)
    low = high = None
    if len(gaps) >= MIN_QUARTILE_SAMPLE:
        low, _, high = statistics.quantiles(gaps, n=4, method="inclusive")
    row = [letter, str(len(gaps)), elapsed(low), elapsed(median), elapsed(high), you]
    if own is None:
        return row + ["—", "—"]
    return row + [signed(own - median), f"{sum(gap > own for gap in gaps) / len(gaps):.0%}"]


def result_row(letter, reference, report):
    mine = report["problems"][letter]
    you = f"{own_status(mine)}, {mine['rejected']} rejected"
    if not reference:
        return [letter, "unavailable", "—", "—", you]
    n, solved, mean = reference["n"], reference["solved"], reference["mean_rejections"]
    counted = reference["rejection_counts"]
    return [letter, f"{solved}/{n} ({solved / n:.1%})", f"{reference['first_try']}/{counted}" if counted else "—",
            "—" if mean is None else f"{mean:.1f}", you]
