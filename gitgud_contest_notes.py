"""Notes on a virtual contest or a live round, written while it runs or while upsolving it: `gitgud vc` / `gitgud live` start,
note, status, notes, grade, finish and move. Also what the reports and the digest show of a participation besides its
result: those notes next to the submissions and, apart, the work after the end.

They are written offline, when nobody can tell yet which participation they belong to or when that began: `start` may run
some minutes before or after the Codeforces clock, and a virtual contest can be played more than once. So the notes file
has only what is certain: a *context* (the kind of contest, its ID, and when `start` ran by the local clock) with notes at
absolute times. Which participation a note belongs to is worked out from those times whenever it is shown (`groups`) and
never stored, so syncing again can't duplicate a note, lose it, or settle a wrong guess.

Matching is conservative: a note that fits no known participation, lies between two, or may be from a try without submissions
(which Codeforces doesn't show) keeps its local times and is shown apart. Notes, grades and upsolves are evidence only: the
score, the performance, --smart and what counts as seen never read them.
"""

import copy
from collections import Counter, namedtuple
from uuid import uuid4

from gitgud_hints import for_problem
from gitgud_notes import (clean, graded_cell, hint_cells, minutes_label, note_cells, plural, sure_label, upsolve_cells,
                          verdict_label, verdict_span)
from gitgud_render import Span, fields, heading, para, table, title
from gitgud_training import DAY, NotFoundError, ValidationError, duration_label, later_work, local_label
from gitgud_virtual import KINDS, RESULT_STYLES, clock, participations, saved_reports

# Without `finish`, a context closes by itself after this long: by then a note is more likely about another contest.
CONTEXT_SECONDS = DAY
# A virtual contest that a context doesn't overlap can still be the one it is about if it is less than this away: `finish` or
# `start` was typed a little off. Any further, the notes may be on another participation, unseen because nothing was submitted.
# The same goes for each note: one from this long before the start was for another try, however late `finish` was typed.
MATCH_SECONDS = 3600

Window = namedtuple("Window", "start end")  # of a participation or of a context: [start, end)


