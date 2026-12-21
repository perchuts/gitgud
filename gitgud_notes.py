"""Practice notes: thoughts written while solving, postmortems, and the `gitgud notes` report.

`gitgud note "TEXT" [CONFIDENCE]` adds a note to the active problem without contacting
Codeforces. With --notes, `gitgud done` / `gitgud give-up` end with a short postmortem (in
interactive terminals only) and plain `gitgud` reminds you to take notes. `gitgud notes` prints
everything as Markdown, to read or to paste into an LLM conversation, or as CSV.

Notes are the user's own words and can't be rebuilt from Codeforces, so they live in their own
file (NOTES_FILE in gitgud.py), apart from the disposable caches, keyed by handle and session id:
every attempt at a problem has its own history. Note times are automatic and count from the
suggestion, breaks included, like "time open". Breaks are never spread over the timeline: the
report compares the time open with the working time the user reported and leaves solves with
longer breaks out of the timing statistics. Notes don't affect --smart.
"""

import copy
import csv
import json
import re
import statistics
import sys
from collections import Counter
from datetime import datetime, timezone

from gitgud_training import DAY, date_label, duration_label, problem_url, session_label

# With --notes, plain `gitgud` reminds you to take notes once the active problem has been open
# this many minutes without any (`--note-reminder MIN`; 0 = never).
DEFAULT_REMINDER_MINUTES = 15
# Timing statistics only use solves whose time open exceeds the reported working time by at most
# this many minutes (`gitgud notes --max-break MIN`): longer breaks can't be placed on the timeline.
DEFAULT_MAX_BREAK_MINUTES = 5
# The calibration table groups graded conjectures by the confidence written with them.
CONFIDENCE_BUCKETS = (("<50", 0, 49), ("50-69", 50, 69), ("70-89", 70, 89), ("90-100", 90, 100))
# Problem fields copied into a notes entry, so that it stays readable if the caches are deleted.
PROBLEM_FIELDS = ("contestId", "index", "name", "rating", "tags")
SHORT_VERDICTS = {"OK": "AC", "WRONG_ANSWER": "WA", "TIME_LIMIT_EXCEEDED": "TLE",
                  "MEMORY_LIMIT_EXCEEDED": "MLE", "RUNTIME_ERROR": "RE", "COMPILATION_ERROR": "CE",
                  "IDLENESS_LIMIT_EXCEEDED": "ILE"}
# Postmortem grades: "1- 3+" marks note 1 incorrect and note 3 correct; "2?" ungrades note 2.
GRADE = re.compile(r"(\d+)\s*([-+?])")
GRADE_MARKS = {"+": True, "-": False, "?": None}
# Session statuses as the report names them ("unknown": the caches no longer have the session).
STATUS_LABELS = {"solved": "solved", "given_up": "given up", "replaced": "skipped", "active": "in progress",
                 "already_solved": "already solved", "unknown": "without session data"}
TIMING_COLUMNS = (("Core idea", "idea_minute"), ("First submission", "first_submission_minute"),
                  ("AC", "ac_minute"), ("Idea to first submission", "idea_to_submission_minutes"))
SKIP = object()  # what ask_valid returns when a question is skipped with Enter


def load_store(path):
    """The notes file's contents ({} before the first note). Unlike a cache, an unreadable file
    stops gitgud: starting over would overwrite notes that can't be rebuilt."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except ValueError as error:
        raise RuntimeError(f"can't read your notes in {path} ({error}); "
                           "fix or move that file (gitgud won't overwrite it)") from error


def interactive():
    """Whether questions can be asked: postmortems only run when stdin and stdout are terminals."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def clean(text):
    """Notes and answers are one line: runs of whitespace, newlines included, become one space."""
    return " ".join(text.split())


def parse_confidence(raw):
    """A confidence from "60" or "60%": a whole number from 0 to 100."""
    text = raw.strip().removesuffix("%")
    if not (text.isascii() and text.isdigit()) or int(text) > 100:
        raise ValueError(f"{raw!r} is not a confidence: give a whole number from 0 to 100")
    return int(text)


def parse_note_number(raw, count):
    if raw.isascii() and raw.isdigit() and 1 <= int(raw) <= count:
        return int(raw)
    raise ValueError(f"Give a note number from 1 to {count}, or press Enter to skip.")


