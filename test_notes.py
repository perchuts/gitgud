"""Practice notes (gitgud_notes): note times, postmortems, and the Markdown / CSV report."""
import csv
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import gitgud_notes as notes
import gitgud_render as render
from test_training import START, make_problem, make_submission, make_tracker


MINUTE = 60
DAY = 86400


def play(tracker, notebook, problem, picked=START, notes_at=(), submissions_at=(), close_as=None, now=None):
    """One gitgud session through the real Tracker: suggested at `picked`, notes at (seconds
    after the suggestion, text, confidence), solo practice submissions at (seconds, verdict).
    It closes on a synced AC, or as `close_as` at `now`. Returns its session."""
    active = {**problem, "picked_at": picked}
    session = tracker.ensure_session(active)
    for offset, text, confidence in notes_at:
        notebook.add(active, text, confidence, picked + offset)
    tracker.observe([make_submission(f"{problem['index']}-{picked}-{offset}", offset, verdict, problem,
                                     mode="PRACTICE", start=picked) for offset, verdict in submissions_at])
    last = max([0, *(offset for offset, *_ in notes_at), *(offset for offset, _ in submissions_at)])
    tracker.now = now if now is not None else picked + last + MINUTE
    tracker.update_active(active, close_as=close_as)
    return session


def report(notebook, tracker, window_days=0, max_break=notes.DEFAULT_MAX_BREAK_MINUTES, terminal=False, **flags):
    return notes.document(notes.attempts(notebook, tracker, window_days), tracker.now, window_days, max_break,
                          terminal=terminal, **flags)


def markdown(notebook, tracker, **options):
    return render.markdown(report(notebook, tracker, **options)) + "\n"


def terminal(notebook, tracker, width=80, color=False, **options):
    return render.terminal(report(notebook, tracker, terminal=True, **options), width, color)


def csv_rows(notebook, tracker, max_break=notes.DEFAULT_MAX_BREAK_MINUTES, **flags):
    output = io.StringIO()
    with redirect_stdout(output):
        notes.print_csv(notes.attempts(notebook, tracker), max_break, **flags)
    return list(csv.DictReader(io.StringIO(output.getvalue())))


def example(tracker, notebook):
    """The solve from the feature request: notes at 8, 15, 22 and 31 minutes, WA at 43, AC at 52."""
    session = play(tracker, notebook, make_problem("E", ["greedy", "data structures"], rating=2400), notes_at=[
        (8 * MINUTE, "Maybe greedy by increasing deadline", 60),
        (15 * MINUTE, "Found counterexample for n=4", None),
        (22 * MINUTE + 30, "DP works but transition is quadratic", 90),
        (31 * MINUTE, "Can optimize transition using prefix minima", None),
    ], submissions_at=[(43 * MINUTE, "WRONG_ANSWER"), (52 * MINUTE, "OK")])
    tracker.record_report(50 * MINUTE, "hard")
    notebook.record_postmortem(session, {"core_note": 3, "grades": {1: False, 3: True},
                                         "lesson": "Characterize the DP before looking for a greedy."})
    return session


def note(confidence, correct):
    return {"text": "idea", "confidence": confidence, "at": START + MINUTE, "elapsed_seconds": MINUTE,
            "correct": correct}