class ContestNotes:
    """One handle's notes on contests of one kind (a key of KINDS), inside the notes file: {"contests": [context]}.

    A context has "id", "kind", "contest_id", "started_at" (when `start` ran), "finished_at" (None until `finish`) and "notes",
    each with "at", "index", "text" and "confidence" (0-100 or None). Two fields can be missing: "correct" on a note (True / False
    once the user graded the idea, whatever the verdict was) and "upsolving" on a context (True if a note on a contest already
    played made it, not `start`: see for_note). Methods that change something return what to print."""

    def __init__(self, notebook, kind):
        self.notebook, self.kind, self.command = notebook, kind, KINDS[kind]["command"]
        self.saved = notebook.data.setdefault("contests", [])

    def label(self, contest_id):
        return f"{self.kind} contest {contest_id}"

    def about(self, context):
        return (f"{self.label(context['contest_id'])} (since {local_label(context['started_at'])}, "
                f"{plural(len(context['notes']), 'note')})")

    def contexts(self, contest_id=None):
        """The contexts of this kind, or those on one contest, oldest first."""
        return sorted((c for c in self.saved if c["kind"] == self.kind and contest_id in (None, c["contest_id"])),
                      key=lambda c: c["started_at"])

    def noted(self, contest_id=None):
        return [c for c in self.contexts(contest_id) if c["notes"]]

    def latest(self, contest_id=None):
        return next(reversed(self.contexts(contest_id)), None)

    def numbered(self, contest_id):
        """The contexts on a contest (copies), with a "number" on each note: from 1, in the order they were written. Every view
        and `grade` use these."""
        contexts = copy.deepcopy(self.contexts(contest_id))
        for number, note in enumerate(in_order(contexts), 1):
            note["number"] = number
        return contexts

    def without_report(self, tracker, contest_id=None):
        """The latest context with notes, for a digest of a contest (None: the latest one) that has no saved report. Notes older
        than the last synced participation, on another contest, aren't about the latest one, and neither are new ones from
        upsolving an old contest: then there is None."""
        newest = next((c for c in reversed(self.noted(contest_id)) if contest_id or not c.get("upsolving")), None)
        last = next(iter(participations(tracker, self.kind, contest_id)), None)
        if newest and last and newest["contest_id"] != last[0] and newest["started_at"] < last[1]:
            return None
        return newest

    def noted_starts(self, tracker, contest_id):
        """When the participations in a contest that have notes started, by the Codeforces clock."""
        found = groups(self.contexts(contest_id), list(played(tracker, self.kind, contest_id)))
        return [group["started_at"] for group in found if group["official"]]

    def current(self, now):
        """The context that takes notes now, or None."""
        return next((c for c in reversed(self.contexts())
                     if c["finished_at"] is None and now - c["started_at"] < CONTEXT_SECONDS), None)

    def require(self, now):
        """The context that takes notes now. A note never goes anywhere by guesswork: without one, say how to open it."""
        context = self.current(now)
        if context is None:
            raise NotFoundError(f"you aren't taking notes on a {self.kind} contest. Run `{self.command} start CONTEST_ID` "
                                f"first.{self.last_closed()}")
        return context

    def for_note(self, contest_id, index, now, load_tracker):
        """The context a new note goes to: the open one, or the latest on the contest that the user named, finished or not. Only
        by its name does a finished one take notes, so one meant for a contest without `start` never lands in the last one.

        A contest played without any notes takes them too, in a closed context that `add` saves. But something synced has to say
        that it was played: 1C typed for C1 must not become a note on contest 1."""
        if contest_id is None:
            return self.require(now)
        context = self.latest(contest_id)
        if context is None:
            tracker = load_tracker()
            if not self.knows(tracker, contest_id):
                other = next((c for c in (ContestNotes(self.notebook, kind) for kind in KINDS) if c.knows(tracker, contest_id)), None)
                raise NotFoundError(f"nothing here says that you played {self.label(contest_id)}. " + (
                    f"It was a {other.kind} contest for you: `{other.command} note {contest_id} {index}`." if other else
                    f"Run `{self.command} start {contest_id}` first or, if you did play it, `{self.command} {contest_id}`, which syncs it."))
            context = {**self.new(contest_id, now), "finished_at": now, "upsolving": True}
        return context

    def knows(self, tracker, contest_id):
        """Whether the user has notes on this contest, or something synced says that they entered it."""
        return bool(self.contexts(contest_id) or participations(tracker, self.kind, contest_id)
                    or any(report["contestId"] == contest_id for report in saved_reports(tracker.data, self.kind)))

    def new(self, contest_id, now):
        return {"id": uuid4().hex, "kind": self.kind, "contest_id": contest_id, "started_at": now, "finished_at": None, "notes": []}

    def last_closed(self):
        """A sentence on the latest context, for when none is open ("" if there never was one)."""
        context = self.latest()
        if context is None:
            return ""
        closed = (f"finished {local_label(context['finished_at'])}" if context["finished_at"] is not None else
                  f"started {local_label(context['started_at'])} and never finished, so they closed by themselves after a day")
        return (f" Your last notes were on {context['contest_id']}: {closed}. `{self.command} note {context['contest_id']} PROBLEM` "
                "still adds to them.")

    def start(self, contest_id, now):
        """Open a context. On the contest that already has the open one this changes nothing, and an open context on another
        contest is never replaced: the error says how to close it, or how to correct a mistyped ID."""
        context = self.current(now)
        if context is None:
            forgotten, before = self.latest(), self.latest(contest_id)
            self.saved.append(self.new(contest_id, now))
            lines = [f"Taking notes on {self.label(contest_id)} since {local_label(now)}. Nothing was started or registered "
                     "on Codeforces.",
                     f"`{self.command} note A` adds a note and `{self.command} finish` closes them."]
            if before:
                lines.append(f"This counts as playing it again, apart from your notes since {local_label(before['started_at'])}. "
                             f"To upsolve it you don't need `start`: `{self.command} note {contest_id} PROBLEM` adds to those.")
            if forgotten and forgotten["finished_at"] is None and forgotten["notes"]:
                lines.append(f"The ones on {self.about(forgotten)} had closed by themselves; "
                             f"`{self.command} notes {forgotten['contest_id']}` still shows them.")
            return "\n".join(lines)
        if context["contest_id"] == contest_id:
            return (f"Already taking notes on {self.about(context)}. If you are playing it once more, run "
                    f"`{self.command} finish` first.")
        raise ValidationError(
            f"you are still taking notes on {self.about(context)}. Run `{self.command} finish` to close them (nothing is "
            f"deleted), then `{self.command} start {contest_id}` again. If {context['contest_id']} was a typo, "
            f"`{self.command} move {context['contest_id']} {contest_id}` corrects it.")

    def add(self, context, index, text, confidence, now):
        """Add a note to `context`, which was read before the user typed the text. It goes where they meant it even if another
        terminal finished that context meanwhile, or the file doesn't have it. The time is since `start` (see `groups`), or for a
        context that was already closed, when it began: the user should see which notes they added to."""
        saved = next((c for c in self.saved if c["id"] == context["id"]), None)
        if saved is None:
            self.saved.append(saved := context)
        saved["notes"].append({"at": now, "index": index, "text": clean(text), "confidence": confidence})
        number = len(in_order(self.contexts(saved["contest_id"])))  # as in `notes`, for `grade`
        added = f"Note {number} on {saved['contest_id']}{index}"
        if now < open_time(context).end:
            return f"{added} at {minutes_label(max(0, now - saved['started_at']) // 60)}{sure_label(confidence)}."
        since = "" if saved.get("upsolving") else f", added to your notes since {local_label(saved['started_at'])}"
        return f"{added}{sure_label(confidence)}{since}."

    def to_grade(self, contest_id, now):
        """(the contest whose notes `grade` is about, those notes in the order of their numbers)."""
        if contest_id is None:
            contest_id = (self.current(now) or self.latest() or self.require(now))["contest_id"]
        ordered = in_order(self.contexts(contest_id))
        if not ordered:
            raise NotFoundError(f"you have no notes on {self.label(contest_id)}.")
        return contest_id, ordered

    def grade(self, contest_id, seen, grades):
        """Record which ideas were correct: {number: True / False / None} from notes.parse_grades, among the notes the user had
        `seen`. The answer names the ideas with a confidence that are still ungraded: failed ones are the easiest to leave out,
        and without them the calibration looks better than it is."""
        ordered = in_order(self.contexts(contest_id))
        if [note["at"] for note in ordered[:len(seen)]] != [note["at"] for note in seen]:
            raise ValidationError(f"your notes on {self.label(contest_id)} changed meanwhile, so nothing was graded. Run it again.")
        for number, correct in grades.items():
            ordered[number - 1]["correct"] = correct
        words = {True: "correct", False: "incorrect", None: "ungraded"}
        graded = ", ".join(f"{number} ({ordered[number - 1]['index']}) {words[grades[number]]}" for number in sorted(grades))
        left = ", ".join(f"{number} ({note['index']})" for number, note in enumerate(ordered, 1) if ungraded(note))
        more = (f"Still ungraded: {left}. Grade the ideas that failed too, or your confidence will look better than it is." if left
                else "`gitgud notes` compares your confidence with how often you were right.")
        return f"Graded on {self.label(contest_id)}: {graded}.\n{more}"

    def finish(self, now):
        context = self.require(now)
        context["finished_at"] = now
        contest_id = context["contest_id"]
        lines = [f"Closed your notes on {self.label(contest_id)}: {plural(len(context['notes']), 'note')} saved.",
                 f"`{self.command} {contest_id}` syncs with Codeforces and shows the full report, and "
                 f"`{self.command} note {contest_id} PROBLEM` still adds a note."]
        if any(map(ungraded, context["notes"])):
            lines.append(f"`{self.command} grade {contest_id}` records which ideas were correct, once you know, to check your "
                         "confidence.")
        return "\n".join(lines)

    def move(self, contest_id, kind, new_id, now):
        """File the latest context on a contest under another contest or kind: the way back from a mistyped ID, or from `vc` in
        a live round. Only the user can tell that it was a mistake, so gitgud never does this by itself."""
        context, target = self.latest(contest_id), ContestNotes(self.notebook, kind)
        if context is None:
            raise NotFoundError(f"you have no notes on {self.label(contest_id)}.")
        there = target.current(now)
        if context is self.current(now) and there is not None and there is not context:
            raise ValidationError(f"you are also taking notes on {target.about(there)}. Run `{target.command} finish` first.")
        context.update(kind=kind, contest_id=new_id)
        return f"Moved your notes from {self.label(contest_id)} to {target.about(context)}."

    def status_document(self, tracker):
        """`gitgud vc status`. The local start is always there; next to it, Codeforces' own once something synced has it."""
        now, context = tracker.now, self.current(tracker.now)
        if context is None:
            return [para([f"You aren't taking notes on a {self.kind} contest. ", Span(f"{self.command} start CONTEST_ID", "code"),
                          f" opens them.{self.last_closed()}"])]
        started, contest_id = context["started_at"], context["contest_id"]
        official = next(reversed(nearby(context, self.contexts(contest_id), list(played(tracker, self.kind, contest_id)))), None)
        if official is None:
            codeforces = "start not synced yet, so its clock may differ"
        elif now < official.start:
            codeforces = f"starts {local_label(official.start)}, in {clock(official.start - now)}"
        else:
            over = now >= official.end
            codeforces = (f"started {local_label(official.start)}, "
                          + (f"over for {clock(now - official.end)}" if over else f"{clock(now - official.start)} elapsed"))
        counts = Counter(note["index"] for note in context["notes"])
        by_problem = ", ".join(f"{index} {counts[index]}" for index in sorted(counts, key=lambda i: (i[0], int(i[1:] or 0))))
        return [title(f"Taking notes on {self.label(contest_id)}"), fields([
            ("Local start", [local_label(started), " (when you ran ", Span(f"{self.command} start", "code"), ")"]),
            ("Elapsed", f"{clock(now - started)} since then"), ("Codeforces", codeforces),
            ("Notes", str(counts.total()) + (f" ({by_problem})" if counts else ""))])]

    def notes_document(self, tracker, contest_id=None, index=None):
        """`gitgud vc notes`: those of the open context (else the latest), or all on one contest; `index`: only on that problem."""
        if contest_id is None:
            chosen = [self.current(tracker.now) or self.latest() or self.require(tracker.now)]
            contest_id = chosen[0]["contest_id"]
        else:
            chosen = self.contexts(contest_id)
            if not chosen:
                raise NotFoundError(f"you have no notes on {self.label(contest_id)}.")
        doc = [title(f"Notes on {self.label(contest_id)}")]
        ids = {c["id"] for c in chosen}
        wanted = [{**c, "notes": [n for n in c["notes"] if c["id"] in ids and index in (None, n["index"])]}
                  for c in self.numbered(contest_id)]
        for group in groups(wanted, list(played(tracker, self.kind, contest_id))):
            events, after = split([note_event(n) for n in group["notes"]], group)
            doc.append(para(timing_label(group), style="dim"))
            if events:
                doc.append(event_table(events, "Elapsed", "elapsed_seconds", listed=True))
            if after:
                doc += [heading("After the contest", 3), event_table(after, "Since end", "since_end_seconds", listed=True)]
        if len(doc) == 1:
            doc.append(para(f"No notes{f' on {index}' if index else ''} yet."))
        if any(c not in chosen for c in self.noted(contest_id)):
            doc.append(para(["There are more, from another time you took notes on it: ",
                             Span(f"{self.command} notes {contest_id}", "code"), "."], style="dim"))
        return doc


