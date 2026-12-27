"""Notes on virtual contests and live rounds (gitgud_contest_notes): writing them offline, which participation they belong to, and
what the reports and the digest show. The commands run at chosen times, on temporary files and a Codeforces of fixtures."""
import copy
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import gitgud
import gitgud_mashup as mashup
import gitgud_training as training
from test_training import START, make_problem, make_standings, make_submission

MINUTE, HOUR, DAY = 60, 3600, 86400
ROUND = 200              # a live round that starts at START; 100 is the older contest of make_standings
KINDS = (("vc", "virtual", 100), ("live", "live", ROUND))


class ContestNotesCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.notes_path, self.user_path = self.root / "data" / "notes.json", self.root / "cache" / "solved_cache.json"
        self.now, self.submissions, self.down, self.round_start = START, [], False, START
        for name, value in (("CONFIG_FILE", self.root / "config"), ("NOTES_FILE", self.notes_path), ("USER_CACHE", self.user_path),
                            ("CATALOG_CACHE", self.root / "cache" / "catalog_cache.json")):
            self.patch(gitgud, name, str(value))
        self.patch(gitgud, "now_ts", side_effect=lambda: self.now)
        self.api = self.patch(gitgud, "get_json", side_effect=self.answer)

    def patch(self, *args, **options):
        patcher = patch.object(*args, **options)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def answer(self, method, params=None, verbose=False):
        """Codeforces: two contests, `self.submissions`, and 40 opponents rated 2000 whose results confirm the scoring."""
        if self.down:
            raise RuntimeError("Codeforces doesn't answer")
        standings, changes = make_standings()
        rounds = {100: standings["contest"], ROUND: {**standings["contest"], "id": ROUND, "name": "Codeforces Round 200", "startTimeSeconds": self.round_start}}
        if method == "user.status":
            newest_first = sorted(self.submissions, key=lambda s: -s["creationTimeSeconds"])
            return copy.deepcopy(newest_first[params["from"] - 1:params["from"] - 1 + params["count"]])
        if method == "contest.standings":
            problems = [{**p, "contestId": params["contestId"]} for p in standings["problems"]]
            return {**standings, "contest": rounds[params["contestId"]], "problems": problems}
        return {"contest.list": list(rounds.values()), "contest.ratingChanges": changes, "user.rating": [],
                "problemset.problems": {"problems": [make_problem(i, contest_id=c) for c in rounds for i in "ABC"], "problemStatistics": []}}[method]

    def without_standings(self, method, params=None, verbose=False):
        """Codeforces giving the submissions but not the results, so that no report can be made."""
        if method == "contest.standings":
            raise RuntimeError("Codeforces doesn't answer")
        return self.answer(method, params, verbose)

    def submit(self, at, index, verdict="OK", kind="vc", start=START):
        contest_id, mode = (100, "VIRTUAL") if kind == "vc" else (ROUND, "CONTESTANT")
        self.submissions.append({**make_submission(len(self.submissions) + 1, at, verdict, make_problem(index, contest_id=contest_id), mode, start),
                                 "contestId": contest_id, "passedTestCount": 3})

    def gitgud(self, at, *args, code=0, typed=(), handle="tester"):
        """What a command prints when it runs `at` seconds after START (its error, if it should exit with `code`). `typed`: the
        answers to its questions, or what to do instead."""
        self.now, output, self.errors, found = START + at, io.StringIO(), io.StringIO(), 0
        with redirect_stdout(output), redirect_stderr(self.errors), \
                patch("builtins.input", side_effect=typed or AssertionError("it asked something")) as self.asked:
            try:
                gitgud.main([*args, "--handle", handle, "--no-progress"])
            except SystemExit as error:  # Python itself prints a text and exits with 1
                found = error.code if isinstance(error.code, int) else print(error.code, file=self.errors) or 1
        self.assertEqual(found, code, output.getvalue() + self.errors.getvalue())
        return output.getvalue() if code == 0 else self.errors.getvalue()

    def digest(self, at, *args):
        return json.loads(self.gitgud(at, "digest", *args, "--format", "json"))

    def saved(self, handle="tester"):
        return json.loads(self.notes_path.read_text(encoding="utf-8"))[handle]["contests"]

    def files(self):
        return {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob("*") if p.is_file() and not p.name.endswith(".lock")}


def rows(text, heading):
    """The cells of the Markdown table under a heading of a report."""
    section = text.split(f"## {heading}\n")[1].split("\n#")[0]
    return [[cell.strip() for cell in line[1:-1].split("|")] for line in section.splitlines() if line.startswith("|")][2:]