def parse_grades(raw, count):
    """{note number: True / False / None} from postmortem grades like "1- 3+" ("2?" ungrades)."""
    if GRADE.sub("", raw).replace(",", " ").strip():
        raise ValueError("Write note numbers followed by + (correct) or - (incorrect), e.g. 1- 3+.")
    grades = {}
    for number, mark in GRADE.findall(raw):
        if not 1 <= int(number) <= count:
            raise ValueError(f"There is no note {number}: the notes are numbered 1 to {count}.")
        grades[int(number)] = GRADE_MARKS[mark]
    return grades


def minutes_label(minutes):
    """Whole minutes as the notes show them: "8m", or "1h 32m" / "2d 3h" from an hour on (a median
    can end in .5)."""
    return duration_label(minutes * 60) if minutes >= 60 else f"{minutes:g}m"


def plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


class Notebook:
    """One handle's notes inside the notes file: {"sessions": {session id: entry}}.

    An entry has "problem" and "started_at" (copied from the session, so that it stays readable
    if the caches are deleted), "notes" and the postmortem answers: "core_note" (the number of
    the note that first held the core idea of the solution), "lesson" (after a solve) and
    "blocker" (after a give-up). A note has "text", "confidence" (0-100 or None), "at" (when it
    was written), "elapsed_seconds" (since the suggestion, breaks included) and "correct"
    (True / False, or None = ungraded: an abandoned or unverified idea isn't necessarily wrong).

    Mashup notes live apart, in {"mashups": {local id: [note]}}: a note there has "at", "letter",
    "text" and "confidence" (missing in notes from older versions). They are never graded.
    """

    def __init__(self, data):
        self.sessions = data.setdefault("sessions", {})
        self.data = data

    def mashup_notes(self, local_id):
        return self.data.get("mashups", {}).get(local_id, [])

    def add_mashup(self, local_id, letter, text, confidence, now):
        """Add a note to a mashup letter; returns the confirmation to print. The real participation
        start may only be known later, when the report is synced, so no elapsed time is stored."""
        entries = self.data.setdefault("mashups", {}).setdefault(local_id, [])
        entries.append({"at": now, "letter": letter, "text": clean(text), "confidence": confidence})
        number = sum(entry["letter"] == letter for entry in entries)
        sure = f" ({confidence}% confident)" if confidence is not None else ""
        return f"Note {number} on {letter}{sure}."

    @staticmethod
    def new_entry(problem, started_at):
        entry = {"problem": {f: problem[f] for f in PROBLEM_FIELDS if f in problem},
                 "started_at": started_at, "notes": []}
        if problem.get("profile"):  # kept so the notes still say it if the caches are deleted
            entry["profile"] = problem["profile"]
        return entry

    def add(self, active, text, confidence, now):
        """Add a note to the active problem's session; returns the confirmation to print."""
        entry = self.sessions.setdefault(active["session_id"], self.new_entry(active, active["picked_at"]))
        elapsed = max(0, now - active["picked_at"])
        entry["notes"].append({"text": clean(text), "confidence": confidence, "at": now,
                               "elapsed_seconds": elapsed, "correct": None})
        sure = f" ({confidence}% confident)" if confidence is not None else ""
        return (f"Note {len(entry['notes'])} on {active['contestId']}{active['index']} "
                f"at {minutes_label(elapsed // 60)}{sure}.")

    def reminder(self, active, now, minutes):
        """What plain `gitgud` prints once the active problem has been open `minutes` minutes
        without a note; None before that, once it has a note, or when minutes is 0."""
        open_seconds = now - active.get("picked_at", now)
        if not minutes or open_seconds < minutes * 60 or self.sessions.get(active.get("session_id"), {}).get("notes"):
            return None
        shown = f"{open_seconds // 60} min" if open_seconds < 3600 else duration_label(open_seconds)
        return f"{shown} in. Run `gitgud note` to record your thoughts."

    def record_postmortem(self, session, answers):
        """Store answers from ask_postmortem on the session's entry, creating it if needed: None
        clears an answer, "grades" maps note numbers to True / False / None. Returns whether
        anything changed."""
        before = (self.sessions.get(session["id"])
                  or self.new_entry({**session["problem"], "profile": session.get("profile")}, session["started_at"]))
        entry = copy.deepcopy(before)
        for number, correct in answers.get("grades", {}).items():
            entry["notes"][number - 1]["correct"] = correct
        for field in ("core_note", "lesson", "blocker"):
            if field in answers:
                entry.pop(field, None)
                if answers[field] is not None:
                    entry[field] = answers[field]
        if entry == before:
            return False
        self.sessions[session["id"]] = entry
        return True