# --- Which participation a note belongs to ----------------------------------------

def open_time(context):
    """When a context took notes. One that is still open can meet its participation until it closes by itself."""
    closes = context["started_at"] + CONTEXT_SECONDS
    return Window(context["started_at"], closes if context["finished_at"] is None else min(closes, context["finished_at"]))


def played(tracker, kind, contest_id):
    """{Window: submissions} of every participation in a contest that is known without asking Codeforces, oldest first: those with
    a saved report or synced submissions.

    A live round has a single one, which starts at once for everybody: at the time in the contest list, submissions or not. A
    report saved before Codeforces delayed the round has the old time, so it only counts when the list lacks the round."""
    reports = [r for r in saved_reports(tracker.data, kind) if r["contestId"] == contest_id]
    submissions = {start: found for _, start, _, found in participations(tracker, kind, contest_id)}
    contest = tracker.contests.get(contest_id, {})
    duration, scheduled = contest.get("durationSeconds"), contest.get("startTimeSeconds")
    starts = list(submissions)
    if kind == "live" and duration and scheduled:
        reports, starts = [r for r in reports if r["started_at"] == scheduled], [scheduled]
    durations = {r["started_at"]: r["duration_seconds"] for r in reports}
    for start in starts:
        durations.setdefault(start, duration)
    return {Window(start, start + durations[start]): submissions.get(start, []) for start in sorted(durations)}