class NoteTests(unittest.TestCase):
    def test_note_times_are_automatic_and_never_negative(self):
        notebook = notes.Notebook({})
        active = {**make_problem(), "picked_at": START, "session_id": "s1"}
        self.assertEqual(notebook.add(active, "idea", 60, START + 8 * MINUTE + 59),
                         "Note 1 on 100A at 8m (60% confident).")
        notebook.add(active, "the clock went back", None, START - 100)
        self.assertEqual([n["elapsed_seconds"] for n in notebook.sessions["s1"]["notes"]], [539, 0])

    def test_reminder_comes_after_the_threshold_until_the_first_note(self):
        notebook = notes.Notebook({})
        active = {**make_problem(), "picked_at": START, "session_id": "s1"}
        self.assertIsNone(notebook.reminder(active, START + 14 * MINUTE, 15))
        self.assertEqual(notebook.reminder(active, START + 23 * MINUTE, 15),
                         "23 min in. Run `gitgud note` to record your thoughts.")
        self.assertTrue(notebook.reminder(active, START + 65 * MINUTE, 15).startswith("1h 5m in."))
        self.assertIsNone(notebook.reminder(active, START + 23 * MINUTE, 0), "0 disables reminders")
        notebook.add(active, "first thought", None, START + MINUTE)
        self.assertIsNone(notebook.reminder(active, START + 23 * MINUTE, 15))

    def test_confidence_and_grades_parse_or_explain_what_is_wrong(self):
        for raw, expected in (("60", 60), ("60%", 60), ("0", 0), (" 100 ", 100)):
            self.assertEqual(notes.parse_confidence(raw), expected)
        for raw in ("101", "-5", "abc", "6.5", "", "%"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                notes.parse_confidence(raw)
        self.assertEqual(notes.parse_grades("1- 3+", 4), {1: False, 3: True})
        self.assertEqual(notes.parse_grades("1-,3+ 2?", 4), {1: False, 2: None, 3: True})
        for raw in ("1", "x", "5+", "0-", "1 x"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                notes.parse_grades(raw, 4)


class PostmortemTests(unittest.TestCase):
    def ask(self, session, notebook, answers):
        with patch("builtins.input", side_effect=answers) as asked, redirect_stdout(io.StringIO()) as output:
            result = notes.ask_postmortem(session, notebook.sessions.get(session["id"]))
        return result, asked.call_count, output.getvalue()

    def test_enter_keeps_earlier_answers_and_dash_clears_them(self):
        tracker, notebook = make_tracker(), notes.Notebook({})
        session = play(tracker, notebook, make_problem(), notes_at=[(5 * MINUTE, "first idea", 40),
                                                                    (9 * MINUTE, "second idea", 80)],
                       submissions_at=[(20 * MINUTE, "OK")])
        answers, _, output = self.ask(session, notebook, ["2", "1- 2+", "ask about invariants"])
        self.assertIn("Postmortem for 100A (Task A, solved)", output)
        self.assertIn("  1. [5m, 40%] first idea\n  2. [9m, 80%] second idea\n", output)
        self.assertEqual(answers, {"core_note": 2, "grades": {1: False, 2: True}, "lesson": "ask about invariants"})
        self.assertTrue(notebook.record_postmortem(session, answers))

        answers, _, output = self.ask(session, notebook, ["", "", ""])
        self.assertIn("  2. [9m, 80%, correct] second idea (core idea)", output)
        self.assertIn("Earlier answer: ask about invariants", output)
        self.assertEqual(answers, {})
        self.assertFalse(notebook.record_postmortem(session, answers), "skipping changes nothing")

        answers, _, _ = self.ask(session, notebook, ["-", "1?", "-"])
        self.assertTrue(notebook.record_postmortem(session, answers))
        entry = notebook.sessions[session["id"]]
        self.assertNotIn("core_note", entry)
        self.assertNotIn("lesson", entry)
        self.assertEqual([n["correct"] for n in entry["notes"]], [None, True])

    def test_only_the_questions_that_apply_are_asked(self):
        tracker, notebook = make_tracker(), notes.Notebook({})
        quiet = play(tracker, notebook, make_problem("A"), submissions_at=[(10 * MINUTE, "OK")])
        answers, asked, output = self.ask(quiet, notebook, [""])
        self.assertEqual((answers, asked), ({}, 1), "no notes: only the lesson")
        self.assertIn("No notes on this attempt.", output)
        self.assertFalse(notebook.record_postmortem(quiet, answers))
        self.assertNotIn(quiet["id"], notebook.sessions, "skipping everything stores nothing")
        self.assertTrue(notebook.record_postmortem(quiet, {"lesson": "read the constraints"}))
        self.assertEqual(notebook.sessions[quiet["id"]]["lesson"], "read the constraints")

        unsure = play(tracker, notebook, make_problem("B"), START + DAY, notes_at=[(MINUTE, "an observation", None)],
                      submissions_at=[(10 * MINUTE, "OK")])
        answers, asked, _ = self.ask(unsure, notebook, ["7", "1", "x"])
        self.assertEqual((answers, asked), ({"core_note": 1, "lesson": "x"}, 3),
                         "no confidences: no grading; an invalid note number is asked again")

        stuck = play(tracker, notebook, make_problem("C"), START + 2 * DAY, notes_at=[(MINUTE, "maybe flows", 30)],
                     close_as="given_up", now=START + 2 * DAY + 30 * MINUTE)
        answers, asked, _ = self.ask(stuck, notebook, ["1-", "couldn't bound the answer"])
        self.assertEqual(answers, {"grades": {1: False}, "blocker": "couldn't bound the answer"})

    def test_interrupting_keeps_the_answers_given_so_far(self):
        tracker, notebook = make_tracker(), notes.Notebook({})
        session = play(tracker, notebook, make_problem(), notes_at=[(MINUTE, "idea", 50)],
                       submissions_at=[(10 * MINUTE, "OK")])
        for interruption in (KeyboardInterrupt, EOFError):
            with self.subTest(interruption=interruption.__name__):
                answers, _, _ = self.ask(session, notebook, ["1", interruption])
                self.assertEqual(answers, {"core_note": 1})


class ReportTests(unittest.TestCase):
    def test_markdown_shows_the_timeline_and_times_that_agree_with_it(self):
        tracker, notebook = make_tracker(), notes.Notebook({})
        example(tracker, notebook)
        text = markdown(notebook, tracker)
        self.assertIn("| Minute | Confidence | Verdict | Thought |\n|---|---|---|---|\n"
                      "| 8 | 60% | Incorrect | Maybe greedy by increasing deadline |\n"
                      "| 15 | — | — | Found counterexample for n=4 |\n"
                      "| 22 | 90% | Correct | DP works but transition is quadratic (core idea) |\n"
                      "| 31 | — | — | Can optimize transition using prefix minima |\n"
                      "| 43 | — | WA | First submission |\n"
                      "| 52 | — | AC | Accepted |\n", text)
        for line in ("- Result: AC, 1 wrong submission",
                     "- Time: 52m open (including breaks), 50m reported, about 2m away",
                     "- Felt: hard",
                     "- Core idea: first recorded at 22m, 21m before the first submission",  # 43 - 22, as in
                     "- First submission to AC: 9m",                                          # the timeline
                     "- Lesson: Characterize the DP before looking for a greedy.",
                     "- First submission accepted: 0 of 1 attempt with a submission (0%)",
                     "| all | 1 | 22m (n=1) | 43m (n=1) | 52m (n=1) | 21m (n=1) |"):
            self.assertIn(line, text)
        self.assertNotIn("wall clock", text)

    def test_the_terminal_layout_aligns_the_timeline_without_markup_or_links(self):
        tracker, notebook = make_tracker(), notes.Notebook({})
        example(tracker, notebook)
        text = terminal(notebook, tracker, width=72)
        self.assertTrue(all(len(line) <= 72 for line in text.splitlines()), text)
        for markup in ("https://", "|", "**", "`", "# "):
            self.assertNotIn(markup, text)
        for row in ("\n  Minute  Event       Graded     Thought\n",
                    "\n       8  Note (60%)  incorrect  Maybe greedy by increasing deadline\n",
                    "\n      15  Note                   Found counterexample for n=4\n",
                    "\n      43  WA                     first submission\n",
                    "\n  Core idea               first recorded at 22m, 21m before the first\n"
                    "                          submission\n",
                    "\n  Result     AC, 1 wrong submission\n",
                    "\n  Rating  Solves  Core idea  First sub.       AC  Idea to sub.\n"):
            self.assertIn(row, text)
        self.assertNotIn("2400", text)
        colored = terminal(notebook, tracker, width=72, color=True)
        self.assertIn("\x1b[36mNote (60%)\x1b[0m", colored)
        self.assertIn("\x1b[31mincorrect\x1b[0m", colored)
        self.assertIn("\x1b[32mAC, 1 wrong submission\x1b[0m", colored)

    def test_ratings_and_tags_only_with_details_and_topics(self):
        tracker, notebook = make_tracker(), notes.Notebook({})
        example(tracker, notebook)
        text = markdown(notebook, tracker)
        self.assertIn("### 100E — Task E\n", text)
        self.assertNotIn("2400", text)
        self.assertNotIn("Tags:", text)
        self.assertIn("No spoilers: `--show-details` adds ratings; `--show-topics` adds tags.", text)
        detailed = markdown(notebook, tracker, show_details=True, show_topics=True)
        self.assertIn("### 100E — Task E (2400)", detailed)
        self.assertIn("- Tags: greedy, data structures", detailed)
        self.assertIn("| 2400 | 1 | 22m (n=1) |", detailed)
        self.assertNotIn("No spoilers", detailed)

    def test_calibration_buckets_count_only_graded_conjectures(self):
        notebook = notes.Notebook({"sessions": {"s1": {
            "problem": make_problem(), "started_at": START,
            "notes": [note(30, False), note(40, True), note(55, True), note(60, None), note(75, False),
                      note(95, True), note(100, True), note(None, True)],
        }}})
        found = notes.attempts(notebook, make_tracker())
        self.assertEqual(notes.calibration(found), [("<50", 2, 35, .5), ("50-69", 1, 55, 1), ("70-89", 1, 75, 0),
                                                    ("90-100", 2, 97.5, 1)])
        text = markdown(notebook, make_tracker())
        self.assertIn("6 graded conjectures, of 7 notes with a confidence", text)
        self.assertIn("| <50 | 2 | 35% | 50%* |", text)
        self.assertIn("- Result: Unknown: gitgud's caches no longer have this session", text,
                      "notes outlive the caches")

    def test_a_share_over_few_graded_ideas_is_marked_as_too_early(self):
        few, enough = notes.CALIBRATION_MIN - 1, notes.CALIBRATION_MIN
        ideas = [note(80, i % 4 > 0) for i in range(enough)] + [note(80, None)] * 50
        early = [note(95, i > 0) for i in range(few)] + [note(95, None)] * 50
        legend = f"A percentage with * is from fewer than {enough} graded ideas: too few to trust it yet."

        def practice(written):
            return markdown(notes.Notebook({"sessions": {"s1": {"problem": make_problem(), "started_at": START, "notes": written}}}), make_tracker())

        def contests(written):
            return render.markdown(notes.contest_calibration_blocks({"mashup": written}, False))

        for show, rows in ((practice, ("| 70-89 | 20 | 80% | 75% |", "| 90-100 | 19 | 95% | 95%* |")),
                           (contests, ("| mashups | 70-89 | 20 | 50 | 80% | 75% |", "| mashups | 90-100 | 19 | 50 | 95% | 95%* |"))):
            with self.subTest(show.__name__):
                both = show(ideas + early)
                for row in rows:
                    self.assertIn(row, both)
                self.assertEqual(both.count(legend), 1)
                self.assertNotIn("*", show(ideas).replace("**", ""), "ungraded ideas don't count, and empty rows need no mark")
        self.assertIn("| mashups | all | 39 | 100 | 87% | 85% |", contests(ideas + early))

    def test_timing_statistics_leave_out_solves_with_long_or_unknown_breaks(self):
        tracker, notebook = make_tracker(), notes.Notebook({})
        for day, (index, spent) in enumerate((("A", 38), ("B", 20), ("C", None))):
            play(tracker, notebook, make_problem(index), START + day * DAY, notes_at=[(5 * MINUTE, "idea", None)],
                 submissions_at=[(40 * MINUTE, "OK")])
            if spent:
                tracker.record_report(spent * MINUTE)
        text = markdown(notebook, tracker)
        self.assertIn("- Solves counted: 1 of 3 (excluded: 1 without a reported time, 1 with longer breaks)", text)
        self.assertIn("| all | 1 | — (n=0) | 40m (n=1) | 40m (n=1) | — (n=0) |", text)
        self.assertIn("- Time: 40m open (including breaks), 20m reported, about 20m away", text)
        self.assertIn("- Time: 40m open (including breaks), no working time reported", text)
        self.assertEqual(text.count("\n### 100"), 3, "every attempt stays in the detailed report")
        self.assertIn("- Solves counted: 2 of 3", markdown(notebook, tracker, max_break=20))
        self.assertEqual([row["in_timing_stats"] for row in csv_rows(notebook, tracker)], ["true", "false", "false"])

    def test_a_core_idea_written_after_a_wrong_submission_gives_no_negative_times(self):
        tracker, notebook = make_tracker(), notes.Notebook({})
        session = play(tracker, notebook, make_problem(), notes_at=[(5 * MINUTE, "brute force", 50),
                                                                    (30 * MINUTE, "the real idea", 80)],
                       submissions_at=[(20 * MINUTE, "WRONG_ANSWER"), (40 * MINUTE, "OK")])
        tracker.record_report(40 * MINUTE)
        notebook.record_postmortem(session, {"core_note": 2})
        [attempt] = notes.attempts(notebook, tracker)
        self.assertEqual((attempt["idea_to_submission_minutes"], attempt["submission_to_idea_minutes"]), (None, 10))
        text = markdown(notebook, tracker)
        self.assertIn("- Core idea: first recorded at 30m, 10m after the first submission", text)
        self.assertNotIn("Idea to first submission:", text)
        self.assertIn("- Core idea first written down after the first submission: 1 of 1 attempt", text)
        self.assertIn("| all | 1 | 30m (n=1) | 20m (n=1) | 40m (n=1) | — (n=0) |", text)
        [row] = csv_rows(notebook, tracker)
        self.assertEqual((row["idea_after_first_submission"], row["idea_to_first_submission_minutes"],
                          row["core_idea_minute"], row["first_submission_to_ac_minutes"]), ("true", "", "30", "20"))
        self.assertNotIn("-", "".join(v for k, v in row.items() if k.endswith(("minute", "minutes"))))

    def test_given_up_and_skipped_attempts_show_how_they_ended(self):
        tracker, notebook = make_tracker(), notes.Notebook({})
        given_up = play(tracker, notebook, make_problem("A"), notes_at=[(10 * MINUTE, "stuck on the bound", 70)],
                        submissions_at=[(30 * MINUTE, "TIME_LIMIT_EXCEEDED")], close_as="given_up",
                        now=START + 50 * MINUTE)
        notebook.record_postmortem(given_up, {"blocker": "no idea how to bound the answer", "grades": {1: False}})
        play(tracker, notebook, make_problem("B"), START + DAY, notes_at=[(MINUTE, "looks like geometry", None)],
             close_as="replaced", now=START + DAY + 5 * MINUTE)
        text = markdown(notebook, tracker)
        for line in ("- Attempts: 2 (1 given up, 1 skipped)", "- Result: Given up, 1 wrong submission",
                     "| 30 | — | TLE | First submission |", "| 50 | — | — | Gave up |",
                     "- What blocked progress: no idea how to bound the answer",
                     "- Result: Skipped without submitting", "| 5 | — | — | Skipped |",
                     "| 70-89 | 1 | 70% | 0%* |", "- Solves counted: 0 of 0"):
            self.assertIn(line, text)

    def test_days_keep_attempts_that_ended_recently_or_are_still_open(self):
        tracker, notebook = make_tracker(), notes.Notebook({})
        play(tracker, notebook, make_problem("A"), notes_at=[(MINUTE, "old idea", None)],
             submissions_at=[(10 * MINUTE, "OK")])
        play(tracker, notebook, make_problem("B"), START + 3 * DAY, notes_at=[(MINUTE, "new idea", None)])
        self.assertEqual([a["status"] for a in notes.attempts(notebook, tracker)], ["solved", "active"])
        self.assertEqual([a["problem"]["index"] for a in notes.attempts(notebook, tracker, 1)], ["B"])
        text = markdown(notebook, tracker, window_days=1)
        self.assertIn("1 attempt with notes or a postmortem (from the last 1 days)", text)
        self.assertIn("- Result: In progress", text)
        self.assertIn("No attempts with notes", markdown(notes.Notebook({}), tracker))

    def test_csv_has_one_row_per_attempt_and_the_timeline_as_json(self):
        tracker, notebook = make_tracker(), notes.Notebook({})
        example(tracker, notebook)
        play(tracker, notebook, make_problem("B"), START + DAY, notes_at=[(MINUTE, 'a "quoted", | odd note', None)])
        rows = csv_rows(notebook, tracker)
        self.assertEqual(len(rows), 2)
        self.assertNotIn("rating", rows[0])
        self.assertNotIn("tags", rows[0])
        self.assertEqual({k: rows[0][k] for k in ("problem", "status", "minutes_open", "minutes_reported",
                                                   "minutes_away", "felt", "wrong_submissions",
                                                   "first_submission_accepted", "core_idea_note", "core_idea_minute",
                                                   "first_submission_minute", "ac_minute",
                                                   "idea_to_first_submission_minutes", "idea_after_first_submission",
                                                   "first_submission_to_ac_minutes")},
                         {"problem": "100E", "status": "solved", "minutes_open": "52", "minutes_reported": "50",
                          "minutes_away": "2", "felt": "hard", "wrong_submissions": "1",
                          "first_submission_accepted": "false", "core_idea_note": "3", "core_idea_minute": "22",
                          "first_submission_minute": "43", "ac_minute": "52", "idea_to_first_submission_minutes": "21",
                          "idea_after_first_submission": "false", "first_submission_to_ac_minutes": "9"})
        checkpoints = json.loads(rows[0]["checkpoints"])
        self.assertEqual(checkpoints[0], {"minute": 8, "type": "note", "text": "Maybe greedy by increasing deadline",
                                          "confidence": 60, "correct": False, "core": False})
        self.assertEqual([(c["type"], c.get("verdict")) for c in checkpoints[-2:]],
                         [("submission", "WA"), ("submission", "AC")])
        self.assertEqual(json.loads(rows[1]["checkpoints"])[0]["text"], 'a "quoted", | odd note')
        detailed = csv_rows(notebook, tracker, show_details=True, show_topics=True)
        self.assertEqual((detailed[0]["rating"], detailed[0]["tags"]), ("2400", "greedy;data structures"))


if __name__ == "__main__":
    unittest.main()
