import argparse
import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import gitgud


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
    return {"id": identifier or f"{gitgud.problem_key(p)}:{timestamp}", "problem": p,
            "creationTimeSeconds": timestamp, "verdict": verdict}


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
        ):
            patcher = patch.object(gitgud, name, value)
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
        api = patch.object(gitgud, "get_json", side_effect=self.api_response)
        self.api = api.start()
        self.addCleanup(api.stop)
        self.save_catalog()

    def api_response(self, method, params=None, verbose=False):
        self.assertEqual(method, "user.status")
        start = params["from"] - 1
        return self.submissions[start:start + params["count"]]

    def save_catalog(self):
        self.catalog_path.write_text(json.dumps({
            "updated_at": gitgud.now_ts(),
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

    def run_cli(self, *args):
        output = io.StringIO()
        with patch("sys.argv", ["gitgud.py", "--handle", "tester", "--no-progress", *args]):
            with redirect_stdout(output), redirect_stderr(io.StringIO()):
                gitgud.main()
        return output.getvalue()

    def test_default_selects_one_without_difficulty_details(self):
        output = self.run_cli()
        self.assertEqual(output.count("https://codeforces.com/contest/"), 1)
        self.assertIn("Unsolved problems matching your filters: 3", output)
        self.assertNotIn("2300", output)
        self.assertNotIn("solved=", output)
        user = self.user()
        self.assertEqual(len(user["suggestions"]), 1)
        self.assertEqual(user["active"]["rating"], 2300)
        self.assertEqual(len(user["training"]["sessions"]), 1)

    def test_explicit_count_and_details_remain_available(self):
        output = self.run_cli("--count", "2", "--show-details")
        self.assertEqual(output.count("https://codeforces.com/contest/"), 2)
        self.assertEqual(output.count("2300 | 2022"), 2)
        self.assertEqual(output.count("solved=98765"), 2)
        self.assertEqual(len(self.user()["suggestions"]), 2)

    def test_active_problem_is_kept_until_solved_and_details_are_opt_in(self):
        for args in ((), ("--active-only",)):
            with self.subTest(args=args):
                self.save_user(active=self.active())
                output = self.run_cli(*args)
                self.assertIn("https://codeforces.com/contest/1693/problem/C", output)
                self.assertNotIn("2300", output)
                output = self.run_cli(*args, "--show-details")
                self.assertIn("2300 | 2022 | 1693C | solved=98765", output)
                self.assertEqual(self.user()["active"]["index"], "C")

    def test_div2_solve_excludes_div1_and_clears_active(self):
        self.save_user(active=self.active())
        self.submissions = [submission(problem(1694, "E"))]
        output = self.run_cli("--divs", "1")
        self.assertNotIn(TITLE, output)
        self.assertNotIn("1693C", output)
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
        output = self.run_cli("--active-only", "--from-year", "2024", "--divs", "1")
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

    def test_round_identity_requires_name_and_start_and_full_problem_title(self):
        for changed_field, changed_value in (
            ("name", "Codeforces Round 999 (Div. 2)"),
            ("startTimeSeconds", ROUND_START + 60),
        ):
            with self.subTest(field=changed_field):
                contests = copy.deepcopy(self.contests)
                contests[1][changed_field] = changed_value
                lookup = {c["id"]: c for c in contests}
                self.assertNotEqual(
                    gitgud.problem_identity(problem(1693, "C"), lookup),
                    gitgud.problem_identity(problem(1694, "E"), lookup),
                )
        lookup = {c["id"]: c for c in self.contests}
        self.assertNotEqual(
            gitgud.problem_identity(problem(1693, "C", "Task (Easy Version)"), lookup),
            gitgud.problem_identity(problem(1694, "E", "Task (Hard Version)"), lookup),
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
                self.assertEqual(gitgud.contest_divisions(name), expected)

    def test_global_rounds_are_suggested_for_either_division(self):
        self.contests.append({"id": 1800, "name": "Codeforces Global Round 26", "startTimeSeconds": ROUND_START})
        self.problems = [problem(1800, "D", "Global task")]
        self.save_catalog()
        for divs in ("1", "2"):
            with self.subTest(divs=divs):
                self.save_user()
                self.assertIn("1800D", self.run_cli("--divs", divs))
        self.assertIn("No unsolved", self.run_cli("--divs", "3", "--force-new"))

    def test_config_file_supplies_defaults_that_flags_override(self):
        Path(gitgud.CONFIG_FILE).write_text("# my defaults\n--handle tester\n--divs 2 --show-details\n")
        args = gitgud.parse_args(["--divs", "1"])
        self.assertEqual((args.handle, args.divs, args.show_details), ("tester", {1}, True))
        Path(gitgud.CONFIG_FILE).unlink()
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            gitgud.parse_args([])  # --handle is required without a config

    def test_invalid_divs_and_conflicting_reports_are_rejected(self):
        for args in (("--divs", "5"), ("--divs", "x"), ("--stats", "--training-stats"), ("--count", "0")):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                with redirect_stderr(io.StringIO()):
                    self.run_cli(*args)

    def test_after_first_run_only_new_submissions_are_read(self):
        self.submissions = [
            submission(problem(1700, "X", "Recent task"), 1790000000),
            submission(problem(1700, "Y", "Recent task 2"), 1790000000 - 1),
            submission(problem(1694, "E")),
        ]
        with patch.object(gitgud, "SUBMISSION_PAGE_SIZE", 2):
            self.run_cli("--active-only")
            self.assertEqual(self.api.call_count, 2)
            self.assertEqual(self.user()["last_checked"], 1790000000)
            self.api.reset_mock()
            self.submissions.insert(0, submission(problem(1700, "A", "Another task"), 1790000500))
            output = self.run_cli("--active-only")
            self.assertEqual(self.api.call_count, 1)
            self.assertIn("Unsolved problems matching your filters: 1", output)

    def test_refresh_solved_cache_rereads_history(self):
        self.submissions = [submission(problem(1700, "A", "Another task"))]
        self.run_cli("--active-only")
        self.submissions = []  # e.g. a submission was removed on Codeforces
        self.run_cli("--refresh-solved-cache", "--active-only")
        self.assertEqual(self.user()["training"]["submissions"], {})

    def test_stats_count_each_solve_once_and_respect_window(self):
        self.submissions = [
            submission(problem(1694, "E"), ROUND_START + 300),
            submission(problem(1693, "C"), ROUND_START + 200),  # shared copy: counted once
            submission(problem(1700, "A", "Another task", rating=2400), ROUND_START + 100),
            submission(problem(1700, "A", "Another task", rating=2400), ROUND_START + 400),
        ]
        output = self.run_cli("--stats")
        self.assertIn("Solved problems (all time): 2", output)
        self.assertIn("2022", output)
        self.assertIn("2300", output)
        self.assertIn("2400", output)
        with patch.object(gitgud, "now_ts", return_value=ROUND_START + 150 + 86400):
            output = self.run_cli("--stats", "--history-window", "1")
        self.assertIn("Solved problems (last 1 days): 1", output)
        self.assertIsNone(self.user()["active"], "reports must not pick a problem")

    def test_old_cache_fields_are_dropped_and_suggestions_kept(self):
        suggestion = {"picked_at": ROUND_START, "contestId": 1700, "index": "A", "name": "Another task"}
        self.save_user(solved=["1694:E"], solved_problems={}, solved_scan_complete=True, stats={},
                       history={"solved": [{"key": "1694:E"}], "suggestions": [suggestion]},
                       training={"calls": 4, "history_complete": True, "submissions": {}})
        self.run_cli("--active-only")
        user = self.user()
        self.assertEqual(user["suggestions"], [suggestion])
        for field in ("solved", "solved_problems", "solved_scan_complete", "stats", "history"):
            self.assertNotIn(field, user)
        self.assertNotIn("calls", user["training"])

    def test_training_lifecycle_survives_disk_round_trips_without_selecting_during_stats(self):
        start = ROUND_START + 1000
        with patch.object(gitgud, "now_ts", return_value=start):
            self.run_cli()
        active = self.user()["active"]
        self.submissions = [submission(active, timestamp=start + 600)]
        with patch.object(gitgud, "now_ts", return_value=start + 1800):
            output = self.run_cli("--training-stats")
        user = self.user()
        self.assertIsNone(user["active"])
        self.assertIn("median 10m 0s", output)
        self.assertNotIn("2300", output)
        self.assertEqual(len(user["suggestions"]), 1)
        self.assertEqual(len(user["training"]["sessions"]), 1)
        self.run_cli("--training-stats")
        self.assertEqual(len(self.user()["training"]["sessions"]), 1)

    def test_give_up_picks_a_new_problem_and_force_new_replaces(self):
        self.run_cli()
        first = self.user()["active"]["index"]
        output = self.run_cli("--give-up")
        self.assertIn("https://codeforces.com/contest/", output)
        self.assertNotEqual(self.user()["active"]["index"], first)
        self.run_cli("--force-new")
        sessions = self.user()["training"]["sessions"]
        self.assertEqual([s["status"] for s in sessions], ["given_up", "replaced", "active"])
        self.assertEqual(len({s["id"] for s in sessions}), 3)

    def test_duration_formats(self):
        for raw, seconds in (("45m", 2700), ("2h", 7200), ("1h30m", 5400), ("1D", 86400), ("90", 5400)):
            self.assertEqual(gitgud.parse_duration(raw), seconds)
        for raw in ("0", "0m", "", "abc", "30s", "1.5h", "-5", "m"):
            with self.subTest(raw=raw), self.assertRaises(argparse.ArgumentTypeError):
                gitgud.parse_duration(raw)

    def test_spent_is_recorded_for_the_problem_solved_or_given_up_this_run(self):
        start = ROUND_START + 1000
        with patch.object(gitgud, "now_ts", return_value=start):
            self.run_cli()
        solved = self.user()["active"]
        self.submissions = [submission(solved, timestamp=start + 7200)]
        with patch.object(gitgud, "now_ts", return_value=start + 8000):
            output = self.run_cli("--spent", "40m")
        self.assertIn(f"Recorded 40m 0s of work on {solved['contestId']}{solved['index']}", output)
        self.assertIn("https://codeforces.com/contest/", output, "a new problem is still picked")
        with patch.object(gitgud, "now_ts", return_value=start + 9000):
            output = self.run_cli("--give-up", "--spent", "10m")
        self.assertIn("given up", output)
        sessions = self.user()["training"]["sessions"]
        self.assertEqual([s.get("spent_seconds") for s in sessions], [2400, 600, None])
        self.assertNotIn("2300", output)

    def test_spent_cannot_be_combined_with_force_new(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            gitgud.parse_args(["--handle", "tester", "--spent", "1h", "--force-new"])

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
        output = self.run_cli("--active-only", "--show-topics")
        self.assertIn("Topics: graphs", output)

    def test_api_errors_exit_with_a_readable_message(self):
        self.api.side_effect = RuntimeError("handle: User with handle tester not found")
        with self.assertRaises(SystemExit) as raised:
            self.run_cli()
        self.assertIn("not found", str(raised.exception.code))
        self.assertFalse(self.cache_path.exists(), "a failed run must not write the cache")


class ApiTests(unittest.TestCase):
    def test_requests_are_spaced_without_delaying_first_or_already_spaced_call(self):
        with patch.object(gitgud, "_last_api_request_at", None):
            with patch.object(gitgud.time, "monotonic", side_effect=[100, 100.5, 102, 105, 105]):
                with patch.object(gitgud.time, "sleep") as sleep, patch.object(gitgud.requests, "get") as get:
                    get.return_value.json.return_value = {"status": "OK", "result": []}
                    for method in ("problemset.problems", "contest.list", "user.status"):
                        self.assertEqual(gitgud.get_json(method), [])
                    sleep.assert_called_once_with(1.5)
                    self.assertEqual(get.call_count, 3)

    def test_failed_status_reports_codeforces_comment(self):
        with patch.object(gitgud, "_last_api_request_at", None), patch.object(gitgud.requests, "get") as get:
            get.return_value.status_code = 400
            get.return_value.json.return_value = {"status": "FAILED", "comment": "handle: not found"}
            with self.assertRaisesRegex(RuntimeError, "handle: not found"):
                gitgud.get_json("user.status")


if __name__ == "__main__":
    unittest.main()