def overlap(a, b):
    return a.start < b.end and b.start < a.end


def nearby(context, contexts, windows):
    """The participations a context can be about, given all the `contexts` on its contest. A live round is played only once; of a
    virtual contest, those the context overlaps, else those less than MATCH_SECONDS away. The latter only if no other context
    overlaps them: `finish` and `start` are how the user says that they are playing it again. A context for upsolving is about
    the last time they had played it by then, however long ago."""
    if context["kind"] == "live":
        return windows
    if context.get("upsolving"):
        return [w for w in windows if w.start <= context["started_at"]][-1:]
    time = open_time(context)
    return ([w for w in windows if overlap(time, w)]
            or [w for w in windows if w.start - time.end < MATCH_SECONDS and time.start - w.end < MATCH_SECONDS
                and not any(overlap(open_time(c), w) for c in contexts)])


def place(at, context, near, windows):
    """(the participation of a note, "before" / "during" / "after" it), or (None, None) when that can't be told. During one it is
    certain. Outside, only those `near` its context count, and between two of them the note could be about either; so it could if
    the contest was played again since, before a note added to a finished context. A note MATCH_SECONDS away or more needs a
    context that was already open during the participation, as when upsolving that night, or one for upsolving."""
    inside = next((w for w in windows if w.start <= at < w.end), None)
    if inside:
        return inside, "during"
    earlier, later = [w for w in near if w.end <= at], [w for w in near if at < w.start]
    if bool(earlier) == bool(later) or (earlier and earlier[-1] != [w for w in windows if w.end <= at][-1]):
        return None, None
    window, phase, away = (earlier[-1], "after", at - earlier[-1].end) if earlier else (later[0], "before", later[0].start - at)
    followed = phase == "after" and (context["started_at"] < window.end or context.get("upsolving"))
    return (window, phase) if context["kind"] == "live" or followed or away < MATCH_SECONDS else (None, None)