# --- Asking -----------------------------------------------------------------

def ask_note():
    """`gitgud note` without arguments: ask for the note and its confidence. Returns
    (text, confidence or None); text is "" when nothing was written."""
    text = clean(input("Current idea or obstacle? "))
    if not text:
        return "", None
    confidence = ask_valid("Confidence this idea is correct? (0-100, Enter to skip) ", parse_confidence)
    return text, None if confidence is SKIP else confidence


def ask_valid(question, parse):
    """Ask until `parse` accepts the answer (it raises ValueError saying what to fix);
    returns SKIP when the question is skipped with Enter."""
    while True:
        answer = input(question).strip()
        if not answer:
            return SKIP
        try:
            return parse(answer)
        except ValueError as error:
            print(error)


def note_line(number, note, core):
    """A note as the postmortem lists it, e.g. "  1. [8m, 60%] Maybe greedy by deadline"."""
    details = [minutes_label(note["elapsed_seconds"] // 60)]
    if note.get("confidence") is not None:
        details.append(f"{note['confidence']}%")
    if note.get("correct") is not None:
        details.append("correct" if note["correct"] else "incorrect")
    return f"  {number}. [{', '.join(details)}] {note['text']}{' (core idea)' if number == core else ''}"


def ask_postmortem(session, entry):
    """Ask the postmortem questions on a solved or given-up session (`entry`: its notes entry or
    None); returns the answers given, for Notebook.record_postmortem.

    Enter skips a question and keeps any earlier answer, so running `gitgud done` again edits
    the postmortem; "-" clears an answer. Times are never asked for: the notes and submissions
    carry them. Ctrl-C / Ctrl-D stops the questions, keeping the answers given so far.
    """
    entry = entry or {}
    notes = entry.get("notes", [])
    solved = session["status"] == "solved"
    core = entry.get("core_note")
    print(f"\nPostmortem for {session_label(session)}. Press Enter to skip a question.")
    for number, note in enumerate(notes, 1):
        print(note_line(number, note, core))
    if not notes:
        print("  No notes on this attempt.")
    answers = {}
    try:
        if solved and notes:
            hint = "number, Enter to skip" if core is None else f"number, Enter keeps {core}, - clears it"
            answer = ask_valid(f"Which note first contained the core idea of your solution? ({hint}) ",
                               lambda raw: None if raw == "-" else parse_note_number(raw, len(notes)))
            if answer is not SKIP:
                answers["core_note"] = answer
        if any(note.get("confidence") is not None for note in notes):
            graded = any(note.get("correct") is not None for note in notes)
            hint = ("e.g. 1- 3+; 2? ungrades note 2; Enter keeps the grades above" if graded
                    else "e.g. 1- 3+, Enter to skip")
            answer = ask_valid(f"Which conjectures were correct or incorrect? ({hint}) ",
                               lambda raw: parse_grades(raw, len(notes)))
            if answer is not SKIP:
                answers["grades"] = answer
        field, question = (("lesson", "What could you have noticed or asked yourself earlier?") if solved
                           else ("blocker", "What was blocking your progress?"))
        earlier = entry.get(field)
        if earlier:
            print(f"  Earlier answer: {earlier}")
        answer = ask_valid(f"{question} ({'Enter keeps it, - clears it' if earlier else 'Enter to skip'}) ",
                           lambda raw: None if raw == "-" else clean(raw))
        if answer is not SKIP:
            answers[field] = answer
    except (EOFError, KeyboardInterrupt):
        print()
    return answers


# --- Report -----------------------------------------------------------------
# The report counts whole minutes since the suggestion (breaks included), and every interval is
# the difference of two such minute marks, so its numbers always agree with the timeline.

def describe(session_id, entry, session, submissions, now):
    """An attempt as the report shows it: the entry's notes and answers, plus what the cached
    session (None if the caches no longer have it) and its submissions say. "...minute" values
    are whole minutes since the suggestion, "...minutes" are intervals; None when unknown or
    not applicable.

    A core idea first written down after the first submission (e.g. after a wrong answer) gets
    "submission_to_idea_minutes" instead of a negative "idea_to_submission_minutes".
    """
    session = session or {}
    notes = entry.get("notes", [])
    problem = {**entry.get("problem", {}), **session.get("problem", {})}
    started = session.get("started_at", entry.get("started_at"))
    status = session.get("status", "unknown")

    def minutes(seconds):
        return None if seconds is None else max(0, seconds) // 60

    def minute(timestamp):
        return None if timestamp is None else minutes(timestamp - started)

    first_at, solved_at = session.get("first_submission_at"), session.get("solved_at")
    first_minute, ac_minute = minute(first_at), minute(solved_at)
    core = entry.get("core_note")
    core_note = notes[core - 1] if isinstance(core, int) and 1 <= core <= len(notes) else None
    idea_minute = minutes(core_note["elapsed_seconds"]) if core_note else None
    idea_to_submission = submission_to_idea = None
    if core_note and first_at is not None:
        if core_note["at"] <= first_at:
            idea_to_submission = max(0, first_minute - idea_minute)
        else:
            submission_to_idea = max(0, idea_minute - first_minute)
    open_minutes = minutes(now - started) if status == "active" else minutes(session.get("elapsed_seconds"))
    spent_minutes = minutes(session.get("spent_seconds"))

    timeline = [{"at": note["at"], "minute": minutes(note["elapsed_seconds"]), "type": "note", "text": note["text"],
                 "confidence": note.get("confidence"), "correct": note.get("correct"), "core": note is core_note}
                for note in notes]
    timeline += [{"at": s["creationTimeSeconds"], "minute": minute(s["creationTimeSeconds"]), "type": "submission",
                  "verdict": verdict_label(s.get("verdict"))} for s in submissions]
    ending = {"given_up": "gave up", "replaced": "skipped"}.get(status)
    if ending and "ended_at" in session:
        timeline.append({"at": session["ended_at"], "minute": minute(session["ended_at"]), "type": ending})
    timeline.sort(key=lambda row: row["at"])  # stable: a note comes before a submission in the same second

    if "ended_at" in session:
        last_at = session["ended_at"]
    else:
        last_at = now if status == "active" else max([started] + [note["at"] for note in notes])
    return {
        "id": session_id, "problem": problem, "status": status, "started_at": started, "last_at": last_at,
        "notes": notes, "timeline": timeline, "core_note": core if core_note else None,
        "open_minutes": open_minutes, "spent_minutes": spent_minutes,
        "away_minutes": (max(0, open_minutes - spent_minutes)
                         if open_minutes is not None and spent_minutes is not None else None),
        "felt": session.get("felt"), "profile": session.get("profile") or entry.get("profile"),
        "submissions": session.get("attempts"), "wrong_submissions": session.get("failed_attempts"),
        "first_accepted": (session.get("attempts") == 1 if solved_at is not None
                           else False if first_at is not None else None),
        "idea_minute": idea_minute, "first_submission_minute": first_minute, "ac_minute": ac_minute,
        "idea_to_submission_minutes": idea_to_submission, "submission_to_idea_minutes": submission_to_idea,
        "submission_to_ac_minutes": ac_minute - first_minute if ac_minute is not None else None,
        "lesson": entry.get("lesson"), "blocker": entry.get("blocker"),
    }


def verdict_label(verdict):
    if verdict is None:
        return "testing"
    return SHORT_VERDICTS.get(verdict, verdict.replace("_", " ").lower())


def attempts(notebook, tracker, window_days=0):
    """Every attempt with notes or postmortem answers, oldest first (see describe). With
    `window_days`, only those that ended (or are still open) within the last `window_days` days."""
    sessions = {s["id"]: s for s in tracker.data["sessions"]}
    by_problem = tracker.submissions_by_problem()
    found = []
    for session_id, entry in notebook.sessions.items():
        if not entry.get("notes") and not any(entry.get(f) is not None for f in ("core_note", "lesson", "blocker")):
            continue
        session = sessions.get(session_id)
        submissions = tracker.session_submissions(session, by_problem) if session else []
        attempt = describe(session_id, entry, session, submissions, tracker.now)
        if not window_days or attempt["last_at"] >= tracker.now - window_days * DAY:
            found.append(attempt)
    return sorted(found, key=lambda a: a["started_at"])


def in_timing(attempt, max_break_minutes):
    """Whether a solve counts in the timing statistics: it has a reported working time, and its
    time open exceeds it by at most `max_break_minutes`, so its timeline is close to working
    time. Breaks are never guessed or spread over the timeline."""
    return (attempt["status"] == "solved" and attempt["away_minutes"] is not None
            and attempt["away_minutes"] <= max_break_minutes)


def calibration(found):
    """(bucket label, count, average confidence, share correct) per CONFIDENCE_BUCKETS, over the
    graded notes that have a confidence; the averages are None for an empty bucket."""
    graded = [(note["confidence"], note["correct"]) for a in found for note in a["notes"]
              if note.get("confidence") is not None and note.get("correct") is not None]
    rows = []
    for label, low, high in CONFIDENCE_BUCKETS:
        bucket = [(confidence, correct) for confidence, correct in graded if low <= confidence <= high]
        rows.append((label, len(bucket),
                     statistics.mean(c for c, _ in bucket) if bucket else None,
                     statistics.mean(ok for _, ok in bucket) if bucket else None))
    return rows


def timing_rows(timed, by_rating):
    """(label, solves, cells) rows of medians over the solves in `timed`: one row per rating if
    `by_rating`, then "all". Every cell gives its sample size."""
    groups = []
    if by_rating:
        ratings = sorted({a["problem"].get("rating") for a in timed}, key=lambda r: (r is None, r or 0))
        groups = [(str(r) if r is not None else "unrated", [a for a in timed if a["problem"].get("rating") == r])
                  for r in ratings]
    rows = []
    for label, group in groups + [("all", timed)]:
        cells = []
        for _, field in TIMING_COLUMNS:
            values = [a[field] for a in group if a[field] is not None]
            cells.append(f"{minutes_label(statistics.median(values))} (n={len(values)})" if values else "— (n=0)")
        rows.append((label, len(group), cells))
    return rows


def percent(share):
    return f"{100 * share:.0f}%"


def cell(text):
    """Text for a Markdown table cell: a "|" would end the cell."""
    return str(text).replace("|", "\\|")


def problem_name(problem):
    return f"{problem.get('contestId', '?')}{problem.get('index', '?')}"


def summary_lines(found, max_break_minutes, show_details):
    counts = Counter(a["status"] for a in found)
    lines = ["## Summary", "",
             f"- Attempts: {len(found)} ("
             + ", ".join(f"{counts[status]} {label}" for status, label in STATUS_LABELS.items() if counts[status])
             + ")"]
    submitted = [a for a in found if a["first_accepted"] is not None]
    accepted = sum(a["first_accepted"] for a in submitted)
    lines.append(f"- First submission accepted: {accepted} of {plural(len(submitted), 'attempt')} with a submission"
                 + (f" ({percent(accepted / len(submitted))})" if submitted else ""))
    with_idea = [a for a in found if a["idea_minute"] is not None and a["first_submission_minute"] is not None]
    late = sum(a["submission_to_idea_minutes"] is not None for a in with_idea)
    lines.append(f"- Core idea first written down after the first submission: {late} of "
                 f"{plural(len(with_idea), 'attempt')} with a marked core idea")

    rows = calibration(found)
    with_confidence = sum(note.get("confidence") is not None for a in found for note in a["notes"])
    lines += ["", "### Confidence calibration", "",
              f"{plural(sum(count for _, count, _, _ in rows), 'graded conjecture')}, of "
              f"{plural(with_confidence, 'note')} with a confidence (ungraded notes are left out).", "",
              "| Confidence | Graded | Average confidence | Correct |", "|---|---|---|---|"]
    for label, count, average, correct in rows:
        lines.append(f"| {label} | {count} | {f'{average:.0f}%' if count else '—'} | "
                     f"{percent(correct) if count else '—'} |")

    solved = [a for a in found if a["status"] == "solved"]
    timed = [a for a in solved if in_timing(a, max_break_minutes)]
    unreported = sum(a["spent_minutes"] is None for a in solved)
    lines += ["", "### Timing", "",
              f"Medians, in minutes from the suggestion. Only solves whose time open is within {max_break_minutes}m "
              "of the working time reported with `gitgud done TIME` count, since longer breaks can't be placed "
              "on the timeline.", "",
              f"- Solves counted: {len(timed)} of {len(solved)} (excluded: {unreported} without a reported time, "
              f"{len(solved) - len(timed) - unreported} with longer breaks)", "",
              "| Rating | Solves | " + " | ".join(name for name, _ in TIMING_COLUMNS) + " |",
              "|---" * (len(TIMING_COLUMNS) + 2) + "|"]
    for label, count, cells in timing_rows(timed, show_details):
        lines.append(f"| {label} | {count} | " + " | ".join(cells) + " |")
    return lines


def result_label(a):
    wrong, status = a["wrong_submissions"] or 0, a["status"]
    if status == "solved":
        return "AC on the first submission" if a["first_accepted"] else f"AC, {plural(wrong, 'wrong submission')}"
    if status in ("given_up", "replaced"):
        closed = "Given up" if status == "given_up" else "Skipped"
        return f"{closed}, {plural(wrong, 'wrong submission')}" if a["submissions"] else f"{closed} without submitting"
    if status == "active":
        return "In progress (as of the last sync with Codeforces)"
    if status == "already_solved":
        return "Closed: solved before gitgud suggested it"
    return "Unknown: gitgud's caches no longer have this session"


def time_label(a):
    m = minutes_label
    if a["status"] == "active":
        return f"open for {m(a['open_minutes'])} so far (including breaks)"
    if a["open_minutes"] is None:
        return f"{m(a['spent_minutes'])} reported" if a["spent_minutes"] is not None else "unknown"
    label = f"{m(a['open_minutes'])} open (including breaks)"
    if a["spent_minutes"] is None:
        return label + ", no working time reported"
    return f"{label}, {m(a['spent_minutes'])} reported, about {m(a['away_minutes'])} away"


def attempt_lines(a, show_details, show_topics):
    p = a["problem"]
    rating = f" ({p.get('rating', 'unrated')})" if show_details else ""
    lines = [f"### {problem_name(p)} — {p.get('name', '')}{rating}", ""]
    if "contestId" in p and "index" in p:
        lines.append(f"- Link: {problem_url(p)}")
    lines.append(f"- Suggested: {date_label(a['started_at'])}"
                 + (f" (profile {a['profile']})" if a["profile"] else ""))
    if show_topics:
        lines.append("- Tags: " + (", ".join(p.get("tags", [])) or "none"))
    lines += [f"- Result: {result_label(a)}", f"- Time: {time_label(a)}"]
    if a["felt"]:
        lines.append(f"- Felt: {a['felt']}")
    if a["timeline"]:
        lines += ["", "#### Timeline", "", "| Minute | Confidence | Verdict | Thought |", "|---|---|---|---|"]
        first = True
        for row in a["timeline"]:
            confidence = verdict = "—"
            if row["type"] == "note":
                confidence = f"{row['confidence']}%" if row["confidence"] is not None else "—"
                verdict = {True: "Correct", False: "Incorrect", None: "—"}[row["correct"]]
                thought = row["text"] + (" (core idea)" if row["core"] else "")
            elif row["type"] == "submission":
                verdict = row["verdict"]
                thought = "First submission" if first else "Resubmission"
                if verdict == "AC":
                    thought = "First submission, accepted" if first else "Accepted"
                first = False
            else:
                thought = row["type"].capitalize()
            lines.append(f"| {row['minute']} | {confidence} | {verdict} | {cell(thought)} |")
    m = minutes_label
    after = []
    if a["status"] == "solved" and a["notes"]:
        if a["idea_minute"] is None:
            after.append("- Core idea: not marked.")
        elif a["submission_to_idea_minutes"] is not None:
            after.append(f"- Core idea first recorded at {m(a['idea_minute'])}, "
                         f"{m(a['submission_to_idea_minutes'])} after the first submission.")
        else:
            after.append(f"- Core idea first recorded at {m(a['idea_minute'])}.")
            after.append(f"- Idea to first submission: {m(a['idea_to_submission_minutes'])}.")
    if a["submission_to_ac_minutes"] is not None:
        after.append(f"- First submission to AC: {m(a['submission_to_ac_minutes'])}.")
    if a["lesson"]:
        after.append(f"- Lesson: {a['lesson']}")
    if a["blocker"]:
        after.append(f"- What blocked progress: {a['blocker']}")
    return lines + ([""] + after if after else [])


def print_markdown(found, now, window_days, max_break_minutes, show_details=False, show_topics=False):
    """The `gitgud notes` report: a summary, then every attempt oldest first. Ratings and tags
    only appear with show_details / show_topics (no spoilers)."""
    scope = f"from the last {window_days} days" if window_days else "all time"
    lines = ["# gitgud practice notes", ""]
    if not found:
        lines.append(f"No attempts with notes ({scope}). While you work on a problem, "
                     "write down a thought with `gitgud note \"your idea\" 60`.")
        print("\n".join(lines))
        return
    lines += [f"Exported {date_label(now)}: {plural(len(found), 'attempt')} with notes or a postmortem ({scope}).",
              "",
              "- Minutes count from when gitgud suggested the problem and include breaks.",
              "- \"Reported\" time is the solver's own estimate of how long they worked.",
              "- Confidence (0-100%) was written down with each idea. Verdicts were graded after the attempt; "
              "an ungraded idea (—) isn't necessarily wrong."]
    hidden = [f"`--{flag}` adds {what}" for flag, what, shown in
              (("show-details", "ratings", show_details), ("show-topics", "tags", show_topics)) if not shown]
    if hidden:
        lines.append("- No spoilers: " + "; ".join(hidden) + ".")
    lines += [""] + summary_lines(found, max_break_minutes, show_details) + ["", "## Attempts"]
    for a in found:
        lines += [""] + attempt_lines(a, show_details, show_topics)
    print("\n".join(lines))


def print_csv(found, max_break_minutes, show_details=False, show_topics=False):
    """One row per attempt; the timeline is a JSON list in the "checkpoints" column. Minutes are
    whole minutes since the suggestion (breaks included); an empty cell means unknown."""
    columns = ["session_id", "problem", "name", "url", *(["rating"] if show_details else []),
               *(["tags"] if show_topics else []), "profile", "status", "suggested_at", "minutes_open", "minutes_reported",
               "minutes_away", "felt", "wrong_submissions", "first_submission_accepted", "core_idea_note",
               "core_idea_minute", "first_submission_minute", "ac_minute", "idea_to_first_submission_minutes",
               "idea_after_first_submission", "first_submission_to_ac_minutes", "in_timing_stats",
               "lesson", "blocker", "checkpoints"]

    def value(v):
        return "" if v is None else v

    def flag(v):
        return "" if v is None else str(bool(v)).lower()

    writer = csv.DictWriter(sys.stdout, columns, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for a in found:
        p = a["problem"]
        has_idea = a["idea_minute"] is not None and a["first_submission_minute"] is not None
        writer.writerow({
            "session_id": a["id"], "problem": problem_name(p), "name": p.get("name", ""),
            "url": problem_url(p) if "contestId" in p and "index" in p else "",
            "rating": value(p.get("rating")), "tags": ";".join(p.get("tags", [])),
            "profile": value(a["profile"]), "status": a["status"],
            "suggested_at": datetime.fromtimestamp(a["started_at"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "minutes_open": value(a["open_minutes"]), "minutes_reported": value(a["spent_minutes"]),
            "minutes_away": value(a["away_minutes"]), "felt": value(a["felt"]),
            "wrong_submissions": value(a["wrong_submissions"]), "first_submission_accepted": flag(a["first_accepted"]),
            "core_idea_note": value(a["core_note"]), "core_idea_minute": value(a["idea_minute"]),
            "first_submission_minute": value(a["first_submission_minute"]), "ac_minute": value(a["ac_minute"]),
            "idea_to_first_submission_minutes": value(a["idea_to_submission_minutes"]),
            "idea_after_first_submission": flag(a["submission_to_idea_minutes"] is not None) if has_idea else "",
            "first_submission_to_ac_minutes": value(a["submission_to_ac_minutes"]),
            "in_timing_stats": flag(in_timing(a, max_break_minutes)),
            "lesson": value(a["lesson"]), "blocker": value(a["blocker"]),
            "checkpoints": json.dumps([{k: v for k, v in row.items() if k != "at"} for row in a["timeline"]],
                                      ensure_ascii=False),
        })
