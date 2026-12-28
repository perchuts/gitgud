import argparse
import copy
import csv
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import gitgud
import gitgud_cli
import gitgud_core
import gitgud_notes


ROUND_START = 1655390100
TITLE = "Keshi in Search of AmShZ"


def problem(contest_id, index, name=TITLE, rating=2300):
    return {
        "contestId": contest_id,
        "index": index,
        "name": name,
        "rating": rating,
        "type": "PROGRAMMING",
    }


def submission(p, timestamp=ROUND_START + 100, verdict="OK", identifier=None):
    return {"id": identifier or f"{gitgud_core.problem_key(p)}:{timestamp}", "problem": p,
            "creationTimeSeconds": timestamp, "verdict": verdict}


class Terminal(io.StringIO):
    def isatty(self):
        return True


class GitgudTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cache_path = Path(directory.name) / "solved_cache.json"
        self.catalog_path = Path(directory.name) / "catalog_cache.json"
        for name, value in (
            ("USER_CACHE", str(self.cache_path)),
            ("CATALOG_CACHE", str(self.catalog_path)),
            ("CONFIG_FILE", str(Path(directory.name) / "config")),
            ("NOTES_FILE", str(Path(directory.name) / "data" / "notes.json")),
        ):
            patcher = patch.object(gitgud_core, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.contests = [
            {"id": 1693, "name": "Codeforces Round 800 (Div. 1)", "startTimeSeconds": ROUND_START},
            {"id": 1694, "name": "Codeforces Round 800 (Div. 2)", "startTimeSeconds": ROUND_START},
            {"id": 1700, "name": "Codeforces Round 801 (Div. 1)", "startTimeSeconds": ROUND_START + 86400},
        ]
        # The real catalog includes only the Div. 1 copy of this shared task.
        self.problems = [
            problem(1693, "C"),
            problem(1700, "A", "Another task"),
            problem(1700, "B", "One more task"),
        ]
        self.submissions = []
        api = patch.object(gitgud_core, "get_json", side_effect=self.api_response)
        self.api = api.start()
        self.addCleanup(api.stop)
        self.save_catalog()

    def api_response(self, method, params=None, verbose=False):
        self.assertEqual(method, "user.status")
        start = params["from"] - 1
        return self.submissions[start:start + params["count"]]

    def save_catalog(self):
        self.catalog_path.write_text(json.dumps({
            "updated_at": gitgud_core.now_ts(),
            "contests": self.contests,
            "problemset": {
                "problems": self.problems,
                "problemStatistics": [
                    {"contestId": p["contestId"], "index": p["index"], "solvedCount": 98765}
                    for p in self.problems
                ],
            },
        }))

    def save_user(self, **fields):
        self.cache_path.write_text(json.dumps({"tester": fields}))

    def user(self):
        return json.loads(self.cache_path.read_text())["tester"]

    def active(self, p=None):
        p = dict(p or self.problems[0])
        return {**p, "year": 2022, "contest": self.contests[0]["name"], "solvedCount": 98765,
                "picked_at": ROUND_START}

    def run_cli(self, *args, terminal=False):
        """Run gitgud; a leading word in `args` is the command (it must come first). `terminal`
        makes standard output claim to be an interactive terminal."""
        command = [args[0]] if args and not args[0].startswith("-") else []
        output = Terminal() if terminal else io.StringIO()
        with patch("sys.argv", ["gitgud.py", *command, "--handle", "tester", "--no-progress",
                                *args[len(command):]]):
            with redirect_stdout(output), redirect_stderr(io.StringIO()):
                gitgud.main()
        return output.getvalue()

    def test_default_selects_one_without_difficulty_details(self):
        output = self.run_cli()
        self.assertEqual(output.count("https://codeforces.com/contest/"), 1)
        self.assertRegex(output, r"\n  Round +Codeforces Round [^\n]+ · 2022\n  Link +https://codeforces\.com/contest/")
        self.assertIn("Unsolved problems matching your filters: 3", output)
        self.assertNotIn("2300", output)
        self.assertNotIn("solved by", output)
        user = self.user()
        self.assertEqual(len(user["suggestions"]), 1)
        self.assertEqual(user["active"]["rating"], 2300)
        self.assertEqual(len(user["training"]["sessions"]), 1)

    def test_explicit_count_and_details_remain_available(self):
        output = self.run_cli("--count", "2", "--show-details")
        self.assertEqual(output.count("https://codeforces.com/contest/"), 2)
        self.assertEqual(output.count("Rating  2300 · solved by 98765"), 2)
        self.assertEqual(len(self.user()["suggestions"]), 2)

    def test_active_problem_is_kept_until_solved_and_details_are_opt_in(self):
        for args in ((), ("show",)):
            with self.subTest(args=args):
                self.save_user(active=self.active())
                output = self.run_cli(*args)
                self.assertIn("https://codeforces.com/contest/1693/problem/C", output)
                self.assertNotIn("2300", output)
                output = self.run_cli(*args, "--show-details")
                self.assertIn("Rating  2300 · solved by 98765", output)
                self.assertEqual(self.user()["active"]["index"], "C")

    def test_div2_solve_excludes_div1_and_clears_active(self):
        self.save_user(active=self.active())
        self.submissions = [submission(problem(1694, "E"))]
        output = self.run_cli("--divs", "1")
        self.assertIn("Solved 1693C", output)
        picked = output.split("easy / ok / hard).")[1]
        self.assertNotIn(TITLE, picked)
        self.assertNotIn("1693C", picked)
        self.assertIn("Unsolved problems matching your filters: 2", output)
        user = self.user()
        self.assertNotEqual(user["active"]["index"], "C")
        self.assertEqual(user["training"]["sessions"][0]["status"], "solved")  # AC came after the pick

    def test_div1_solve_excludes_div2(self):
        self.problems = [problem(1694, "E")]
        self.save_catalog()
        self.submissions = [submission(problem(1693, "C"))]
        output = self.run_cli("--divs", "2")
        self.assertIn("No unsolved problems match your filters.", output)
        self.assertIsNone(self.user()["active"])

    def test_counterpart_active_outside_catalog_and_filters_is_cleared(self):
        self.save_user(active=self.active(problem(1694, "E")))
        self.submissions = [submission(problem(1693, "C"))]
        output = self.run_cli("show", "--from-year", "2024", "--divs", "1")
        self.assertIn("No active problem", output)
        self.assertIsNone(self.user()["active"])

    def test_only_accepted_submissions_count_as_solved(self):
        self.submissions = [submission(problem(1694, "E"), verdict="WRONG_ANSWER")]
        output = self.run_cli("--count", "10")
        self.assertIn("1693C", output)
        self.assertIn("Unsolved problems matching your filters: 3", output)

    def test_matching_title_in_another_round_remains_unsolved(self):
        self.problems[1]["name"] = TITLE
        self.save_catalog()
        self.submissions = [submission(problem(1694, "E"))]
        output = self.run_cli("--count", "10")
        self.assertIn("1700A", output)
        self.assertNotIn("1693C", output)

    def test_round_identity_requires_the_same_start_and_full_problem_title(self):
        for changed_field, changed_value, same in (
            ("name", "Technocup 2022 - Elimination Round 2", True),  # the official round of a mirror
            ("startTimeSeconds", ROUND_START + 60, False),
        ):
            with self.subTest(field=changed_field):
                contests = copy.deepcopy(self.contests)
                contests[1][changed_field] = changed_value
                lookup = gitgud_core.index_contests(contests)
                self.assertEqual(
                    gitgud_core.problem_identity(problem(1693, "C"), lookup)
                    == gitgud_core.problem_identity(problem(1694, "E"), lookup), same)
        lookup = gitgud_core.index_contests(self.contests)
        # 1700 ran alone: there, equal titles are subproblems (C1 and C2 of the ABBYY Cups).
        self.assertNotEqual(gitgud_core.problem_identity(problem(1700, "C1"), lookup),
                            gitgud_core.problem_identity(problem(1700, "C2"), lookup))
        self.assertNotEqual(
            gitgud_core.problem_identity(problem(1693, "C", "Task (Easy Version)"), lookup),
            gitgud_core.problem_identity(problem(1694, "E", "Task (Hard Version)"), lookup),
        )

    def test_contest_divisions(self):
        cases = {
            "Codeforces Round 800 (Div. 1)": {1},
            "Codeforces Round 800 (Div. 2)": {2},
            "Codeforces Round 900 (Div. 1 + Div. 2)": {1, 2},
            "Educational Codeforces Round 160 (Rated for Div. 2)": {2},
            "Codeforces Round 913 (Div. 3)": {3},
            "Codeforces Global Round 26": {1, 2},
            "Good Bye 2024: 2025 is NEAR": {1, 2},
            "Hello 2025": {1, 2},
            "Refact.ai Match 1 (Codeforces Round 985)": {1, 2},
            "April Fools Day Contest 2024": set(),
            "Kotlin Heroes: Episode 10": set(),
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(gitgud_core.contest_divisions(name), expected)

    def test_global_rounds_are_combined_rounds(self):
        self.contests.append({"id": 1800, "name": "Codeforces Global Round 26", "startTimeSeconds": ROUND_START})
        self.problems = [problem(1800, "D", "Global task")]
        self.save_catalog()
        for divs in ("combined", "1,combined", "2,combined"):
            with self.subTest(divs=divs):
                self.save_user()
                self.assertIn("1800D", self.run_cli("--divs", divs))
        for divs in ("1", "2", "3"):
            with self.subTest(divs=divs):
                self.save_user()
                self.assertIn("No unsolved", self.run_cli("--divs", divs))

    def test_config_file_supplies_defaults_that_flags_override(self):
        Path(gitgud_core.CONFIG_FILE).write_text("# my defaults\n--handle tester\n--divs 2 --show-details\n")
        args = gitgud.parse_args(["--divs", "1"])
        self.assertEqual((args.handle, args.divs, args.show_details), ("tester", {"1"}, True))
        Path(gitgud_core.CONFIG_FILE).unlink()
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            gitgud.parse_args([])  # --handle is required without a config

    def test_config_opens_new_file_without_a_handle_or_sync(self):
        path = self.cache_path.parent / "my settings" / "gitgud" / "config"
        with patch.object(gitgud_core, "CONFIG_FILE", str(path)), \
                patch.dict(os.environ, VISUAL='"my editor" --wait', EDITOR="ignored"), \
                patch("gitgud_cli.subprocess.run") as launch:
            launch.return_value.returncode = 0
            gitgud.main(["config"])
            launch.assert_called_once_with(["my editor", "--wait", str(path)])
        self.assertEqual(path.read_text(), "")
        self.assertFalse(self.cache_path.exists())
        self.api.assert_not_called()

    def test_config_can_show_and_edit_a_broken_profile_verbatim(self):
        text = '# settings\n[test]\n--divs "unfinished'
        path = Path(gitgud_core.CONFIG_FILE)
        path.write_text(text)
        with patch.dict(os.environ, VISUAL="", EDITOR="code --wait"), \
                patch("gitgud_cli.subprocess.run") as launch:
            launch.return_value.returncode = 0
            with redirect_stdout(io.StringIO()) as output:
                gitgud.main(["config", "--show"])
            self.assertEqual(output.getvalue(), text)
            launch.assert_not_called()
            gitgud.main(["config"])
            launch.assert_called_once_with(["code", "--wait", str(path)])
        self.assertEqual(path.read_text(), text)
        self.api.assert_not_called()

    def test_config_read_only_options_do_not_create_a_file(self):
        with redirect_stdout(io.StringIO()) as output:
            gitgud.main(["config", "--path"])
        self.assertEqual(output.getvalue(), f"{gitgud_core.CONFIG_FILE}\n")
        with self.assertRaisesRegex(SystemExit, "gitgud config"):
            gitgud.main(["config", "--show"])
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            gitgud.main(["config", "--path", "--show"])
        self.assertFalse(Path(gitgud_core.CONFIG_FILE).exists())
        self.api.assert_not_called()

    def test_config_editor_fallback_and_errors(self):
        with patch.dict(os.environ, VISUAL="", EDITOR=""), patch("gitgud_cli.shutil.which", return_value=None), \
                patch("gitgud_cli.subprocess.run") as launch:
            launch.return_value.returncode = 2
            with self.assertRaisesRegex(SystemExit, "exited with status 2"):
                gitgud.main(["config"])
            launch.assert_called_once_with(["vi", gitgud_core.CONFIG_FILE])
            launch.side_effect = FileNotFoundError()
            with self.assertRaisesRegex(SystemExit, "VISUAL or EDITOR"):
                gitgud.main(["config"])

    def test_round_categories(self):
        cases = {
            "Codeforces Round 800 (Div. 1)": {"1"},
            "Codeforces Round 800 (Div. 2)": {"2"},
            "Codeforces Round 900 (Div. 1 + Div. 2)": {"combined"},
            "Codeforces Global Round 26": {"combined"},
            "Hello 2025": {"combined"},
            "Educational Codeforces Round 160 (Rated for Div. 2)": {"educational"},
            "Codeforces Round 913 (Div. 3)": {"3"},
            "Kotlin Heroes: Episode 10": set(),
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(gitgud_core.round_categories(name), expected)

    def test_divs_picks_plain_educational_and_combined_rounds_separately(self):
        self.contests += [
            {"id": 1800, "name": "Codeforces Global Round 26", "startTimeSeconds": ROUND_START},
            {"id": 1801, "name": "Educational Codeforces Round 160 (Rated for Div. 2)",
             "startTimeSeconds": ROUND_START},
        ]
        self.problems = [problem(1800, "D", "Global task"), problem(1801, "E", "Edu task"),
                         problem(1694, "E", "Div. 2 task")]
        self.save_catalog()
        cases = {"2,educational,combined": 3, "2,educational": 2, "2,combined": 2, "Combined": 1,
                 "1,2,educational,combined": 3}
        for divs, expected in cases.items():
            with self.subTest(divs=divs):
                output = self.run_cli("show", "--divs", divs)
                self.assertIn(f"Unsolved problems matching your filters: {expected}", output)
        self.assertIn("1694E", self.run_cli("--divs", "2"))
        self.assertIn("Unsolved problems matching your filters: 3", self.run_cli("show"))  # the default

    def test_config_profiles_switch_filters(self):
        Path(gitgud_core.CONFIG_FILE).write_text(
            "--handle tester --show-details\n"
            "--min-rating 2000  # general default\n"
            "[speed]  # light training\n"
            "--min-rating 1800 --max-rating 2200\n"
            "[challenge]\n"
            "--min-rating 2300 --max-rating 2500 --divs 1\n")
        args = gitgud.parse_args([])
        self.assertEqual((args.min_rating, args.max_rating, args.show_details), (2000, 2500, True))
        args = gitgud.parse_args(["--profile", "speed"])
        self.assertEqual((args.min_rating, args.max_rating, args.show_details), (1800, 2200, True))
        args = gitgud.parse_args(["show", "--profile=challenge", "--max-rating", "2400"])
        self.assertEqual((args.min_rating, args.max_rating, args.divs), (2300, 2400, {"1"}))
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()) as err:
            gitgud.parse_args(["--profile", "nope"])
        self.assertIn("speed, challenge", err.getvalue())

    def test_config_can_name_a_default_profile_that_the_command_line_overrides(self):
        Path(gitgud_core.CONFIG_FILE).write_text("--handle tester --profile challenge\n[challenge]\n--min-rating 2300\n"
                                            "[speed]\n--min-rating 1800\n")
        self.assertEqual(gitgud.parse_args([]).min_rating, 2300)
        self.assertEqual(gitgud.parse_args(["--profile", "speed"]).min_rating, 1800)
        Path(gitgud_core.CONFIG_FILE).write_text("--handle tester\n[a]\n--profile b\n[b]\n")
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            gitgud.parse_args(["--profile", "a"])

    def test_the_profile_that_picked_a_problem_is_saved_and_shown(self):
        Path(gitgud_core.CONFIG_FILE).write_text("[speed]\n--min-rating 2000\n")
        self.run_cli("--profile", "speed")
        user = self.user()
        session = user["training"]["sessions"][0]
        self.assertEqual((user["active"]["profile"], user["suggestions"][0]["profile"], session["profile"]),
                         ("speed", "speed", "speed"))
        self.assertNotIn("profile", session["problem"])
        self.assertIn("| profile speed |", self.run_cli("stats"))
        self.run_cli("note", "maybe greedy")
        with patch("sys.argv", ["gitgud.py", "notes", "--handle", "tester", "--format", "csv"]):
            output = io.StringIO()
            with redirect_stdout(output):
                gitgud.main()
        row = next(csv.DictReader(io.StringIO(output.getvalue())))
        self.assertEqual(row["profile"], "speed")
        self.run_cli("skip")
        self.run_cli()
        self.assertNotIn("profile", self.user()["active"])  # picked without a profile

    def test_active_problem_outside_the_current_filters_is_flagged(self):
        self.save_user(active=self.active())
        self.assertNotIn("doesn't match", self.run_cli())
        output = self.run_cli("--max-rating", "2000")
        self.assertIn("1693/problem/C", output)
        self.assertIn("doesn't match your current filters", output)

    def test_invalid_arguments_and_unknown_commands_are_rejected(self):
        for args in (("--divs", "5"), ("--divs", "x"), ("--divs", "div1"), ("--divs", ","), ("--count", "0"), ("bogus",), ("stats", "--days", "-1"),
                     ("done", "1h", "2h"), ("done", "hard", "easy"), ("done", "banana"), ("give-up", "hard"),
                     ("vc", "--list", "1975"), ("live", "--list", "1975"), ("live", "0"), ("show", "1h"), ("log",), ("log", "hard"),
                     ("log", "1700A", "1h", "2h")):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                with redirect_stderr(io.StringIO()):
                    self.run_cli(*args)

    def test_after_first_run_only_new_submissions_are_read(self):
        self.submissions = [
            submission(problem(1700, "X", "Recent task"), 1790000000),
            submission(problem(1700, "Y", "Recent task 2"), 1790000000 - 1),
            submission(problem(1694, "E")),
        ]
        with patch.object(gitgud_core, "SUBMISSION_PAGE_SIZE", 2):
            self.run_cli("show")
            self.assertEqual(self.api.call_count, 2)
            self.assertEqual(self.user()["last_checked"], 1790000000)
            self.api.reset_mock()
            self.submissions.insert(0, submission(problem(1700, "A", "Another task"), 1790000500))
            output = self.run_cli("show")
            self.assertEqual(self.api.call_count, 1)
            self.assertIn("Unsolved problems matching your filters: 1", output)

    def test_refresh_solved_cache_rereads_history(self):
        self.submissions = [submission(problem(1700, "A", "Another task"))]
        self.run_cli("show")
        self.submissions = []  # e.g. a submission was removed on Codeforces
        self.run_cli("show", "--refresh-solved-cache")
        self.assertEqual(self.user()["training"]["submissions"], {})

    def test_stats_count_each_solve_once_and_respect_window(self):
        self.submissions = [
            submission(problem(1694, "E"), ROUND_START + 300),
            submission(problem(1693, "C"), ROUND_START + 200),  # shared copy: counted once
            submission(problem(1700, "A", "Another task", rating=2400), ROUND_START + 100),
            submission(problem(1700, "A", "Another task", rating=2400), ROUND_START + 400),
        ]
        output = self.run_cli("solved")
        self.assertIn("Solved problems (all time): 2", output)
        self.assertIn("2022", output)
        self.assertIn("2300", output)
        self.assertIn("2400", output)
        with patch.object(gitgud_core, "now_ts", return_value=ROUND_START + 150 + 86400):
            output = self.run_cli("solved", "--days", "1")
        self.assertIn("Solved problems (last 1 days): 1", output)
        self.assertIsNone(self.user()["active"], "reports must not pick a problem")

    def test_history_is_read_again_once_when_stored_submissions_lack_a_new_field(self):
        old, new = (submission(self.problems[i], ROUND_START + 100 * i, "WRONG_ANSWER", i) for i in (1, 2))
        self.save_user(last_checked=ROUND_START + 200, training={"submissions": {"1": old, "2": new}})
        self.submissions = [{**new, "passedTestCount": 4}, {**old, "passedTestCount": 0}]
        with patch.object(gitgud_core, "SUBMISSION_PAGE_SIZE", 1):
            self.run_cli("stats")
            stored = self.user()["training"]["submissions"]
            self.assertEqual([stored[i]["passedTestCount"] for i in "12"], [0, 4])
            self.api.reset_mock()
            self.run_cli("stats")
        self.assertEqual(self.api.call_count, 1, "incremental again")

    def test_old_cache_fields_are_dropped_and_suggestions_kept(self):
        suggestion = {"picked_at": ROUND_START, "contestId": 1700, "index": "A", "name": "Another task"}
        self.save_user(solved=["1694:E"], solved_problems={}, solved_scan_complete=True, stats={},
                       history={"solved": [{"key": "1694:E"}], "suggestions": [suggestion]},
                       training={"calls": 4, "history_complete": True, "submissions": {}})
        self.run_cli("show")
        user = self.user()
        self.assertEqual(user["suggestions"], [suggestion])
        for field in ("solved", "solved_problems", "solved_scan_complete", "stats", "history"):
            self.assertNotIn(field, user)
        self.assertNotIn("calls", user["training"])

    def test_training_lifecycle_survives_disk_round_trips_without_selecting_during_stats(self):
        start = ROUND_START + 1000
        with patch.object(gitgud_core, "now_ts", return_value=start):
            self.run_cli()
        active = self.user()["active"]
        self.submissions = [submission(active, timestamp=start + 600)]
        with patch.object(gitgud_core, "now_ts", return_value=start + 1800):
            output = self.run_cli("stats")
        user = self.user()
        self.assertIsNone(user["active"])
        self.assertIn(f"Solved {active['contestId']}{active['index']} after 10m 0s open (including breaks)", output)
        self.assertIn("gitgud done", output)
        self.assertIn("| Time open | 10m 0s | 10m 0s | 10m 0s | 1 |", output)
        self.assertNotIn("2300", output)
        self.assertEqual(len(user["suggestions"]), 1)
        self.assertEqual(len(user["training"]["sessions"]), 1)
        self.assertNotIn("Solved", self.run_cli("stats").split("Training stats")[0], "announced only once")
        self.assertEqual(len(self.user()["training"]["sessions"]), 1)

    def test_give_up_and_skip_close_without_picking_and_next_avoids_the_dropped_problem(self):
        self.problems = self.problems[:2]
        self.save_catalog()
        self.run_cli()
        first = self.user()["active"]
        output = self.run_cli("give-up")
        self.assertIn(f"Gave up on {first['contestId']}{first['index']}", output)
        self.assertNotIn("https://codeforces.com/contest/", output)
        self.assertIsNone(self.user()["active"])
        self.run_cli()
        second = self.user()["active"]
        self.assertNotEqual(second["index"], first["index"])
        self.assertIn("Skipped", self.run_cli("skip"))
        self.assertIn("No active problem to skip", self.run_cli("skip"))
        self.assertIn("No active problem to give up", self.run_cli("give-up"))
        self.run_cli()
        self.assertNotEqual(self.user()["active"]["index"], second["index"])
        sessions = self.user()["training"]["sessions"]
        self.assertEqual([s["status"] for s in sessions], ["given_up", "replaced", "active"])
        self.assertEqual(len({s["id"] for s in sessions}), 3)

    def test_next_keeps_the_current_problem(self):
        self.save_user(active=self.active())
        output = self.run_cli()
        self.assertIn("Your current problem", output)
        self.assertIn("1693C", output)
        self.assertEqual(len(self.user()["training"]["sessions"]), 1)

    def test_duration_formats(self):
        for raw, seconds in (("45m", 2700), ("2h", 7200), ("1h30m", 5400), ("1D", 86400), ("90", 5400)):
            self.assertEqual(gitgud_cli.parse_duration(raw), seconds)
        for raw in ("0", "0m", "", "abc", "30s", "1.5h", "-5", "m"):
            with self.subTest(raw=raw), self.assertRaises(argparse.ArgumentTypeError):
                gitgud_cli.parse_duration(raw)

    def test_done_needs_an_accepted_submission_and_records_time_and_feeling(self):
        start = ROUND_START + 1000
        with patch.object(gitgud_core, "now_ts", return_value=start):
            self.run_cli()
        active = self.user()["active"]
        name = f"{active['contestId']}{active['index']}"
        with patch.object(gitgud_core, "now_ts", return_value=start + 600):
            output = self.run_cli("done", "40m", "hard")
        self.assertIn(f"No Accepted submission on {name} yet", output)
        self.assertEqual(self.user()["active"]["index"], active["index"])
        self.assertNotIn("felt", self.user()["training"]["sessions"][0])

        self.submissions = [submission(active, timestamp=start + 7200)]
        with patch.object(gitgud_core, "now_ts", return_value=start + 8000):
            output = self.run_cli("done", "hard", "40m")
        self.assertIn(f"Solved {name} after 2h 0m open", output)
        self.assertIn(f"Recorded 40m 0s of work and felt hard on {name}", output)
        self.assertNotIn("https://codeforces.com/contest/", output, "done never picks a new problem")
        self.assertNotIn("2300", output)
        self.assertIsNone(self.user()["active"])

        with patch.object(gitgud_core, "now_ts", return_value=start + 9000):
            output = self.run_cli("done", "ok")  # a later report overwrites
            self.assertIn(f"Recorded felt ok on {name}", output)
            self.assertIn("Not recorded", self.run_cli("done", "3h"))
            output = self.run_cli("stats")
        session = self.user()["training"]["sessions"][0]
        self.assertEqual((session["spent_seconds"], session["felt"]), (2400, "ok"))
        self.assertIn(f"| {name} | solved | 2h 0m | 40m 0s | 1 | ok |", output)
        self.assertIn("- Felt: easy 0 · ok 1 · hard 0 (1 of 1 solve reported)", output)

    def test_done_without_anything_to_report_on(self):
        self.assertIn("No active problem", self.run_cli("done"))
        self.assertIn("No solved or given-up problem", self.run_cli("done", "1h"))

    def test_give_up_records_time_on_the_problem_given_up(self):
        start = ROUND_START + 1000
        with patch.object(gitgud_core, "now_ts", return_value=start):
            self.run_cli()
        with patch.object(gitgud_core, "now_ts", return_value=start + 9000):
            output = self.run_cli("give-up", "1h")
        self.assertIn("Recorded 1h 0m of work on", output)
        self.assertIn("given up", output)
        self.assertEqual(self.user()["training"]["sessions"][0]["spent_seconds"], 3600)

    def test_log_adds_an_outside_solve_without_picking_or_spoilers(self):
        p = self.problems[1]
        self.submissions = [submission(p, verdict="WRONG_ANSWER", identifier=1),
                            submission(p, timestamp=ROUND_START + 200, identifier=2)]
        for ref in ("1700A", "https://codeforces.com/contest/1700/problem/A"):
            with self.subTest(ref=ref):
                output = self.run_cli("log", ref, "hard", "40m")
                self.assertIn("Logged 1700A (Another task, logged): 1 wrong submission(s) before AC, "
                              "40m 0s of work, felt hard", output)
                self.assertNotIn("https://codeforces.com/contest/", output, "log never picks a problem")
                self.assertNotIn("2300", output)
        [session] = self.user()["training"]["sessions"]
        self.assertEqual((session["status"], session["spent_seconds"]), ("logged", 2400))
        self.assertIsNone(self.user()["active"])
        self.assertIn("Not logged: no submissions to 1700B", self.run_cli("log", "1700 b"))

    def test_old_flags_point_to_the_new_commands(self):
        for flag, hint in (("--give-up", "gitgud give-up"), ("--training-stats", "gitgud stats"),
                           ("--spent=1h", "gitgud done TIME")):
            with self.subTest(flag=flag), self.assertRaises(SystemExit):
                errors = io.StringIO()
                try:
                    with redirect_stderr(errors):
                        gitgud.parse_args(["--handle", "tester", flag])
                finally:
                    self.assertIn(hint, errors.getvalue())
        Path(gitgud_core.CONFIG_FILE).write_text("--handle tester --force-new\n")
        with redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit):
            gitgud.parse_args(["show"])
        self.assertIn("gitgud skip", errors.getvalue())

    def test_config_options_work_with_every_command(self):
        Path(gitgud_core.CONFIG_FILE).write_text("--handle tester --smart --divs 1 --count 2\n")
        required = {"log": ["1700A"], "start": ["1700A"]}  # positional arguments a command can't do without
        for command in gitgud_cli.COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(gitgud.parse_args([command, *required.get(command, [])]).command, command)
        self.assertEqual(gitgud.parse_args([]).command, "next")

    def test_reports_are_terminal_text_on_a_terminal_and_markdown_when_piped(self):
        self.start_active()
        self.run_cli("note", "maybe greedy", "60")
        markup = ("# ", "| ", "**", "`", "https://")
        with patch.dict(os.environ, {"COLUMNS": "80", "NO_COLOR": "1"}):
            for command in ("stats", "solved", "topics", "notes", "vc", "live"):
                args = (command, "--list") if command in ("vc", "live") else (command,)
                with self.subTest(command=command):
                    shown = self.run_cli(*args, terminal=True)
                    self.assertFalse([m for m in markup if m in shown], shown)
                    self.assertTrue(all(len(line) <= 80 for line in shown.splitlines()))
                    self.assertTrue(self.run_cli(*args).startswith("# "), "piped: Markdown")
                    self.assertTrue(self.run_cli(*args, "--format", "markdown", terminal=True).startswith("# "))
                    self.assertEqual(self.run_cli(*args, "--format", "terminal"), shown)
            self.assertRegex(self.run_cli("stats", terminal=True), r"\n  1693C +active ")
        self.assertIn("| 1693C | active |", self.run_cli("stats"))
        for args in (("show", "--format", "markdown"), ("notes", "--format", "html"), ("stats", "--format", "csv")):
            with self.subTest(args=args), self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                gitgud.parse_args([*args, "--handle", "tester"])

    def test_topics_command_prints_the_smart_profile_without_picking(self):
        output = self.run_cli("topics")
        self.assertIn("Topic practice priorities", output)
        self.assertIsNone(self.user()["active"])

    def test_smart_mode_preserves_filters_and_hides_topics(self):
        self.problems[0]["tags"] = ["graphs"]
        self.problems[1]["tags"] = ["math"]
        self.problems[2]["rating"] = 2500
        self.save_catalog()
        self.submissions = [submission(self.problems[1])]
        output = self.run_cli("--smart", "--max-rating", "2400", "--divs", "1")
        self.assertIn("1693C", output)
        self.assertNotIn("math", output)
        self.assertNotIn("graphs", output)
        self.assertNotIn("2300", output)
        output = self.run_cli("show", "--show-topics")
        self.assertIn("Topics  graphs", output)

    def test_api_errors_exit_with_a_readable_message(self):
        self.api.side_effect = RuntimeError("handle: User with handle tester not found")
        with self.assertRaises(SystemExit) as raised:
            self.run_cli()
        self.assertIn("not found", str(raised.exception.code))
        self.assertFalse(self.cache_path.exists(), "a failed run must not write the cache")

    # --- practice notes ---

    def notes_file(self):
        return json.loads(Path(gitgud_core.NOTES_FILE).read_text())["tester"]["sessions"]

    def run_at(self, minutes, *args):
        """run_cli with the clock `minutes` after ROUND_START (when self.active() was picked)."""
        with patch.object(gitgud_core, "now_ts", return_value=ROUND_START + minutes * 60):
            return self.run_cli(*args)

    def start_active(self):
        """Make 1693C (picked at ROUND_START) the active problem and give it its session."""
        self.save_user(active=self.active())
        self.run_at(1, "show")
        return self.user()["active"]["session_id"]

    def test_note_is_recorded_offline_on_the_active_problem_with_automatic_times(self):
        session_id = self.start_active()
        cache = self.cache_path.read_bytes()
        self.api.reset_mock()
        with patch.object(gitgud_core, "now_ts", return_value=ROUND_START + 500):
            output = self.run_cli("note", "Maybe greedy  by\ndeadline", "60%")
        self.assertEqual(output, "Note 1 on 1693C at 8m (60% confident).\n")
        self.assertEqual(self.run_at(15, "note", "Found counterexample for n=4"), "Note 2 on 1693C at 15m.\n")
        self.api.assert_not_called()
        self.assertEqual(self.cache_path.read_bytes(), cache, "a note never touches the caches")
        entry = self.notes_file()[session_id]
        self.assertEqual(entry["notes"], [
            {"text": "Maybe greedy by deadline", "confidence": 60, "at": ROUND_START + 500,
             "elapsed_seconds": 500, "correct": None},
            {"text": "Found counterexample for n=4", "confidence": None, "at": ROUND_START + 900,
             "elapsed_seconds": 900, "correct": None},
        ])
        self.assertEqual((entry["started_at"], entry["problem"]["contestId"]), (ROUND_START, 1693))

    def test_note_needs_an_active_problem_and_one_quoted_text(self):
        self.assertIn("No active problem to take notes on", self.run_cli("note", "an idea"))
        self.assertFalse(Path(gitgud_core.NOTES_FILE).exists())
        for args in (("note", "maybe", "greedy", "60"), ("note", "idea", "150"), ("note", "idea", "high"),
                     ("note", " "), ("--note-reminder", "-1"), ("notes", "--max-break", "-1"),
                     ("notes", "--format", "pdf")):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                self.run_cli(*args)

    def test_note_without_text_asks_for_it(self):
        session_id = self.start_active()
        with patch("builtins.input", side_effect=["  DP over subsets ", "abc", "70"]):
            output = self.run_at(20, "note")
        self.assertIn("'abc' is not a confidence", output)
        self.assertIn("Note 1 on 1693C at 20m (70% confident).", output)
        with patch("builtins.input", side_effect=["second idea", ""]):
            self.run_at(21, "note")
        with patch("builtins.input", side_effect=[""]):
            self.assertIn("Nothing recorded.", self.run_at(22, "note"))
        self.assertEqual([(n["text"], n["confidence"]) for n in self.notes_file()[session_id]["notes"]],
                         [("DP over subsets", 70), ("second idea", None)])

    def test_notes_mode_reminds_you_on_plain_gitgud_until_your_first_note(self):
        self.start_active()
        self.assertIn("23 min in. Run `gitgud note` to record your thoughts.", self.run_at(23, "--notes"))
        for minutes, args in ((23, ()), (10, ("--notes",)), (23, ("--notes", "--note-reminder", "0")),
                              (23, ("--notes", "--note-reminder", "30")), (23, ("show", "--notes"))):
            with self.subTest(minutes=minutes, args=args):
                self.assertNotIn("gitgud note", self.run_at(minutes, *args))
        Path(gitgud_core.CONFIG_FILE).write_text("--handle tester --notes --note-reminder 20\n")
        self.assertIn("21 min in.", self.run_at(21))
        self.run_at(22, "note", "first thought")
        self.assertNotIn("gitgud note", self.run_at(40))

    def test_done_with_notes_asks_a_postmortem_that_rerunning_done_edits(self):
        session_id = self.start_active()
        self.run_at(5, "note", "greedy by deadline", "40")
        self.run_at(20, "note", "dp on prefixes", "80")
        self.submissions = [submission(problem(1694, "E"), ROUND_START + 1800)]  # AC on the Div. 2 copy
        with patch.object(gitgud_notes, "interactive", return_value=True), \
                patch("builtins.input", side_effect=["2", "1- 2+", "look at prefixes first"]) as asked:
            output = self.run_at(60, "done", "30m", "--notes")
        self.assertIn("Recorded 30m 0s of work on 1693C", output)
        self.assertIn("  1. [5m, 40%] greedy by deadline\n  2. [20m, 80%] dp on prefixes\n", output)
        self.assertIn("Postmortem saved", output)
        self.assertEqual([call.args[0].split("?")[0] for call in asked.call_args_list], [
            "Which note first contained the core idea of your solution",
            "Which conjectures were correct or incorrect",
            "What could you have noticed or asked yourself earlier"])
        entry = self.notes_file()[session_id]
        self.assertEqual((entry["core_note"], entry["lesson"]), (2, "look at prefixes first"))
        self.assertEqual([n["correct"] for n in entry["notes"]], [False, True])

        with patch.object(gitgud_notes, "interactive", return_value=True), \
                patch("builtins.input", side_effect=["", "2?", "-"]):
            output = self.run_at(61, "done", "--notes")
        self.assertIn("  2. [20m, 80%, correct] dp on prefixes (core idea)", output)
        self.assertNotIn("No active problem", output)
        entry = self.notes_file()[session_id]
        self.assertEqual(entry["core_note"], 2, "Enter keeps an earlier answer")
        self.assertNotIn("lesson", entry, "- clears it")
        self.assertEqual([n["correct"] for n in entry["notes"]], [False, None])

    def test_give_up_with_notes_asks_what_blocked_you_instead_of_the_core_idea(self):
        session_id = self.start_active()
        self.run_at(10, "note", "maybe flows", "30")
        with patch.object(gitgud_notes, "interactive", return_value=True), \
                patch("builtins.input", side_effect=["1-", "no idea how to bound the answer"]) as asked:
            output = self.run_at(90, "give-up", "1h", "--notes")
        self.assertIn("Gave up on 1693C", output)
        self.assertIn("Recorded 1h 0m of work on 1693C", output)
        self.assertEqual([call.args[0].split("?")[0] for call in asked.call_args_list],
                         ["Which conjectures were correct or incorrect", "What was blocking your progress"])
        entry = self.notes_file()[session_id]
        self.assertEqual(entry["blocker"], "no idea how to bound the answer")
        self.assertEqual(entry["notes"][0]["correct"], False)
        self.assertNotIn("core_note", entry)

    def test_without_notes_mode_or_a_terminal_nothing_is_asked_or_stored(self):
        self.save_user(active=self.active())
        self.assertNotIn("gitgud note", self.run_at(60))
        self.submissions = [submission(problem(1693, "C"), ROUND_START + 600)]
        with patch.object(gitgud_notes, "interactive", return_value=True), \
                patch("builtins.input", side_effect=AssertionError("nothing may be asked")):
            output = self.run_at(70, "done", "5m")
        self.assertEqual(output, "Solved 1693C after 10m 0s open (including breaks). Nice!\n"
                                 f"Recorded 5m 0s of work on 1693C ({TITLE}, solved).\n")
        with patch("builtins.input", side_effect=AssertionError("nothing may be asked")):
            # --notes, but stdout is not a terminal: done behaves as without --notes
            self.assertEqual(self.run_at(71, "done", "--notes"), "No active problem; run `gitgud` for one.\n")
        self.assertFalse(Path(gitgud_core.NOTES_FILE).exists())

    def test_done_reaches_the_last_solve_until_the_next_problem_has_submissions(self):
        self.problems = self.problems[:2]
        self.save_catalog()
        self.save_user(active=self.active())
        self.submissions = [submission(problem(1693, "C"), ROUND_START + 3600)]
        output = self.run_at(120)  # notices the AC and picks the next problem in the same run
        self.assertIn("Solved 1693C", output)
        self.assertEqual(self.user()["active"]["index"], "A")
        output = self.run_at(121, "done", "40m", "hard")
        self.assertEqual(output, f"Recorded 40m 0s of work and felt hard on 1693C ({TITLE}, solved).\n")
        self.assertEqual(self.user()["active"]["index"], "A", "the next problem stays active")
        with patch.object(gitgud_notes, "interactive", return_value=True), \
                patch("builtins.input", side_effect=["read the constraints first"]):
            self.assertIn(f"Postmortem for 1693C ({TITLE}, solved)", self.run_at(122, "done", "--notes"))
        solved = self.user()["training"]["sessions"][0]
        self.assertEqual((solved["spent_seconds"], solved["felt"]), (2400, "hard"))
        self.assertEqual(self.notes_file()[solved["id"]]["lesson"], "read the constraints first")

        self.submissions.insert(0, submission(problem(1700, "A", "Another task"), ROUND_START + 7400, "WRONG_ANSWER"))
        output = self.run_at(125, "done", "10m")
        self.assertIn("No Accepted submission on 1700A yet", output)
        self.assertEqual(self.user()["training"]["sessions"][0]["spent_seconds"], 2400, "nothing recorded")

    def test_a_solve_noticed_in_a_terminal_gets_its_postmortem_before_asking_for_a_new_problem(self):
        self.problems = self.problems[:2]
        self.save_catalog()
        session_id = self.start_active()
        self.run_at(10, "note", "dp on prefixes", "80")
        self.submissions = [submission(problem(1693, "C"), ROUND_START + 3600)]
        with patch.object(gitgud_notes, "interactive", return_value=True), \
                patch("builtins.input", side_effect=["1", "1+", "prefixes first", "n"]) as asked:
            output = self.run_at(120, "--notes")
        self.assertEqual([call.args[0].strip().split("?")[0] for call in asked.call_args_list], [
            "Which note first contained the core idea of your solution",
            "Which conjectures were correct or incorrect",
            "What could you have noticed or asked yourself earlier",
            "Pick a new problem"])
        self.assertIn("Solved 1693C after 1h 0m open (including breaks). Nice!\n"
                      "Tell gitgud how it went, e.g. `gitgud done 40m hard`", output)
        self.assertIn("No new problem for now", output)
        self.assertNotIn("https://codeforces.com/contest/", output)
        self.assertIsNone(self.user()["active"])
        self.assertEqual(self.user()["training"]["sessions"][0]["status"], "solved")
        self.assertEqual(self.notes_file()[session_id]["lesson"], "prefixes first")
        # No new problem asked for: `done` still reports on the solve.
        self.assertIn("Recorded 40m 0s of work on 1693C", self.run_at(121, "done", "40m"))

        # Without --notes there is no postmortem; Enter takes a new problem.
        self.save_user(active=self.active(self.problems[1]))
        self.submissions.insert(0, submission(self.problems[1], ROUND_START + 7300))
        with patch.object(gitgud_notes, "interactive", return_value=True), \
                patch("builtins.input", side_effect=[""]) as asked:
            output = self.run_at(130)
        self.assertEqual(asked.call_count, 1)
        self.assertIn("Solved 1700A", output)
        self.assertIn("No unsolved problems match your filters.", output, "it went on to pick")

    def test_after_done_closed_the_solve_plain_gitgud_picks_without_asking(self):
        self.problems = self.problems[:2]
        self.save_catalog()
        self.start_active()
        self.submissions = [submission(problem(1693, "C"), ROUND_START + 3600)]
        with patch.object(gitgud_notes, "interactive", return_value=True), \
                patch("builtins.input", side_effect=["look closer"]):
            self.run_at(120, "done", "40m", "hard", "--notes")
        with patch.object(gitgud_notes, "interactive", return_value=True), \
                patch("builtins.input", side_effect=AssertionError("nothing may be asked")):
            output = self.run_at(121, "--notes")
        self.assertIn("https://codeforces.com/contest/1700/problem/A", output)

    def test_start_makes_a_chosen_problem_current_and_it_works_like_a_picked_one(self):
        p = problem(1700, "B", "One more task", rating=3100)  # outside the default rating filter
        self.problems[2] = p
        self.save_catalog()
        output = self.run_at(0, "start", "https://codeforces.com/contest/1700/problem/B")
        self.assertIn("1700B", output)
        self.assertNotIn("3100", output, "no spoilers")
        active = self.user()["active"]
        self.assertTrue(active["chosen"])
        [session] = self.user()["training"]["sessions"]
        self.assertEqual((session["status"], session["chosen"], session["started_at"]),
                         ("active", True, ROUND_START))
        self.assertEqual(self.user()["suggestions"], [], "a chosen problem is not a suggestion")

        self.assertNotIn("doesn't match your current filters", self.run_at(5))
        self.assertIn("You already have a current problem, 1700B", self.run_at(6, "start", "1700A"))
        self.assertEqual(self.user()["active"]["index"], "B")
        self.assertEqual(self.run_at(10, "note", "binary search", "60"), "Note 1 on 1700B at 10m (60% confident).\n")
        self.submissions = [submission(p, ROUND_START + 1800)]
        output = self.run_at(40, "done", "25m", "ok")
        self.assertIn("Solved 1700B after 30m 0s open", output)
        self.assertIn("Recorded 25m 0s of work and felt ok on 1700B", output)
        self.assertIn("| 1700B | solved | 30m 0s | 25m 0s | 1 | ok | your choice |", self.run_at(41, "stats"))

        self.assertIn("You already solved 1700B", self.run_at(42, "start", "1700b"))
        self.assertIn("isn't in the Codeforces problemset catalog", self.run_at(42, "start", "1700F"))
        self.contests[2]["durationSeconds"] = 7200
        self.save_catalog()
        self.submissions.insert(0, {**submission(self.problems[1], ROUND_START + 86500, "WRONG_ANSWER"),
                                    "author": {"participantType": "CONTESTANT"}})
        self.assertIn("Not started: you attempted 1700A in a contest", self.run_at(43, "start", "1700A"))
        self.assertIsNone(self.user()["active"])

    def test_start_gives_a_solve_it_notices_its_postmortem_first(self):
        session_id = self.start_active()
        self.submissions = [submission(problem(1693, "C"), ROUND_START + 600)]
        with patch.object(gitgud_notes, "interactive", return_value=True), \
                patch("builtins.input", side_effect=["read it twice"]) as asked:
            output = self.run_at(20, "start", "1700A", "--notes")
        self.assertEqual(asked.call_count, 1, "only the lesson (no notes), and no 'new problem?' question")
        self.assertLess(output.index("Postmortem saved"), output.index("Your current problem"))
        self.assertEqual(self.notes_file()[session_id]["lesson"], "read it twice")
        self.assertEqual(self.user()["active"]["index"], "A")

    def test_each_attempt_at_a_problem_keeps_its_own_notes(self):
        self.problems = self.problems[:1]
        self.save_catalog()
        for attempt in ("first try", "second try"):
            self.run_cli()  # after a give-up, the only problem is picked again
            self.run_cli("note", attempt)
            self.run_cli("give-up")
        sessions = self.user()["training"]["sessions"]
        self.assertEqual([s["status"] for s in sessions], ["given_up", "given_up"])
        stored = self.notes_file()
        self.assertEqual([[n["text"] for n in stored[s["id"]]["notes"]] for s in sessions],
                         [["first try"], ["second try"]])
        self.assertEqual(self.run_cli("notes").count(f"### 1693C — {TITLE}"), 2)

    def test_notes_export_is_offline_and_prints_only_the_report(self):
        self.start_active()
        self.run_at(5, "note", "idea", "50")
        self.api.reset_mock()
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            gitgud.main(["notes", "--handle", "tester"])  # progress messages left on
        self.assertEqual(errors.getvalue(), "")
        self.assertTrue(output.getvalue().startswith("# gitgud practice notes\n"))
        self.assertNotIn("2300", output.getvalue())
        rows = list(csv.DictReader(io.StringIO(self.run_cli("notes", "--format", "csv", "--days", "30",
                                                            "--show-details"))))
        self.api.assert_not_called()
        self.assertEqual([(row["problem"], row["status"], row["rating"]) for row in rows],
                         [("1693C", "active", "2300")])
        self.assertEqual(json.loads(rows[0]["checkpoints"])[0]["text"], "idea")

    def test_notes_show_a_rating_published_after_the_problem_was_started(self):
        rated = self.problems[0]
        self.problems[0] = {k: v for k, v in rated.items() if k != "rating"}
        self.save_catalog()
        self.run_cli("start", "1693C")
        self.run_cli("note", "maybe greedy")
        self.assertIn("(unrated)", self.run_cli("notes", "--show-details"))
        self.problems[0] = {**rated, "tags": ["games"]}
        self.save_catalog()
        output = self.run_cli("notes", "--show-details", "--show-topics")
        self.assertIn("(2300)", output)
        self.assertIn("games", output)
        self.assertNotIn("2300", self.run_cli("notes"))

    def test_an_unreadable_notes_file_is_reported_and_never_overwritten(self):
        self.start_active()
        Path(gitgud_core.NOTES_FILE).parent.mkdir(parents=True, exist_ok=True)
        Path(gitgud_core.NOTES_FILE).write_text("{not json")
        with self.assertRaises(SystemExit) as raised:
            self.run_cli("note", "idea")
        self.assertIn("can't read your notes", str(raised.exception.code))
        self.assertEqual(Path(gitgud_core.NOTES_FILE).read_text(), "{not json")


class ApiTests(unittest.TestCase):
    def test_requests_are_spaced_without_delaying_first_or_already_spaced_call(self):
        with patch.object(gitgud_core, "_last_api_request_at", None):
            with patch.object(gitgud_core.time, "monotonic", side_effect=[100, 100.5, 102, 105, 105]):
                with patch.object(gitgud_core.time, "sleep") as sleep, patch.object(gitgud_core.requests, "get") as get:
                    get.return_value.json.return_value = {"status": "OK", "result": []}
                    for method in ("problemset.problems", "contest.list", "user.status"):
                        self.assertEqual(gitgud_core.get_json(method), [])
                    sleep.assert_called_once_with(1.5)
                    self.assertEqual(get.call_count, 3)

    def test_failed_status_reports_codeforces_comment(self):
        with patch.object(gitgud_core, "_last_api_request_at", None), patch.object(gitgud_core.requests, "get") as get:
            get.return_value.status_code = 400
            get.return_value.json.return_value = {"status": "FAILED", "comment": "handle: not found"}
            with self.assertRaisesRegex(RuntimeError, "handle: not found"):
                gitgud_core.get_json("user.status")


if __name__ == "__main__":
    unittest.main()