def placed(contexts, windows):
    """(context, note, its participation, its phase) for every note of `contexts`, which are all those on one contest."""
    for context in contexts:
        near = nearby(context, contexts, windows)
        for note in context["notes"]:
            yield context, note, *place(note["at"], context, near, windows)


def groups(contexts, windows):
    """The notes of `contexts` by participation (see placed), oldest first. A group has "official" (its start is Codeforces'),
    "started_at", "ends_at" and "notes" with their "phase" (see place). Several contexts can share a participation. The notes
    that can't be placed stay in a group of their context, with its local start and no end or phase."""
    found = {}
    for context, note, window, phase in placed(contexts, windows):
        group = found.setdefault(window or context["id"], {
            "official": window is not None, "started_at": window.start if window else context["started_at"],
            "ends_at": window.end if window else None, "notes": []})
        group["notes"].append({**note, "phase": phase})
    for group in found.values():
        group["notes"].sort(key=lambda note: note["at"])
    return sorted(found.values(), key=lambda group: group["started_at"])


def in_order(contexts):
    return sorted((note for context in contexts for note in context["notes"]), key=lambda note: note["at"])


def ungraded(note):
    """An idea with a confidence that the user hasn't called correct or incorrect yet."""
    return note["confidence"] is not None and note.get("correct") is None


# --- What the reports and the digest show -------------------------------------------

def note_event(note, **more):
    return {"at": note["at"], "index": note["index"], "type": "note", "phase": note["phase"], "text": note["text"],
            "confidence": note.get("confidence"), "correct": note.get("correct"),
            **({"number": note["number"]} if "number" in note else {}), **more}