class WritingTests(ContestNotesCase):
    def test_the_whole_workflow_is_offline_for_both_kinds(self):
        for command, kind, contest_id in KINDS:
            with self.subTest(command):
                self.assertIn(f"Taking notes on {kind} contest {contest_id} since {training.local_label(START)}. Nothing was started or registered",
                              self.gitgud(0, command, "start", str(contest_id)))
                self.assertEqual(self.gitgud(4 * MINUTE, command, "note", "a", "greedy?"), f"Note 1 on {contest_id}A at 4m.\n")
                self.assertEqual(self.gitgud(9 * MINUTE, command, "note", "A", "proved it", "85"), f"Note 2 on {contest_id}A at 9m (85% confident).\n")
                self.gitgud(65 * MINUTE, command, "note", "d2", "never opened before")
                status = self.gitgud(70 * MINUTE, command, "status")
                for part in (f"Taking notes on {kind} contest {contest_id}", f"Local start: {training.local_label(START)} (when you ran `gitgud {command} start`)",
                             "Elapsed: 1:10:00", "Codeforces: start not synced yet, so its clock may differ", "Notes: 3 (A 2, D2 1)"):
                    self.assertIn(part, status)
                shown = self.gitgud(70 * MINUTE, command, "notes")
                self.assertIn("Elapsed since your local start", shown)
                at = [training.local_label(START + minutes * MINUTE) for minutes in (4, 9, 65)]
                self.assertEqual(rows("## all\n" + shown, "all"), [[at[0], "0:04:00", "A", "Note", "greedy?"], [at[1], "0:09:00", "A", "Note (85%)", "proved it"],
                                                                   [at[2], "1:05:00", "D2", "Note", "never opened before"]])
                only = self.gitgud(70 * MINUTE, command, "notes", "A")
                self.assertIn("greedy?", only)
                self.assertNotIn("never opened", only)
                self.assertIn("No notes on B yet.", self.gitgud(70 * MINUTE, command, "notes", "b"))
                closed = self.gitgud(121 * MINUTE, command, "finish")
                self.assertIn("3 notes saved", closed)
                self.assertIn(f"`gitgud {command} {contest_id}`", closed)
                self.assertEqual(self.gitgud(130 * MINUTE, command, "notes"), shown)
                self.assertEqual(self.gitgud(130 * MINUTE, command, "notes", str(contest_id)), shown)
                self.assertIn(f"Your last notes were on {contest_id}: finished", self.gitgud(130 * MINUTE, command, "status"))
        self.api.assert_not_called()
        self.assertEqual(list(self.files()), ["data/notes.json"])
        first = self.saved()[0]
        self.assertEqual((first["kind"], first["contest_id"], first["started_at"], first["finished_at"]), ("virtual", 100, START, START + 121 * MINUTE))
        self.assertEqual(first["notes"][1], {"at": START + 9 * MINUTE, "index": "A", "text": "proved it", "confidence": 85})

    def test_without_a_text_it_asks_like_the_other_notes(self):
        self.gitgud(0, "vc", "start", "100")
        self.assertEqual(self.gitgud(60, "vc", "note", "C1", typed=["  stuck on   parity ", "140", "40%"]), "'140' is not a confidence: give a whole number "
                         "from 0 to 100\nNote 1 on 100C1 at 1m (40% confident).\n")
        self.assertEqual([call.args[0] for call in self.asked.call_args_list][:2],
                         ["Current idea or obstacle? ", "Confidence this idea is correct? (0-100, Enter to skip) "])
        self.assertEqual(self.gitgud(120, "vc", "note", "C1", typed=["no idea", ""]), "Note 2 on 100C1 at 2m.\n")
        before = self.files()
        for typed in ([""], ["   "], KeyboardInterrupt, EOFError):
            with self.subTest(typed):
                self.assertIn("Nothing recorded.", self.gitgud(180, "vc", "note", "C1", typed=typed))
        self.assertIn("Nothing recorded.", self.gitgud(180, "vc", "note", "C1", typed=["half a note", KeyboardInterrupt]))
        self.assertEqual(self.files(), before)
        self.assertEqual([(n["text"], n["confidence"]) for n in self.saved()[0]["notes"]], [("stuck on parity", 40), ("no idea", None)])

    def test_problems_and_confidences_are_checked(self):
        self.gitgud(0, "vc", "start", "100")
        for index, confidence in (("A", "0"), ("b", "100"), ("C1", "7%"), ("d2", "50"), ("e3", "99"), ("F10", "1")):
            self.gitgud(60, "vc", "note", index, "x", confidence)
        self.assertEqual([(n["index"], n["confidence"]) for n in self.saved()[0]["notes"]], [("A", 0), ("B", 100), ("C1", 7), ("D2", 50), ("E3", 99), ("F10", 1)])
        self.assertIn("Notes: 6 (A 1, B 1, C1 1, D2 1, E3 1, F10 1)", self.gitgud(60, "vc", "status"))
        before = self.files()
        for wrong in ("100C", "1C", "", "C123", "AB", "C-1", "é", "Ç", "C 1"):
            with self.subTest(index=wrong):
                self.assertIn("isn't a problem of the contest", self.gitgud(60, "vc", "note", wrong, "x", code=2))
                self.gitgud(60, "vc", "notes", wrong, code=2)
        for wrong in ("101", "-1", "50.5", "sure", ""):
            with self.subTest(confidence=wrong):
                self.assertIn("is not a confidence", self.gitgud(60, "vc", "note", "A", "x", wrong, code=2))
        self.assertIn("put the note in quotes, e.g. gitgud vc note B", self.gitgud(60, "vc", "note", "b", "idea", "found", "85", code=2))
        self.assertIn("gitgud vc note 100 B", self.gitgud(60, "vc", "note", "100", "b", "idea", "found", "85", code=2))
        self.assertIn("the note is empty", self.gitgud(60, "vc", "note", "A", " ", code=2))
        self.assertIn("usage: gitgud vc note [CONTEST_ID] PROBLEM", self.gitgud(60, "vc", "note", code=2))
        for wrong in (["start"], ["start", "x"], ["start", "0"], ["start", "1", "2"], ["finish", "1"], ["note", "100"], ["note", "0", "A", "x"], ["note", "100", "100", "x"], ["status", "A"], ["notes", "A", "B"], ["move", "1"], ["stop"], ["100", "A"]):
            with self.subTest(wrong):
                self.gitgud(60, "vc", *wrong, code=2)
        self.assertEqual(self.files(), before)

    def test_a_note_needs_a_context_and_nothing_replaces_an_open_one(self):
        for args in (["note", "A", "x"], ["note", "A"], ["finish"]):  # asks for no text that it couldn't save
            with self.subTest(args):
                self.assertIn("Run `gitgud vc start CONTEST_ID` first.", self.gitgud(0, "vc", *args, code=3))
        self.assertIn("`gitgud vc start CONTEST_ID` opens them", self.gitgud(0, "vc", "status"))
        self.assertEqual(self.files(), {})
        self.gitgud(0, "vc", "start", "100")
        self.gitgud(60, "vc", "note", "A", "x")
        before = self.files()
        self.assertIn(f"Already taking notes on virtual contest 100 (since {training.local_label(START)}, 1 note)", self.gitgud(120, "vc", "start", "100"))
        refused = self.gitgud(180, "vc", "start", "101", code=2)
        for command in ("`gitgud vc finish`", "`gitgud vc start 101`", "`gitgud vc move 100 101`"):
            self.assertIn(command, refused)
        self.assertEqual(self.files(), before)
        self.gitgud(240, "vc", "finish")
        self.assertIn("Your last notes were on 100", self.gitgud(300, "vc", "note", "A", "y", code=3))
        self.gitgud(300, "vc", "start", "101")
        self.assertEqual([(c["contest_id"], len(c["notes"])) for c in self.saved()], [(100, 1), (101, 0)])

    def test_a_finished_contest_takes_notes_by_its_id(self):
        self.gitgud(0, "vc", "start", "100")
        self.gitgud(60, "vc", "note", "A", "x")
        self.assertIn("`gitgud vc note 100 PROBLEM` still adds a note", self.gitgud(2 * HOUR, "vc", "finish"))
        self.assertIn("`gitgud vc note 100 PROBLEM` still adds to them", self.gitgud(3 * HOUR, "vc", "note", "A", "y", code=3))
        since = f"added to your notes since {training.local_label(START)}.\n"
        self.assertEqual(self.gitgud(3 * HOUR, "vc", "note", "100", "a", "y", "70"), f"Note 2 on 100A (70% confident), {since}")
        self.assertEqual(self.gitgud(5 * DAY, "vc", "note", "100", "B", typed=["asked for", ""]), f"Note 1 on 100B, {since}")
        self.gitgud(5 * DAY, "vc", "start", "101")            # another open contest neither takes nor blocks them
        self.gitgud(5 * DAY + 60, "vc", "note", "100", "C", "z")
        self.assertEqual(self.gitgud(5 * DAY + 60, "vc", "note", "101", "C", "w"), "Note 1 on 101C at 1m.\n", "naming the open one changes nothing")
        self.assertEqual([(c["contest_id"], c["finished_at"], [n["text"] for n in c["notes"]]) for c in self.saved()],
                         [(100, START + 2 * HOUR, ["x", "y", "asked for", "z"]), (101, None, ["w"])])
        before = self.files()
        for args in (["vc", "note", "102", "A", "x"], ["vc", "note", "102", "A"], ["live", "note", "100", "A", "x"]):
            self.assertIn(f"Run `gitgud {args[0]} start {args[2]}` first.", self.gitgud(5 * DAY, *args, code=3))
        self.assertEqual(self.files(), before)
        self.gitgud(5 * DAY + 90, "vc", "finish")
        self.assertIn(f"playing it again, apart from your notes since {training.local_label(START)}", self.gitgud(5 * DAY + 90, "vc", "start", "100"))

    def test_handles_and_kinds_have_their_own_contexts(self):
        self.gitgud(0, "vc", "start", "100")
        self.gitgud(0, "live", "start", "100")
        self.gitgud(0, "vc", "start", "101", handle="Other")
        self.gitgud(60, "vc", "note", "A", "virtual")
        self.gitgud(60, "live", "note", "A", "live")
        self.gitgud(60, "vc", "note", "A", "of another", handle="other")
        for text, command, handle in (("virtual", "vc", "tester"), ("live", "live", "TESTER"), ("of another", "vc", "other")):
            found = rows("## all\n" + self.gitgud(90, command, "notes", handle=handle), "all")
            self.assertEqual([row[-1] for row in found], [text])
        self.gitgud(120, "vc", "finish")
        self.assertIn("Taking notes on live contest 100", self.gitgud(120, "live", "status"))
        self.gitgud(120, "vc", "note", "A", "x", code=3)
        self.gitgud(120, "vc", "note", "A", "x", handle="other")

    def test_a_forgotten_context_stops_taking_notes_after_a_day(self):
        self.gitgud(0, "vc", "start", "100")
        self.gitgud(60, "vc", "note", "A", "from yesterday")
        self.gitgud(DAY - 1, "vc", "note", "A", "next morning")
        before = self.files()
        self.assertIn("closed by themselves after a day", self.gitgud(DAY, "vc", "note", "A", "x", code=3))
        self.assertIn("from yesterday", self.gitgud(DAY, "vc", "notes"))
        self.assertEqual(self.files(), before)
        self.assertIn("`gitgud vc notes 100` still shows them", self.gitgud(DAY, "vc", "start", "101"))
        self.assertIn("from yesterday", self.gitgud(DAY, "vc", "notes", "100"))
        self.assertIn("No notes yet.", self.gitgud(DAY, "vc", "notes"))

    def test_a_note_goes_where_it_was_meant_whatever_another_terminal_does(self):
        self.gitgud(0, "vc", "start", "100")

        def meanwhile(question):
            """While one terminal waits for the text, another one finishes this contest and starts the next."""
            if "Confidence" in question:
                return "50"
            self.gitgud(60, "vc", "finish")
            self.gitgud(60, "vc", "start", "101")
            return "typed for 100"

        self.assertEqual(self.gitgud(60, "vc", "note", "A", typed=meanwhile), "Note 1 on 100A at 1m (50% confident).\n")
        self.assertEqual([(c["contest_id"], len(c["notes"])) for c in self.saved()], [(100, 1), (101, 0)])

    def test_notes_survive_separate_and_simultaneous_processes(self):
        env = {"HOME": str(self.root), "PATH": os.environ.get("PATH", ""), "XDG_CONFIG_HOME": str(self.root / "c"), "XDG_DATA_HOME": str(self.root / "d"),
               "XDG_CACHE_HOME": str(self.root / "k"), "HTTPS_PROXY": "http://127.0.0.1:9", "PYTHONDONTWRITEBYTECODE": "1"}

        def start(*args):
            return subprocess.Popen([sys.executable, gitgud.__file__, *args, "--handle", "tester"], env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def finish(process):
            output, errors = process.communicate(timeout=60)
            self.assertEqual((process.returncode, errors), (0, ""))
            return output

        finish(start("vc", "start", "2229"))
        for process in [start("vc", "note", index, f"on {index}", "85") for index in ("A", "B", "C1", "D")]:
            finish(process)
        shown = finish(start("vc", "notes"))
        self.assertEqual(sorted(row[2:] for row in rows("## all\n" + shown, "all")), [[i, "Note (85%)", f"on {i}"] for i in ("A", "B", "C1", "D")])
        self.assertEqual([p.name for p in (self.root / "d" / "gitgud").iterdir() if not p.name.endswith(".lock")], ["notes.json"])
        self.assertFalse((self.root / "k").exists(), "taking notes needs no cache")

    def test_a_mistaken_contest_or_kind_can_be_corrected(self):
        self.gitgud(0, "vc", "start", "101")
        self.gitgud(60, "vc", "note", "A", "x")
        self.assertIn("Moved your notes from virtual contest 101 to virtual contest 100", self.gitgud(90, "vc", "move", "101", "100"))
        self.assertEqual(self.gitgud(120, "vc", "note", "A", "y"), "Note 2 on 100A at 2m.\n")
        self.gitgud(150, "live", "start", "300")
        self.assertIn("`gitgud live finish`", self.gitgud(180, "vc", "move", "100", "live", code=2))
        self.gitgud(180, "live", "finish")
        self.gitgud(180, "vc", "move", "100", "live")
        self.assertEqual(self.gitgud(210, "live", "note", "A", "z"), "Note 3 on 100A at 3m.\n")
        self.gitgud(210, "vc", "move", "100", "101", code=3)
        self.gitgud(210, "vc", "notes", "100", code=3)

    def test_older_notebooks_and_the_other_notes_stay_as_they_were(self):
        record = {"manifest": {"v": 1, "id": "1" * 16, "name": "gitgud " + "1" * 16, "durationMinutes": 105,
                               "problems": [{"letter": "A", "contestId": 100, "index": "A"}, {"letter": "B", "contestId": 100, "index": "B"}]},
                  "created_at": START - DAY, "preset": "duo", "seed": 1, "parameters": {}, "handles": ["tester"], "contest_id": None,
                  "originals": {"A": make_problem("A"), "B": make_problem("B")}, "reports": {}}
        history = mashup.History(self.root / "data" / "mashups.json")
        history.records = [record]
        history.save()
        active = {**make_problem("C"), "picked_at": START - 600, "session_id": "s1"}
        training.save_json(self.user_path, {"tester": {"active": active, "suggestions": [], "training": {
            "submissions": {}, "sessions": [{"id": "s1", "problem": make_problem("C"), "started_at": START - 600, "status": "active"}]}}})
        old = {"tester": {"sessions": {"s0": {"notes": [{"at": START - DAY, "text": "old", "confidence": 60}]}}, "mashups": {"1" * 16: [
            {"at": START - DAY, "letter": "A", "text": "older version"}]}}}
        training.save_json(self.notes_path, old)
        before = self.files()
        self.assertIn("aren't taking notes", self.gitgud(0, "vc", "status"))
        self.gitgud(0, "vc", "notes", code=3)
        self.assertEqual(self.files(), before, "looking writes nothing")
        self.gitgud(0, "vc", "start", "100")
        self.gitgud(60, "vc", "note", "B", "of the contest")
        self.assertEqual({k: v for k, v in self.files().items() if "notes" not in k}, {k: v for k, v in before.items() if "notes" not in k})
        self.assertIn("Note 1 on 100C at", self.gitgud(120, "note", "of the active problem", "70"))
        self.assertIn("Note 1 on B (30% confident).\nMashup " + "1" * 16, self.gitgud(120, "mashup", "note", "B", "of the mashup", "30"))
        saved = json.loads(self.notes_path.read_text(encoding="utf-8"))["tester"]
        self.assertEqual([n["text"] for n in saved["contests"][0]["notes"]], ["of the contest"])
        self.assertEqual([n["text"] for n in saved["mashups"]["1" * 16]], ["older version", "of the mashup"])
        self.assertEqual({k: [n["text"] for n in v["notes"]] for k, v in saved["sessions"].items()}, {"s0": ["old"], "s1": ["of the active problem"]})
        self.assertNotIn("of the contest", self.gitgud(180, "notes") + self.gitgud(180, "mashup", "list"))

    def test_a_damaged_notes_file_is_never_overwritten(self):
        self.notes_path.parent.mkdir(parents=True)
        self.notes_path.write_text("{", encoding="utf-8")
        for args in (["start", "100"], ["note", "A", "x"], ["status"], ["notes"], ["finish"]):
            self.assertIn("notes.json", self.gitgud(0, "vc", *args, code=1))
        self.submit(600, "A")
        self.assertIn("Solved 1/3", self.gitgud(HOUR, "vc", "100"))
        self.assertIn("The report is shown without your notes.", self.errors.getvalue())
        self.assertEqual(self.notes_path.read_text(encoding="utf-8"), "{")

    def test_a_notes_file_that_cannot_be_opened_costs_no_report(self):
        self.notes_path.mkdir(parents=True)                   # as without permission to read it, but also for root
        self.submit(600, "A")
        for command, contest_id in (("vc", "100"), ("live", str(ROUND))):
            self.gitgud(HOUR, command, contest_id)
            self.assertIn("The report is shown without your notes.", self.errors.getvalue())
        self.assertIn("Solved 1/3", self.gitgud(HOUR, "vc", "100"))
        self.assertEqual(len(json.loads(self.user_path.read_text(encoding="utf-8"))["tester"]["training"]["submissions"]), 1, "what was synced is saved")


class PlayedCase(ContestNotesCase):
    def play(self, kind="vc", contest_id="100", start=0):
        """The example of the request, with `start` run three minutes early."""
        self.gitgud(start - 180, kind, "start", contest_id)
        for at, *note in ((-120, "A", "read them all"), (252, "a", "implementation ready", "95"), (585, "B", "first observation"),
                          (1100, "B", "solution found", "80"), (1862, "C", "investigating a recurrence"), (2935, "C", "stuck, switching to D")):
            self.gitgud(start + at, kind, "note", *note)
        for at, index, verdict in ((451, "A", "OK"), (1451, "B", "WRONG_ANSWER"), (1662, "B", "OK")):
            self.submit(at, index, verdict, kind, START + start)

    TIMELINE = [["-0:02:00", "A", "Note", "read them all"], ["0:04:12", "A", "Note (95%)", "implementation ready"], ["0:07:31", "A", "AC", ""],
                ["0:09:45", "B", "Note", "first observation"], ["0:18:20", "B", "Note (80%)", "solution found"], ["0:24:11", "B", "WA", ""],
                ["0:27:42", "B", "AC", ""], ["0:31:02", "C", "Note", "investigating a recurrence"], ["0:48:55", "C", "Note", "stuck, switching to D"]]


class ReportTests(PlayedCase):
    def test_the_timeline_joins_notes_and_submissions_on_the_official_clock(self):
        for command, _, contest_id in KINDS:
            with self.subTest(command):
                self.play(command, str(contest_id))
                self.gitgud(2 * HOUR + 300, command, "note", "C", "it was parity", "100")
                shown = self.gitgud(3 * HOUR, command, str(contest_id))
                self.assertEqual(rows(shown, "Timeline"), self.TIMELINE)
                self.assertEqual(rows(shown, "After the contest"), [["0:05:00", "C", "Note (100%)", "it was parity"]])
                self.assertNotIn("can't be tied", shown)
                saved = self.files()["data/notes.json"]
                self.assertEqual(self.gitgud(3 * HOUR, command, str(contest_id)), shown, "syncing again changes nothing")
                self.gitgud(4 * HOUR, command, "finish")
                self.assertEqual(self.gitgud(3 * HOUR, command, str(contest_id)), shown, "finish is optional")
                self.assertNotEqual(self.files()["data/notes.json"], saved)
                terminal = self.gitgud(3 * HOUR, command, str(contest_id), "--format", "terminal")
                self.assertRegex(terminal, r"\n +0:04:12 +A +Note \(95%\) +implementation ready\n +0:07:31 +A +AC\n")
                self.assertIn("Elapsed since the Codeforces start", self.gitgud(4 * HOUR, command, "notes"))

    def test_notes_change_no_result_and_a_report_without_them_stays_clean(self):
        def results():
            shown = [self.gitgud(3 * HOUR, *args) for args in (["vc", "100", "--show-details", "--show-topics"], ["vc", "--list"], ["stats"], ["topics"])]
            return shown, json.loads(self.user_path.read_text(encoding="utf-8"))

        self.submissions.append({**make_submission(1, -DAY, "WRONG_ANSWER", make_problem("C"), "PRACTICE"), "contestId": 100, "passedTestCount": 2})
        self.play()
        (report, *others), cache = results()
        user, tracker = cache["tester"], gitgud.offline_tracker("tester")
        (saved,) = user["training"]["virtual_reports"].values()
        self.assertTrue(saved["performance"] and saved["prior_exposure"], "there is something to change")
        notebook = json.loads(self.notes_path.read_text(encoding="utf-8"))["tester"]
        self.assertEqual(mashup.exposure(user, tracker, [], notebook), mashup.exposure(user, tracker, [], {}))
        shutil.rmtree(self.root / "data")
        shutil.rmtree(self.root / "cache")
        (without, *same), plain = results()
        self.assertEqual((others, cache), (same, plain))
        self.assertNotIn("Timeline", without)
        self.assertEqual(report.split("\n## Timeline")[0].rstrip(), without.rstrip(), "the notes only add a section at the end")

    def test_a_start_typed_early_or_late_finds_its_participation(self):
        for early in (-50 * MINUTE, -3 * MINUTE, 0, 7 * MINUTE, 110 * MINUTE):
            with self.subTest(early):
                shutil.rmtree(self.root / "data", ignore_errors=True)
                self.submissions.clear()
                self.submit(600, "A")
                self.gitgud(early, "vc", "start", "100")
                self.gitgud(115 * MINUTE, "vc", "note", "B", "x")
                self.assertEqual(rows(self.gitgud(3 * HOUR, "vc", "100"), "Timeline"), [["0:10:00", "A", "AC", ""], ["1:55:00", "B", "Note", "x"]])

    def test_a_context_just_before_or_after_a_contest_without_another_one_is_about_it(self):
        self.submit(600, "A")
        for at, heading, elapsed in ((-10 * MINUTE, "Timeline", "-0:10:00"), (2 * HOUR + 10 * MINUTE, "After the contest", "0:10:00")):
            with self.subTest(heading):
                shutil.rmtree(self.root / "data", ignore_errors=True)
                self.gitgud(at, "vc", "start", "100")
                self.gitgud(at, "vc", "note", "B", "x")
                self.gitgud(at + 60, "vc", "finish")
                self.assertEqual(rows(self.gitgud(4 * HOUR, "vc", "100"), heading)[0], [elapsed, "B", "Note", "x"])

    def test_a_note_far_from_the_contest_needs_a_context_that_was_open_during_it(self):
        self.submit(600, "A")
        for opened, noted, tied in ((2 * HOUR + 50 * MINUTE, 4 * HOUR, False), (HOUR, 9 * HOUR, True)):
            with self.subTest(opened):
                shutil.rmtree(self.root / "data", ignore_errors=True)
                self.gitgud(opened, "vc", "start", "100")
                self.gitgud(noted, "vc", "note", "B", "x")
                shown = self.gitgud(10 * HOUR, "vc", "100")
                self.assertEqual(("After the contest" in shown, "can't be tied" in shown), (tied, not tied))

    def test_a_try_without_submissions_is_not_filed_under_the_next_one(self):
        for finished in (-MINUTE, 5 * MINUTE):                # typed only when starting again, a little before or after Codeforces
            with self.subTest(finished):
                shutil.rmtree(self.root / "data", ignore_errors=True)
                self.submissions.clear()
                self.gitgud(-19 * HOUR, "vc", "start", "100")
                self.gitgud(-19 * HOUR, "vc", "note", "A", "from yesterday")
                self.gitgud(finished, "vc", "finish")
                self.gitgud(finished, "vc", "start", "100")
                self.submit(600, "A")
                self.gitgud(700, "vc", "note", "B", "from today")
                shown = self.gitgud(3 * HOUR, "vc", "100")
                self.assertEqual(rows(shown, "Timeline"), [["0:10:00", "A", "AC", ""], ["0:11:40", "B", "Note", "from today"]])
                self.assertIn("1 more note on this contest can't be tied to a participation", shown)
                contest = self.digest(3 * HOUR, "--vc", "100")["virtual_contest"]
                self.assertEqual([(e["text"], e["phase"]) for e in contest["unassigned_notes"]], [("from yesterday", None)])

    def test_starting_again_after_finish_is_another_participation(self):
        self.gitgud(0, "vc", "start", "100")
        self.submit(600, "A")
        self.gitgud(2 * HOUR, "vc", "finish")
        self.gitgud(2 * HOUR + 60, "vc", "100")
        again = 2 * HOUR + 30 * MINUTE
        self.gitgud(again, "vc", "start", "100")
        self.gitgud(again + 300, "vc", "note", "B", "second time")
        self.assertIn("Codeforces: start not synced yet", self.gitgud(again + 600, "vc", "status"))
        for shown in (self.gitgud(again + 600, "vc", "100"), self.gitgud(again + 600, "vc", "notes")):
            self.assertNotIn("After the contest", shown)
        self.assertIn("Elapsed since your local start", shown, "`notes` alone knows of the first time, too")
        self.submit(900, "B", start=START + again)
        self.assertEqual(rows(self.gitgud(again + 1000, "vc", "100"), "Timeline"), [["0:05:00", "B", "Note", "second time"], ["0:15:00", "B", "AC", ""]])

    def test_participations_in_the_same_contest_stay_apart(self):
        self.play()                                           # never finished, so the same context lasts all day
        self.gitgud(4 * HOUR, "vc", "note", "B", "between the two")
        self.gitgud(5 * HOUR + 60, "vc", "note", "B", "second time", "50")
        self.submit(300, "B", start=START + 5 * HOUR)
        self.gitgud(5 * HOUR + 600, "vc", "finish")
        self.gitgud(12 * HOUR, "vc", "start", "100")          # a third one, which Codeforces doesn't show without a submission
        self.gitgud(12 * HOUR + 60, "vc", "note", "C", "third time")
        second, first = self.gitgud(13 * HOUR, "vc", "--limit", "5").split("\n# ")
        self.assertEqual(rows(first, "Timeline"), self.TIMELINE)
        self.assertEqual(rows(second, "Timeline"), [["0:01:00", "B", "Note (50%)", "second time"], ["0:05:00", "B", "AC", ""]])
        for report in (first, second):
            self.assertIn("2 more notes on this contest can't be tied to a participation: `gitgud vc notes 100`.", report)
        latest, everything = self.gitgud(13 * HOUR, "vc", "notes"), self.gitgud(13 * HOUR, "vc", "notes", "100")
        self.assertIn("There are more, from another time you took notes on it: `gitgud vc notes 100`.", latest)
        self.assertNotIn("second time", latest)
        self.assertEqual(everything.count("Elapsed since the Codeforces start"), 2)
        self.assertEqual(everything.count("Elapsed since your local start"), 2)
        for text in ("read them all", "between the two", "second time", "third time"):
            self.assertEqual(everything.count(text), 1)
        self.submit(120, "C", start=START + 12 * HOUR)        # once it does, the notes find their participation
        third = self.gitgud(13 * HOUR, "vc", "100")
        self.assertEqual(rows(third, "Timeline"), [["0:01:00", "C", "Note", "third time"], ["0:02:00", "C", "AC", ""]])
        self.assertIn("1 more note on this contest", third)

    def test_notes_added_to_a_finished_contest_are_after_it(self):
        for command, _, contest_id in KINDS:
            with self.subTest(command):
                self.play(command, str(contest_id))
                self.gitgud(2 * HOUR, command, "finish")
                self.gitgud(2 * HOUR + 300, command, "note", str(contest_id), "C", "it was parity", "100")
                self.gitgud(3 * DAY + 2 * HOUR, command, "note", str(contest_id), "C", "upsolved")
                shown = self.gitgud(4 * DAY, command, str(contest_id))
                self.assertEqual(rows(shown, "Timeline"), self.TIMELINE)
                self.assertEqual(rows(shown, "After the contest"), [["0:05:00", "C", "Note (100%)", "it was parity"], ["72:00:00", "C", "Note", "upsolved"]])
                self.assertNotIn("can't be tied", shown)

    def test_a_note_added_after_playing_again_without_start_could_be_about_either_time(self):
        self.play()
        self.gitgud(2 * HOUR, "vc", "finish")
        self.submit(300, "B", start=START + DAY)
        self.gitgud(DAY + 60, "vc", "note", "100", "B", "during the second time")
        self.gitgud(DAY + 3 * HOUR, "vc", "note", "100", "B", "which one?")
        second, first = self.gitgud(DAY + 4 * HOUR, "vc", "--limit", "5").split("\n# ")
        self.assertEqual(rows(second, "Timeline"), [["0:01:00", "B", "Note", "during the second time"], ["0:05:00", "B", "AC", ""]])
        for report in (first, second):
            self.assertNotIn("After the contest", report)
            self.assertIn("1 more note on this contest can't be tied to a participation", report)

    def test_a_live_round_has_its_start_before_any_submission(self):
        self.gitgud(-2 * DAY, "live", "--list")               # an earlier sync leaves the contest list in the cache
        self.gitgud(-20 * HOUR, "live", "start", str(ROUND))
        self.gitgud(-20 * HOUR, "live", "note", "A", "a plan")
        self.gitgud(-19 * HOUR, "live", "finish")
        self.gitgud(-5 * MINUTE, "live", "start", str(ROUND))
        self.assertIn(f"Codeforces: starts {training.local_label(START)}, in 0:04:00", self.gitgud(-4 * MINUTE, "live", "status"))
        self.gitgud(-4 * MINUTE, "live", "note", "A", "ready")
        self.assertIn("0:10:00 elapsed", self.gitgud(10 * MINUTE, "live", "status"))
        self.gitgud(10 * MINUTE, "live", "note", "A", "easy")
        self.assertIn("over for 0:01:00", self.gitgud(121 * MINUTE, "live", "status"))
        self.gitgud(121 * MINUTE, "live", "note", "A", "or not")
        shown = self.gitgud(122 * MINUTE, "live", "notes", str(ROUND))
        self.assertEqual([row[1] for row in rows("## all\n" + shown.split("### ")[0], "all")], ["-20:00:00", "-0:04:00", "0:10:00"])
        self.assertEqual(rows(shown, "After the contest"), [[training.local_label(START + 121 * MINUTE), "0:01:00", "A", "Note", "or not"]])
        self.assertIn("Your notes on it are saved: `gitgud live notes 200`.", self.gitgud(123 * MINUTE, "live", str(ROUND)))
        self.assertIn("`gitgud live move 200 CONTEST_ID`", self.gitgud(123 * MINUTE, "live", str(ROUND)))
        self.assertNotIn("Your notes on it", self.gitgud(123 * MINUTE, "vc", "100"))

    def test_a_delayed_round_keeps_its_notes(self):
        self.gitgud(-HOUR, "live", "--list")                  # the contest list is cached, and then Codeforces delays the round
        self.round_start = START + 10 * MINUTE
        self.gitgud(0, "live", "start", str(ROUND))
        self.gitgud(5 * MINUTE, "live", "note", "A", "waiting")
        self.gitgud(20 * MINUTE, "live", "note", "A", "easy")
        self.submit(15 * MINUTE, "A", kind="live", start=self.round_start)
        self.gitgud(125 * MINUTE, "live", "note", "B", "nearly")
        self.gitgud(3 * HOUR, "live", "finish")
        scheduled = self.gitgud(3 * HOUR, "live", str(ROUND))
        self.assertEqual([row[0] for row in rows(scheduled, "Timeline")], ["0:05:00", "0:20:00", "0:25:00"])
        # The next day the list has the real start, first next to the old report only (`stats` syncs without making one).
        self.gitgud(DAY, "stats")
        official = [(-300, "waiting"), (600, "easy"), (900, "AC"), (6900, "nearly")]
        for made in (False, True):
            with self.subTest(made=made):
                if made:
                    shown = self.gitgud(DAY, "live", str(ROUND))
                    self.assertEqual([row[0] for row in rows(shown, "Timeline")], ["-0:05:00", "0:10:00", "0:15:00", "1:55:00"])
                    self.assertNotIn("can't be tied", shown)
                found = self.digest(DAY, "--live", str(ROUND))
                contest = found["live_contest"]
                self.assertEqual(contest["note_timing"], {"source": "official", "started_at": self.round_start})
                self.assertEqual([(e["elapsed_seconds"], e.get("text") or e["verdict"]) for e in contest["contest_timeline"]], official)
                self.assertEqual((contest["unassigned_notes"], found["freshness"]["unavailable"]), ([], []))
        self.assertIn("-0:05:00", self.gitgud(DAY, "live", "notes"))
        (self.root / "cache" / "catalog_cache.json").unlink()  # without the list, its report has the start
        self.assertIn("-0:05:00", self.gitgud(DAY, "live", "notes"))

    def test_a_delayed_round_has_one_report(self):
        self.gitgud(-HOUR, "live", "--list")
        self.round_start = START + 10 * MINUTE
        self.submit(15 * MINUTE, "A", kind="live", start=self.round_start)
        self.submit(15 * MINUTE, "A")                         # virtual contests on one contest keep a report each
        self.submit(15 * MINUTE, "B", start=START + HOUR * 5)
        self.gitgud(3 * HOUR, "live", str(ROUND))             # made with the scheduled start
        self.api.side_effect = self.without_standings
        shutil.rmtree(self.root / "cache" / "contest_analysis")
        self.gitgud(DAY, "live", str(ROUND))
        self.assertEqual(len(self.reports("live")), 1, "one that couldn't be replaced stays")
        self.api.side_effect = self.answer
        for kind, starts in (("live", [self.round_start]), ("virtual", [START, START + 5 * HOUR])):
            self.gitgud(DAY, {"live": "live", "virtual": "vc"}[kind])
            self.assertEqual(sorted(r["started_at"] for r in self.reports(kind)), starts)
        self.assertIn("Tracked live contests: 1", self.gitgud(DAY, "live", "--list"))

    def reports(self, kind):
        return list(json.loads(self.user_path.read_text(encoding="utf-8"))["tester"]["training"][f"{kind}_reports"].values())

    def test_notes_outlive_the_cache_and_a_failed_sync(self):
        self.play()
        first = self.gitgud(3 * HOUR, "vc", "100")
        shutil.rmtree(self.root / "cache")
        self.assertIn("Elapsed since your local start", self.gitgud(3 * HOUR, "vc", "notes"))
        self.down = True
        saved = self.files()
        self.gitgud(3 * HOUR, "vc", "100", code=1)
        self.assertEqual(self.files()["data/notes.json"], saved["data/notes.json"])
        self.down = False
        self.assertEqual(self.gitgud(3 * HOUR, "vc", "100"), first)

    def test_numbers_and_options_mean_what_they_always_did(self):
        for args, wanted in ((["vc"], (None, 5, False)), (["vc", "2229"], (2229, 5, False)), (["vc", "--limit", "10"], (None, 10, False)), (["live", "--list"], (None, 5, True)),
                             (["live", "2302", "--show-topics"], (2302, 5, False)), (["vc", "--show-topics", "--limit", "3", "2229"], (2229, 3, False))):
            with self.subTest(args):
                parsed = gitgud.parse_args([*args, "--handle", "tester"])
                self.assertEqual((parsed.action, parsed.contest_id, parsed.limit, parsed.list), (None, *wanted))


class DigestTests(PlayedCase):
    """The same contests through `gitgud digest`, whose JSON is what agents and the MCP server read."""

    def test_the_digest_has_the_evidence_and_draws_no_conclusion(self):
        self.play()
        self.gitgud(2 * HOUR + 300, "vc", "note", "C", "it was parity")
        found = self.digest(3 * HOUR, "--vc", "100", "--refresh")
        contest = found["virtual_contest"]
        self.assertEqual(contest["note_timing"], {"source": "official", "started_at": START})
        self.assertEqual(contest["contest_timeline"][:3], [
            {"at": START - 120, "elapsed_seconds": -120, "index": "A", "type": "note", "phase": "before", "text": "read them all", "confidence": None},
            {"at": START + 252, "elapsed_seconds": 252, "index": "A", "type": "note", "phase": "during", "text": "implementation ready", "confidence": 95},
            {"at": START + 451, "elapsed_seconds": 451, "index": "A", "type": "submission", "phase": "during", "verdict": "AC", "raw_verdict": "OK", "submission_id": 1}])
        self.assertEqual([(e["index"], e.get("verdict") or e["text"]) for e in contest["contest_timeline"]], [(row[1], row[3] or row[2]) for row in self.TIMELINE])
        self.assertEqual([(e["since_end_seconds"], e["phase"], e["text"]) for e in contest["post_contest_notes"]], [(300, "after", "it was parity")])
        self.assertEqual((contest["unassigned_notes"], found["freshness"]["unavailable"]), ([], []))
        self.assertEqual({p["problem"]["index"]: (p["note_count"], p["status"]) for p in contest["problems"]}, {"A": (2, "solved"), "B": (2, "solved"), "C": (3, "unattempted")})
        self.assertTrue(all(isinstance(remark, str) and "parity" not in remark for remark in contest["notes"]), "gitgud's own remarks")
        cached = self.digest(3 * HOUR, "--vc", "latest")
        self.assertEqual((cached["virtual_contest"], cached["schema_version"]), (contest, 1))
        text = self.gitgud(3 * HOUR, "digest", "--vc", "100", "--format", "markdown")
        self.assertEqual((rows(text, "Timeline"), rows(text, "After the contest")), (self.TIMELINE, [["0:05:00", "C", "Note", "it was parity"]]))

    def test_a_live_round_has_the_same_fields(self):
        self.play("live", str(ROUND))
        contest = self.digest(3 * HOUR, "--live", str(ROUND), "--refresh")["live_contest"]
        self.assertEqual([e["elapsed_seconds"] for e in contest["contest_timeline"]], [-120, 252, 451, 585, 1100, 1451, 1662, 1862, 2935])
        self.gitgud(3 * HOUR, "digest", "--vc", str(ROUND), code=3)

    def test_without_notes_only_the_timeline_of_submissions_is_new(self):
        self.submit(600, "A")
        self.digest(3 * HOUR, "--vc", "100", "--refresh")
        contest = self.digest(3 * HOUR, "--vc", "100")["virtual_contest"]
        self.assertEqual([(e["type"], e["index"]) for e in contest["contest_timeline"]], [("submission", "A")])
        self.assertEqual((contest["post_contest_notes"], contest["unassigned_notes"]), ([], []))
        self.assertNotIn("Timeline", self.gitgud(3 * HOUR, "digest", "--vc", "100", "--format", "markdown"))
        self.gitgud(3 * HOUR, "digest", "--vc", "101", code=3)

    def test_notes_are_there_before_and_without_a_report(self):
        self.gitgud(-60, "vc", "start", "100")
        self.gitgud(300, "vc", "note", "A", "idea found", "85")
        before = self.files()
        for wanted in ("100", "latest"):
            found = self.digest(600, "--vc", wanted)
            contest = found["virtual_contest"]
            self.assertEqual((contest["contest_id"], contest["score"], contest["problems"], contest["started_at"]), (100, None, [], None))
            self.assertEqual(contest["note_timing"], {"source": "local", "started_at": START - 60})
            self.assertEqual([(e["elapsed_seconds"], e["phase"], e["text"], e["confidence"]) for e in contest["contest_timeline"]], [(360, None, "idea found", 85)])
            self.assertEqual([u["component"] for u in found["freshness"]["unavailable"]], ["contest_report"])
        text = self.gitgud(600, "digest", "--vc", "100", "--format", "markdown")
        self.assertIn("Score / Penalty: unavailable", text)
        self.assertIn("Elapsed since your local start", text)
        self.assertEqual(self.files(), before)
        found = self.digest(600, "--vc", "100", "--refresh")           # it syncs, but there is no submission yet
        self.assertEqual([u["component"] for u in found["freshness"]["unavailable"]], ["contest_sync:100", "contest_report"])
        self.assertIn("(showing your notes)", found["freshness"]["unavailable"][0]["reason"])
        self.submit(700, "A")
        self.assertEqual(self.digest(800, "--vc", "100", "--refresh")["virtual_contest"]["note_timing"]["source"], "official")

    def test_a_contest_that_was_only_opened_is_no_evidence(self):
        self.gitgud(0, "vc", "start", "100")
        self.gitgud(600, "digest", "--vc", "100", code=3)
        self.gitgud(600, "digest", "--vc", "100", "--refresh", code=3)
        self.assertNotIn("Your notes", self.gitgud(600, "vc", "100"))

    def test_it_says_which_notes_have_no_place(self):
        self.play()
        self.digest(3 * HOUR, "--vc", "100", "--refresh")
        self.gitgud(4 * HOUR, "vc", "finish")
        self.gitgud(9 * HOUR, "vc", "start", "100")
        self.gitgud(9 * HOUR + 60, "vc", "note", "C", "another day")
        found = self.digest(10 * HOUR, "--vc", "100")
        self.assertEqual([(e["local_started_at"], e["elapsed_seconds"], e["text"]) for e in found["virtual_contest"]["unassigned_notes"]], [(START + 9 * HOUR, 60, "another day")])
        self.assertEqual([u["component"] for u in found["freshness"]["unavailable"]], ["contest_notes"])
        self.gitgud(10 * HOUR, "vc", "finish")
        self.gitgud(11 * HOUR, "vc", "start", "101")
        self.gitgud(11 * HOUR, "vc", "note", "A", "a newer contest")
        latest = self.digest(11 * HOUR, "--vc", "latest")
        self.assertEqual(latest["virtual_contest"]["contest_id"], 100)
        self.assertIn("contest_report:101", [u["component"] for u in latest["freshness"]["unavailable"]])

    def test_a_later_participation_without_a_report_is_mentioned(self):
        self.play()
        self.digest(3 * HOUR, "--vc", "100", "--refresh")
        self.gitgud(4 * HOUR, "vc", "finish")
        self.gitgud(2 * DAY, "vc", "start", "100")
        self.gitgud(2 * DAY + 60, "vc", "note", "B", "the second time")
        self.submit(600, "B", start=START + 2 * DAY)
        self.gitgud(2 * DAY + 700, "stats")                   # syncs the submission, but makes no report
        shutil.rmtree(self.root / "cache" / "contest_analysis")  # those of the first time would do
        self.api.side_effect = self.without_standings
        for wanted in ("100", "latest"):
            for refresh in ([], ["--refresh"]):
                with self.subTest(wanted=wanted, refresh=refresh):
                    found = self.digest(2 * DAY + 800, "--vc", wanted, *refresh)
                    self.assertEqual(found["virtual_contest"]["started_at"], START)
                    self.assertNotIn("the second time", json.dumps(found["virtual_contest"]))
                    gaps = {u["component"]: u["reason"] + u["recovery"] for u in found["freshness"]["unavailable"]}
                    self.assertEqual(list(gaps), [f"contest_sync:{wanted}"] * bool(refresh) + ["contest_report:100"])
                    self.assertIn(training.date_label(START + 2 * DAY), gaps["contest_report:100"])
                    self.assertIn("`gitgud vc notes 100`", gaps["contest_report:100"])
        self.api.side_effect = self.answer
        found = self.digest(2 * DAY + 900, "--vc", "100", "--refresh")
        self.assertEqual((found["virtual_contest"]["started_at"], found["freshness"]["unavailable"]), (START + 2 * DAY, []))

    def test_a_later_participation_without_notes_is_mentioned_if_there_is_no_report_at_all(self):
        self.gitgud(0, "vc", "start", "100")
        self.gitgud(60, "vc", "note", "A", "the first time")
        self.submit(600, "A")
        self.gitgud(3 * HOUR, "vc", "finish")
        self.submit(600, "B", start=START + 2 * DAY)
        self.gitgud(2 * DAY + 700, "stats")
        found = self.digest(2 * DAY + 800, "--vc", "latest")
        self.assertEqual(found["virtual_contest"]["started_at"], START)
        self.assertEqual([u["component"] for u in found["freshness"]["unavailable"]], ["contest_report:100", "contest_report"])
        self.assertIn(training.date_label(START + 2 * DAY), found["freshness"]["unavailable"][0]["reason"])

    def test_the_latest_contest_is_never_an_older_one_with_notes(self):
        self.gitgud(-10 * DAY, "vc", "start", "101")
        self.gitgud(-10 * DAY, "vc", "note", "A", "an old note")
        self.assertEqual(self.digest(0, "--vc", "latest")["virtual_contest"]["contest_id"], 101, "nothing newer is known")
        self.submit(600, "A")
        self.gitgud(700, "stats")
        self.assertIn("your latest virtual contest (100)", self.gitgud(800, "digest", "--vc", "latest", code=3))
        self.api.side_effect = self.without_standings
        self.assertIn("Unable to analyze virtual contest 100", self.gitgud(800, "digest", "--vc", "latest", "--refresh", code=4))
        self.gitgud(800, "vc", "start", "100")
        self.gitgud(900, "vc", "note", "A", "a new note")     # the latest contest has notes of its own now
        found = self.digest(1000, "--vc", "latest", "--refresh")
        self.assertEqual((found["virtual_contest"]["contest_id"], found["virtual_contest"]["note_timing"]), (100, {"source": "official", "started_at": START}))
        self.assertEqual([u["component"] for u in found["freshness"]["unavailable"]], ["contest_sync:latest", "contest_report"])

    def test_without_a_report_prior_exposure_is_unknown(self):
        self.submissions.append({**make_submission(1, -30 * DAY, "OK", make_problem("A"), "PRACTICE"), "contestId": 100, "passedTestCount": 3})
        self.gitgud(0, "vc", "start", "100")
        self.gitgud(60, "vc", "note", "A", "seen before")
        self.gitgud(120, "stats")
        self.assertIsNone(self.digest(180, "--vc", "100")["virtual_contest"]["prior_exposure"])
        self.assertIn("Prior exposure: unknown", self.gitgud(180, "digest", "--vc", "100", "--format", "markdown"))
        self.submit(600, "B")
        self.assertEqual(self.digest(3 * HOUR, "--vc", "100", "--refresh")["virtual_contest"]["prior_exposure"], ["A"])
        self.assertIn("Prior exposure: A attempted before", self.gitgud(3 * HOUR, "digest", "--vc", "100", "--format", "markdown"))


if __name__ == "__main__":
    unittest.main()
