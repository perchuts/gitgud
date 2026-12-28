"""Practice notes: thoughts written while solving, postmortems, and the `gitgud notes` report.

`gitgud note "TEXT" [CONFIDENCE]` adds a note to the active problem without contacting
Codeforces. With --notes, `gitgud done` / `gitgud give-up` end with a short postmortem (in
interactive terminals only) and plain `gitgud` reminds you to take notes. `gitgud notes` shows
everything as a report: laid out for reading in the terminal, as Markdown to keep or to paste
into an LLM conversation, or as CSV.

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

from gitgud_hints import HINT_MARKS, hint_label, of_session, phase_in
from gitgud_render import Span, fields, heading, items, para, table, title
from gitgud_training import DAY, NON_PENALIZED, ValidationError, date_label, duration_label, problem_url, session_label

# With --notes, plain `gitgud` reminds you to take notes once the active problem has been open
# this many minutes without any (`--note-reminder MIN`; 0 = never).
DEFAULT_REMINDER_MINUTES = 15
# Timing statistics only use solves whose time open exceeds the reported working time by at most
# this many minutes (`gitgud notes --max-break MIN`): longer breaks can't be placed on the timeline.
DEFAULT_MAX_BREAK_MINUTES = 5
# The calibration table groups graded conjectures by the confidence written with them.
CONFIDENCE_BUCKETS = (("<50", 0, 49), ("50-69", 50, 69), ("70-89", 70, 89), ("90-100", 90, 100))
# A share of correct ideas among fewer graded ones than this is marked, because luck can still move it a lot: someone who is
# right 80% of the time gets 60% or less from 5 ideas one time in four, and from 20 one time in thirty.
CALIBRATION_MIN = 20
# Where the ideas written on contests are from (the keys of gitgud_contest_notes.rated_notes), as the report names it.
IDEAS_FROM = {"virtual": "virtual contests", "live": "live rounds", "mashup": "mashups", "upsolving": "upsolving"}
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
# Timing statistics: (Markdown header, attempt field, terminal header).
TIMING_COLUMNS = (("Core idea", "idea_minute", "Core idea"), ("First submission", "first_submission_minute", "First sub."),
                  ("AC", "ac_minute", "AC"), ("Idea to first submission", "idea_to_submission_minutes", "Idea to sub."))
# Postmortem hint grades: "h1+ h2!" (see parse_hint_grades).
HINT_GRADE = re.compile(r"h?(\d+)\s*([-+!?])", re.IGNORECASE)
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


def sure_label(confidence):
    """How the confirmation of a new note repeats its confidence, if it has one."""
    return f" ({confidence}% confident)" if confidence is not None else ""


class Notebook:
    """One handle's notes inside the notes file: {"sessions": {session id: entry}}.

    An entry has "problem" and "started_at" (copied from the session, so that it stays readable
    if the caches are deleted), "notes" and the postmortem answers: "core_note" (the number of
    the note that first held the core idea of the solution), "lesson" (after a solve) and
    "blocker" (after a give-up). A note has "text", "confidence" (0-100 or None), "at" (when it
    was written), "elapsed_seconds" (since the suggestion, breaks included) and "correct"
    (True / False, or None = ungraded: an abandoned or unverified idea isn't necessarily wrong).

    Mashup notes live apart, in {"mashups": {local id: [note]}}: a note there has "at", "letter",
    "text", "confidence" (missing in notes from older versions) and, once the user graded it, "correct".
    Its number is its place in that list. Those of virtual contests and live rounds are in "contests":
    see gitgud_contest_notes.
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
        return f"Note {len(entries)} on {letter}{sure_label(confidence)}."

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
        return (f"Note {len(entry['notes'])} on {active['contestId']}{active['index']} "
                f"at {minutes_label(elapsed // 60)}{sure_label(confidence)}.")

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


def ask_grades(notes):
    """{note number: True / False / None} for the numbered `notes` that were just listed, or SKIP."""
    hint = ("e.g. 1- 3+; 2? ungrades note 2; Enter keeps the grades above" if any(note.get("correct") is not None for note in notes)
            else "e.g. 1- 3+, Enter to skip")
    return ask_valid(f"Which conjectures were correct or incorrect? ({hint}) ", lambda raw: parse_grades(raw, len(notes)))


def note_text(args):
    """(text, confidence) from the command line, else asked for, as `gitgud note`, `gitgud mashup note` and
    `gitgud vc note` all do. Says so and returns ("", None) when nothing was written."""
    if args.text is not None:
        return args.text, args.confidence
    try:
        text, confidence = ask_note()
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
            return parse_grades(raw, len(seen))
        except ValueError as error:
            raise ValidationError(str(error)) from error
    print("\nJudge the idea, not the code: one that was right but badly implemented is correct.")
    try:
        grades = ask_grades(seen)
    except (EOFError, KeyboardInterrupt):
        print()
        grades = SKIP
    if grades is SKIP:
        print("Nothing graded.")
        return {}
    return grades


def ungraded(note):
    """An idea with a confidence that the user hasn't called correct or incorrect yet."""
    return note.get("confidence") is not None and note.get("correct") is None


def record_grades(notes, seen, grades, where):
    """Store which ideas were correct on the `notes` of a contest or mashup, in the order of their numbers: `grades` is from
    parse_grades, about those that the user had `seen`. Returns what to print, which names the ideas with a confidence that are
    still ungraded: failed ones are the easiest to leave out, and without them the calibration looks better than it is."""
    if [note["at"] for note in notes[:len(seen)]] != [note["at"] for note in seen]:
        raise ValidationError(f"your notes on {where} changed meanwhile, so nothing was graded. Run it again.")
    for number, correct in grades.items():
        notes[number - 1]["correct"] = correct
    names = {number: f"{number} ({note.get('letter') or note['index']})" for number, note in enumerate(notes, 1)}
    words = {True: "correct", False: "incorrect", None: "ungraded"}
    graded = ", ".join(f"{names[number]} {words[grades[number]]}" for number in sorted(grades))
    left = ", ".join(names[number] for number, note in enumerate(notes, 1) if ungraded(note))
    more = (f"Still ungraded: {left}. Grade the ideas that failed too, or your confidence will look better than it is." if left
            else "`gitgud notes` compares your confidence with how often you were right.")
    return f"Graded on {where}: {graded}.\n{more}"


def parse_hint_grades(raw, hints):
    """{hint id: verdict or None} from "h1+ h2-" (+ helpful, - unhelpful, ! too revealing, ? clears)."""
    if HINT_GRADE.sub("", raw).replace(",", " ").strip():
        raise ValueError("Write hint numbers followed by + (helpful), - (unhelpful), ! (too revealing) or ?, e.g. h1+ h2!.")
    grades = {}
    for number, mark in HINT_GRADE.findall(raw):
        if not 1 <= int(number) <= len(hints):
            raise ValueError(f"There is no hint {number}: the hints are numbered 1 to {len(hints)}.")
        grades[hints[int(number) - 1]["id"]] = HINT_MARKS[mark]
    return grades


def ask_postmortem(session, entry, hints=(), confirm_independent=False):
    """Ask the postmortem questions on a solved or given-up session (`entry`: its notes entry or
    None); returns the answers given, for Notebook.record_postmortem. `hints` are the help recorded
    on it (gitgud_hints): they are listed, and the user may grade them ("hint_grades"), apart from
    the conjectures, whose calibration they never touch. When `confirm_independent` is True (only
    for solved sessions with hint tracking active and zero solving hints), offers one optional
    Enter-to-skip confirmation that the solve was independent.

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
    for number, hint in enumerate(hints, 1):
        verdict = f", {hint['evaluation'].replace('_', ' ')}" if hint.get("evaluation") else ""
        print(f"  h{number}. [{minutes_label((hint.get('elapsed_seconds') or 0) // 60)}, L{hint['level']} "
              f"{hint['category']}, {hint['phase'].replace('_', ' ')}{verdict}] {hint['text']}")
    answers = {}
    try:
        if hints:
            answer = ask_valid("Were the hints helpful? (e.g. h1+ h2!; + helpful, - unhelpful, ! too revealing, "
                               "? clears, Enter to skip) ", lambda raw: parse_hint_grades(raw, hints))
            if answer is not SKIP:
                answers["hint_grades"] = answer
        if solved and notes:
            hint = "number, Enter to skip" if core is None else f"number, Enter keeps {core}, - clears it"
            answer = ask_valid(f"Which note first contained the core idea of your solution? ({hint}) ",
                               lambda raw: None if raw == "-" else parse_note_number(raw, len(notes)))
            if answer is not SKIP:
                answers["core_note"] = answer
        if any(note.get("confidence") is not None for note in notes):
            answer = ask_grades(notes)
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
        if confirm_independent and solved and not any(h.get("phase") == "solving" for h in hints):
            answer = ask_valid("Confirm solved independently without external assistance? (y to confirm, Enter to skip) ",
                               lambda raw: raw.lower() in ("y", "yes") if raw.lower() in ("y", "yes", "n", "no")
                               else (_ for _ in ()).throw(ValueError("Answer y to confirm or press Enter to skip.")))
            if answer is True:
                answers["confirm_independent"] = True
    except (EOFError, KeyboardInterrupt):
        print()
    return answers


# --- Report -----------------------------------------------------------------
# The report counts whole minutes since the suggestion (breaks included), and every interval is
# the difference of two such minute marks, so its numbers always agree with the timeline.

def describe(session_id, entry, session, submissions, now, hints=()):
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
    # Help received sits on the timeline, but apart from the notes: it never enters their calibration.
    timeline += [{"at": h["created_at"], "minute": minute(h["created_at"]), "type": "hint", "id": h["id"],
                  "level": h["level"], "category": h["category"], "phase": phase_in(h, session), "text": h["text"],
                  "evaluation": h.get("evaluation")} for h in hints]
    timeline.sort(key=lambda row: row["at"])  # stable: a note comes before a submission in the same second

    if "ended_at" in session:
        last_at = session["ended_at"]
    else:
        last_at = now if status == "active" else max([started] + [note["at"] for note in notes])
    return {
        "id": session_id, "problem": problem, "status": status, "started_at": started, "last_at": last_at,
        "notes": notes, "hints": list(hints), "timeline": timeline, "core_note": core if core_note else None,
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


def attempts(notebook, tracker, window_days=0, hints=()):
    """Every attempt with notes, postmortem answers or recorded hints, oldest first (see describe). With
    `window_days`, only those that ended (or are still open) within the last `window_days` days."""
    sessions = {s["id"]: s for s in tracker.data["sessions"]}
    by_problem = tracker.submissions_by_problem()
    helped = {}
    for h in hints:  # the caches may no longer have the session, so its hints say what they can about it
        if h["target"]["kind"] == "session":
            helped.setdefault(h["target"]["session_id"], []).append(h)
    helped.update({sid: given for sid, s in sessions.items() if hints and (given := of_session(hints, s, tracker.identify))})
    found = []
    for session_id in dict.fromkeys([*notebook.sessions, *helped]):
        session_hints = helped.get(session_id, [])
        session = sessions.get(session_id)
        entry = notebook.sessions[session_id] if session_id in notebook.sessions else {
            "problem": next((h["target"]["problem"] for h in session_hints if h["target"].get("problem")), None),
            "started_at": min(h["created_at"] - (h.get("elapsed_seconds") or 0) for h in session_hints)}
        if not session and not entry.get("problem"):
            continue  # nothing says what was practiced; `gitgud hint list` still has the hints
        if (not entry.get("notes") and not session_hints
                and not any(entry.get(f) is not None for f in ("core_note", "lesson", "blocker"))):
            continue
        submissions = tracker.session_submissions(session, by_problem) if session else []
        attempt = describe(session_id, entry, session, submissions, tracker.now, session_hints)
        attempt["problem"] = tracker.enrich(attempt["problem"])
        if not window_days or attempt["last_at"] >= tracker.now - window_days * DAY:
            found.append(attempt)
    return sorted(found, key=lambda a: a["started_at"])


def in_timing(attempt, max_break_minutes):
    """Whether a solve counts in the timing statistics: it has a reported working time, and its
    time open exceeds it by at most `max_break_minutes`, so its timeline is close to working
    time. Breaks are never guessed or spread over the timeline."""
    return (attempt["status"] == "solved" and attempt["away_minutes"] is not None
            and attempt["away_minutes"] <= max_break_minutes)


def calibration_row(label, notes):
    """(label, how many are graded, their average confidence, the share correct, how many aren't) of notes with a confidence; the
    averages are None without a graded one."""
    graded = [note for note in notes if note.get("correct") is not None]
    return (label, len(graded), statistics.mean(note["confidence"] for note in graded) if graded else None,
            statistics.mean(note["correct"] for note in graded) if graded else None, len(notes) - len(graded))


def calibration(found):
    """(bucket label, count, average confidence, share correct) per CONFIDENCE_BUCKETS, over the
    graded notes that have a confidence; the averages are None for an empty bucket."""
    rated = [note for a in found for note in a["notes"] if note.get("confidence") is not None]
    return [calibration_row(label, [note for note in rated if low <= note["confidence"] <= high])[:4]
            for label, low, high in CONFIDENCE_BUCKETS]


def contest_calibration(rated):
    """{where: a calibration_row per CONFIDENCE_BUCKETS} over the ideas written on contests, from
    gitgud_contest_notes.rated_notes: apart from practice, and from each other, because the clock and the stakes differ."""
    return {where: [calibration_row(label, [note for note in ideas if low <= note["confidence"] <= high])
                    for label, low, high in CONFIDENCE_BUCKETS] for where, ideas in rated.items()}


def timing_rows(timed, by_rating, terminal=False):
    """(label, solves, cells) rows of medians over the solves in `timed`: one row per rating if
    `by_rating`, then "all". Every cell gives its sample size."""
    groups = []
    if by_rating:
        ratings = sorted({a["problem"].get("rating") for a in timed}, key=lambda r: (r is None, r or 0))
        groups = [(str(r) if r is not None else "unrated", [a for a in timed if a["problem"].get("rating") == r])
                  for r in ratings]
    return [(label, len(group), [median_cell([a[field] for a in group if a[field] is not None], terminal)
                                 for _, field, _ in TIMING_COLUMNS])
            for label, group in groups + [("all", timed)]]


def percent(share):
    return f"{100 * share:.0f}%"


def problem_name(problem):
    return f"{problem.get('contestId', '?')}{problem.get('index', '?')}"


def median_cell(values, terminal):
    """A median with its sample size; the terminal drops the parentheses to keep columns narrow."""
    if not values:
        return "— n=0" if terminal else "— (n=0)"
    median = minutes_label(statistics.median(values))
    return f"{median} n={len(values)}" if terminal else f"{median} (n={len(values)})"


def summary_blocks(found, max_break_minutes, show_details, terminal, in_contests=()):
    counts = Counter(a["status"] for a in found)
    submitted = [a for a in found if a["first_accepted"] is not None]
    accepted = sum(a["first_accepted"] for a in submitted)
    with_idea = [a for a in found if a["idea_minute"] is not None and a["first_submission_minute"] is not None]
    late = sum(a["submission_to_idea_minutes"] is not None for a in with_idea)
    late_key = "Idea after submitting" if terminal else "Core idea first written down after the first submission"
    doc = [heading("Summary"), fields([
        ("Attempts", f"{len(found)} ("
         + ", ".join(f"{counts[status]} {label}" for status, label in STATUS_LABELS.items() if counts[status]) + ")"),
        ("First submission accepted", f"{accepted} of {plural(len(submitted), 'attempt')} with a submission"
         + (f" ({percent(accepted / len(submitted))})" if submitted else "")),
        (late_key, f"{late} of {plural(len(with_idea), 'attempt')} with a marked core idea"),
    ])]

    rows = calibration(found)
    with_confidence = sum(note.get("confidence") is not None for a in found for note in a["notes"])
    doc += [heading("Confidence calibration", 3),
            para(f"{plural(sum(count for _, count, _, _ in rows), 'graded conjecture')}, of "
                 f"{plural(with_confidence, 'note')} with a confidence (ungraded notes are left out).",
                 style="dim" if terminal else None),
            *calibration_table([("Confidence", "<"), ("Graded", ">")], [([label, str(count)], count, average, correct)
                                                                        for label, count, average, correct in rows], terminal),
            *in_contests]

    solved = [a for a in found if a["status"] == "solved"]
    timed = [a for a in solved if in_timing(a, max_break_minutes)]
    unreported = sum(a["spent_minutes"] is None for a in solved)
    names = [short for _, _, short in TIMING_COLUMNS] if terminal else [name for name, _, _ in TIMING_COLUMNS]
    doc += [heading("Timing", 3),
            para([f"Medians, in minutes from the suggestion. Only solves whose time open is within {max_break_minutes}m "
                  "of the working time reported with ", Span("gitgud done TIME", "code"),
                  " count, since longer breaks can't be placed on the timeline."], style="dim" if terminal else None),
            fields([("Solves counted", f"{len(timed)} of {len(solved)} (excluded: {unreported} without a reported time, "
                                       f"{len(solved) - len(timed) - unreported} with longer breaks)")]),
            table([("Rating", "<"), ("Solves", ">")] + [(name, ">") for name in names],
                  [[label, str(count), *cells] for label, count, cells in timing_rows(timed, show_details, terminal)])]
    return doc


def calibration_table(columns, rows, terminal):
    """A calibration as blocks. Each row is (its first cells, under `columns`; then how many ideas are graded, their average
    confidence and the share correct). A share among fewer than CALIBRATION_MIN has a mark, explained below the table."""
    shown, any_few = [], False
    for cells, graded, average, correct in rows:
        few = 0 < graded < CALIBRATION_MIN
        any_few = any_few or few
        shown.append([*cells, *([f"{average:.0f}%", percent(correct) + ("*" if few else "")] if graded else ["—", "—"])])
    doc = [table([*columns, ("Avg. confidence" if terminal else "Average confidence", ">"), ("Correct", ">")], shown)]
    if any_few:
        doc.append(para(f"A percentage with * is from fewer than {CALIBRATION_MIN} graded ideas: too few to trust it yet.",
                        style="dim"))
    return doc


def contest_calibration_blocks(rated, terminal):
    """The calibration of the ideas written on contests, or nothing without one. Ungraded ideas are counted next to the graded
    ones: a failed idea is easy to leave out, and then the confidence looks better than it is."""
    rows = []
    for where, buckets in contest_calibration(rated).items():
        used = [row for row in buckets if row[1] or row[4]]
        for label, count, average, correct, left in [*used, *([calibration_row("all", rated[where])] if len(used) > 1 else [])]:
            rows.append(([IDEAS_FROM[where], label, str(count), str(left)], count, average, correct))
    if not rows:
        return []
    return [heading("Confidence calibration in contests", 3),
            para(["Ideas graded with ", Span("gitgud vc grade", "code"), ", ", Span("gitgud live grade", "code"), " or ",
                  Span("gitgud mashup grade", "code"), ": what counts is the idea, not the verdict. The ungraded ones may be "
                  "those that failed, and then your confidence looks better here than it is."], style="dim" if terminal else None),
            *calibration_table([("Ideas from", "<"), ("Confidence", "<"), ("Graded", ">"), ("Ungraded", ">")], rows, terminal)]


# How an attempt ended: the result's style in the terminal.
RESULT_STYLES = {"solved": "good", "given_up": "bad", "replaced": "dim", "active": "warn", "already_solved": "dim"}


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


def verdict_style(verdict):
    return "good" if verdict == "AC" else ("warn" if verdict == "CE" else "bad")


# The timeline of a mashup, a virtual contest or a live round. note_cells and hint_cells give a row's event, grade and words.

def graded_table(columns, rows):
    """Such a timeline as a table, with a "Graded" column only if the user graded one of its ideas."""
    at = columns.index(("Graded", "<"))
    if any(row[at] for row in rows):
        return table(columns, rows)
    return table(columns[:at] + columns[at + 1:], [row[:at] + row[at + 1:] for row in rows])


def verdict_span(verdict):
    if verdict == "OK":
        style = "good"
    elif verdict in NON_PENALIZED:  # still judging, compilation errors and the like
        style = "warn"
    else:
        style = "bad"
    return Span(verdict_label(verdict), style)


def note_cells(note):
    confidence = note.get("confidence")
    label = "Note" if confidence is None else f"Note ({confidence}%)"
    return Span(label, "note"), graded_cell(note.get("correct")), note["text"]


def graded_cell(correct):
    """What the user judged an idea to be, or "" for one they haven't graded."""
    return "" if correct is None else Span("correct" if correct else "incorrect", "good" if correct else "bad")


def hint_cells(hint):
    """A recorded hint as a timeline row: help received, kept apart from the user's own notes."""
    suffix = "" if hint["phase"] == "solving" else ", " + hint["phase"].replace("_", " ")
    graded = f" [{hint['evaluation'].replace('_', ' ')}]" if hint.get("evaluation") else ""
    return Span(hint_label(hint)[:-1] + suffix + ")", "warn"), "", hint["text"] + graded


def upsolve_cells(info):
    """(how the later work on a problem went, its submissions) from training.later_work, with a "source" in a mashup."""
    if info["solved_at"] is not None:
        status = Span("upsolved" + (f" ({info['source']})" if info.get("source") else ""), "upsolve")
    else:
        status = Span("judging", "warn") if info["pending"] else Span("not yet", "dim")
    return status, str(info["attempts"]) + (f" ({info['failed_attempts']} rejected)" if info["failed_attempts"] else "")


def timeline_table(a, terminal):
    """Markdown keeps one column per kind of fact. The terminal follows `mashup report`: an Event
    column ("Note (60%)" or the verdict), how the note was graded, and the words."""
    markdown_rows, terminal_rows, first = [], [], True
    for row in a["timeline"]:
        confidence = verdict = "—"
        graded = ""
        if row["type"] == "note":
            confidence = f"{row['confidence']}%" if row["confidence"] is not None else "—"
            verdict = {True: "Correct", False: "Incorrect", None: "—"}[row["correct"]]
            thought = words = row["text"] + (" (core idea)" if row["core"] else "")
            event = Span("Note" if row["confidence"] is None else f"Note ({confidence})", "note")
            graded = graded_cell(row["correct"])
        elif row["type"] == "submission":
            verdict = row["verdict"]
            thought = "First submission" if first else "Resubmission"
            if verdict == "AC":
                thought = "First submission, accepted" if first else "Accepted"
            first = False
            event, words = Span(verdict, verdict_style(verdict)), Span(thought.lower(), "dim")
        elif row["type"] == "hint":
            label = hint_label(row) + ("" if row["phase"] == "solving" else f", {row['phase'].replace('_', ' ')}")
            graded_as = (row["evaluation"] or "").replace("_", " ")  # about the help, not a conjecture's verdict
            thought = row["text"] + (f" [{graded_as}]" if graded_as else "")
            words = thought
            thought = f"{label}: {thought}"
            event = Span(label, "warn")
        else:  # how the attempt ended: "gave up" or "skipped"
            thought, words = row["type"].capitalize(), ""
            event = Span(thought, "bad" if row["type"] == "gave up" else "dim")
        markdown_rows.append([str(row["minute"]), confidence, verdict, thought])
        terminal_rows.append([str(row["minute"]), event, graded, words])
    if terminal:
        return table([("Minute", ">"), ("Event", "<"), ("Graded", "<"), ("Thought", "<")], terminal_rows)
    return table([("Minute", "<"), ("Confidence", "<"), ("Verdict", "<"), ("Thought", "<")], markdown_rows)


def attempt_blocks(a, show_details, show_topics, terminal):
    p = a["problem"]
    rating = f" ({p.get('rating', 'unrated')})" if show_details else ""
    facts = []
    if "contestId" in p and "index" in p and not terminal:  # no long URLs on a terminal
        facts.append(("Link", problem_url(p)))
    facts.append(("Suggested", date_label(a["started_at"]) + (f" (profile {a['profile']})" if a["profile"] else "")))
    if show_topics:
        facts.append(("Tags", ", ".join(p.get("tags", [])) or "none"))
    facts += [("Result", Span(result_label(a), RESULT_STYLES.get(a["status"]))), ("Time", time_label(a))]
    if a["felt"]:
        facts.append(("Felt", a["felt"]))
    doc = [heading(f"{problem_name(p)} — {p.get('name', '')}{rating}", 3), fields(facts)]
    if a["timeline"]:
        doc += ([] if terminal else [heading("Timeline", 4)]) + [timeline_table(a, terminal)]
    m = minutes_label
    after = []
    if a["status"] == "solved" and a["notes"]:
        if a["idea_minute"] is None:
            idea = "not marked"
        elif a["submission_to_idea_minutes"] is not None:
            idea = f"first recorded at {m(a['idea_minute'])}, {m(a['submission_to_idea_minutes'])} after the first submission"
        else:
            idea = (f"first recorded at {m(a['idea_minute'])}, "
                    f"{m(a['idea_to_submission_minutes'])} before the first submission")
        after.append(("Core idea", idea))
    if a["submission_to_ac_minutes"] is not None:
        after.append(("First submission to AC", m(a["submission_to_ac_minutes"])))
    if a["lesson"]:
        after.append(("Lesson", a["lesson"]))
    if a["blocker"]:
        after.append(("What blocked progress", a["blocker"]))
    return doc + ([fields(after)] if after else [])


def document(found, now, window_days, max_break_minutes, show_details=False, show_topics=False, terminal=False, rated=None):
    """The `gitgud notes` report as a gitgud_render document: a summary, then every attempt oldest
    first. Ratings and tags only appear with show_details / show_topics (no spoilers). `terminal`
    shortens headers and leaves out links for the terminal layout; Markdown is for pasting. `rated`
    are the ideas written on contests: only their calibration is here, the notes are in the reports."""
    in_contests = contest_calibration_blocks(rated or {}, terminal)
    scope = f"from the last {window_days} days" if window_days else "all time"
    doc = [title("gitgud practice notes")]
    if not found:
        return doc + [para(["No attempts with notes ({}). While you work on a problem, write down a thought with "
                            .format(scope), Span('gitgud note "your idea" 60', "code"), "."])] + in_contests
    explained = ["Minutes count from when gitgud suggested the problem and include breaks.",
                 "\"Reported\" time is the solver's own estimate of how long they worked.",
                 "Confidence (0-100%) was written down with each idea. Verdicts were graded after the attempt; "
                 "an ungraded idea (—) isn't necessarily wrong."]
    hidden = [[Span(f"--{flag}", "code"), f" adds {what}"] for flag, what, shown in
              (("show-details", "ratings", show_details), ("show-topics", "tags", show_topics)) if not shown]
    if hidden:
        explained.append(["No spoilers: ", *hidden[0], *(part for h in hidden[1:] for part in ["; ", *h]), "."])
    kinds = "notes, a postmortem or hints" if any(a["hints"] for a in found) else "notes or a postmortem"
    doc += [para(f"Exported {date_label(now)}: {plural(len(found), 'attempt')} with {kinds} ({scope})."),
            items(explained, style="dim")]
    doc += summary_blocks(found, max_break_minutes, show_details, terminal, in_contests) + [heading("Attempts")]
    for a in found:
        doc += attempt_blocks(a, show_details, show_topics, terminal)
    return doc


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