def submission_event(submission, index, phase):
    return {"at": submission["creationTimeSeconds"], "index": index, "type": "submission", "phase": phase,
            "verdict": verdict_label(submission.get("verdict")), "raw_verdict": submission.get("verdict"),
            "submission_id": submission.get("id")}


def hint_event(hint, index):
    """Its "phase" is the hint's own (solving / upsolve / post_solve), as in every other timeline with hints."""
    return {"at": hint["created_at"], "index": index, "type": "hint",
            **{field: hint.get(field) for field in ("id", "level", "category", "phase", "text", "evaluation")}}


def split(events, group):
    """(the events before and during a participation, those after its end), each in order and with the time it has there."""
    ordered = sorted(events, key=lambda event: event["at"])  # stable: a submission stays before a note of the same second
    end = float("inf") if group["ends_at"] is None else group["ends_at"]
    return ([{**e, "elapsed_seconds": e["at"] - group["started_at"]} for e in ordered if e["at"] < end],
            [{**e, "since_end_seconds": e["at"] - end} for e in ordered if e["at"] >= end])


def evidence(notebook, tracker, kind, contest_id, report=None, help=()):
    """One participation as plain data, for the reports (see `blocks`) and the digest: the user's notes next to its submissions
    and, apart, what came after the end. That is later notes, practice on the problems it left unsolved up to the first AC, and
    `help`, the hints recorded on any of them (gitgud_hints), without which an upsolve would look like the user's own work.

    `report` is the saved one; a live round has only one participation, even if Codeforces changed its start after that. Without
    a report, it is the latest participation with notes, and nobody knows which problems are left.

    Only what was recorded, with its time: when an idea came or a problem was dropped is for the reader to judge."""
    known = played(tracker, kind, contest_id)
    found = groups(ContestNotes(notebook, kind).numbered(contest_id), list(known))
    if report is None:
        group = found[-1]
    else:
        window = next(w for w in known if kind == "live" or w.start == report["started_at"])
        group = next((g for g in found if g["official"] and g["started_at"] == window.start),
                     {"official": True, "started_at": window.start, "ends_at": window.end, "notes": []})
    start, end = group["started_at"], group["ends_at"]
    submissions = known.get(Window(start, end), []) if group["official"] else []
    events = [submission_event(s, s["problem"]["index"], "during") for s in sorted(submissions, key=lambda s: s.get("id", 0))]
    events += [note_event(n) for n in group["notes"]]
    problems = []
    if report is not None:
        # The next time the user entered this contest, later work is about that one.
        until = min((w.start for other in KINDS for w in played(tracker, other, contest_id) if w.start >= end), default=float("inf"))
        by_problem = tracker.submissions_by_problem()
        for p in report["problems"]:
            index, identity, upsolve = p["problem"]["index"], tracker.identify(p["problem"]), None
            if p["status"] != "solved":
                upsolve, kept = later_work([s for s in by_problem.get(identity, ()) if s["author"].get("participantType") == "PRACTICE"
                                            and end <= s["creationTimeSeconds"] < until])
                upsolve = {**upsolve, "since_end_seconds": upsolve["solved_at"] and upsolve["solved_at"] - end} if kept else None
                events += [submission_event(s, index, "after") for s in kept]
            for session_id, entry in notebook.sessions.items():  # `gitgud start` on a problem that was left
                if entry.get("problem") and tracker.identify(entry["problem"]) == identity:
                    events += [note_event({**n, "index": index, "phase": "after"}, session_id=session_id)
                               for n in entry["notes"] if end <= n["at"] < until]
            events += [hint_event(h, index) for h in for_problem(help, p["problem"], tracker.identify)
                       if start <= h["created_at"] < until]
            problems.append({**p, "upsolve": upsolve,
                             "note_count": sum(e["type"] == "note" and e["index"] == index for e in events)})
    during, after = split(events, group)
    return {"problems": problems, "note_timing": {"source": "official" if group["official"] else "local", "started_at": start},
            "contest_timeline": during, "upsolve_timeline": after,
            "unassigned_notes": [{**event, "local_started_at": g["started_at"]} for g in found if not g["official"] and g is not group
                                 for event in split([note_event(n) for n in g["notes"]], g)[0]]}


def rated_notes(notebook, tracker, days=0):
    """{where: the notes there that have a confidence, graded or not} for notes.contest_calibration. "virtual" and "live" are
    ideas under the clock; those after the end are apart, as "upsolving". `days`: only from the last ones."""
    found = {**{kind: [] for kind in KINDS}, "upsolving": []}
    since = tracker.now - days * DAY if days else 0
    for kind in KINDS:
        mine = ContestNotes(notebook, kind)
        for contest_id in {c["contest_id"] for c in mine.noted()}:
            for context, note, window, phase in placed(mine.contexts(contest_id), list(played(tracker, kind, contest_id))):
                if note["confidence"] is not None and note["at"] >= since:
                    # Without a participation to compare it with, a note is from later if it was added to a closed context.
                    later = phase == "after" if window else note["at"] >= open_time(context).end
                    found["upsolving" if later else kind].append(note)
    return {where: rated for where, rated in found.items() if rated}


def signed_clock(seconds):
    """h:mm:ss from the start, as in the report; negative before it."""
    return ("-" if seconds < 0 else "") + clock(abs(seconds))


def later_label(seconds):
    """Upsolves can come days later: h:mm:ss within a day, then days and hours."""
    return clock(seconds) if seconds < DAY else duration_label(seconds)


def timing_label(group):
    if group["official"]:
        return f"Elapsed since the Codeforces start, {local_label(group['started_at'])}."
    return f"Elapsed since your local start, {local_label(group['started_at'])}: no synced participation matches these notes yet."


def event_table(events, header, field, listed=False):
    """Timeline events, with the time in `field` under `header`. `listed`: with the number and the local time of each note."""
    graded = any(event.get("correct") is not None for event in events)
    label = later_label if field == "since_end_seconds" else signed_clock

    def cells(event):
        if event["type"] == "submission":
            what, text = verdict_span(event["raw_verdict"]), ""
        else:
            what, text = (note_cells if event["type"] == "note" else hint_cells)(event)
        return [event["index"], what, *([graded_cell(event.get("correct"))] if graded else []), text]

    return table([*([("#", ">"), ("Time", "<")] if listed else []), (header, ">"), ("Problem", "<"), ("Event", "<"),
                  *([("Graded", "<")] if graded else []), ("Note", "<")],
                 [[*([str(e["number"]), local_label(e["at"])] if listed else []), label(e[field]), *cells(e)] for e in events])


def blocks(contest, kind, contest_id):
    """What a contest report adds to the result, from evidence(): nothing if there is nothing but the submissions, so that a
    report without notes and later work stays as it was."""
    doc, timing = [], contest["note_timing"]
    if any(event["type"] != "submission" for event in contest["contest_timeline"]):
        doc.append(heading("Timeline"))
        if timing["source"] == "local":
            doc.append(para(timing_label({"official": False, **timing}), style="dim"))
        doc.append(event_table(contest["contest_timeline"], "Elapsed", "elapsed_seconds"))
    if contest["upsolve_timeline"]:
        doc.append(heading("After the contest"))
        worked = [p for p in contest["problems"] if p["upsolve"]]
        if worked:
            rows = []
            for p in worked:
                status, tries = upsolve_cells(p["upsolve"])
                since = p["upsolve"]["since_end_seconds"]
                rows.append([p["problem"]["index"], Span(p["status"], RESULT_STYLES.get(p["status"])), status,
                             "—" if since is None else later_label(since), tries])
            doc += [para("The result above doesn't change.", style="dim"),
                    table([("Problem", "<"), ("In the contest", "<"), ("Upsolve", "<"), ("Since end", ">"), ("Submissions", "<")], rows)]
        doc.append(event_table(contest["upsolve_timeline"], "Since end", "since_end_seconds"))
    if contest["unassigned_notes"]:
        more = plural(len(contest["unassigned_notes"]), "more note")
        doc.append(para([Span(f"{more} on this contest can't be tied to a participation: ", "warn"),
                         Span(f"{KINDS[kind]['command']} notes {contest_id}", "code"), Span(".", "warn")]))
    return doc
