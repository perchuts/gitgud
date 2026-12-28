"""Offline mashup tests with temporary practice data, the real CLI and mocked Codeforces calls."""

import copy
import hashlib
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from itertools import product
from pathlib import Path
from unittest.mock import patch

import requests

import gitgud
import gitgud_core
import gitgud_mashup_cli
import gitgud_mashup as mashup
import gitgud_training as training

ROUND = 1675209600  # 2023
START = 1767222000  # public resubmissions will fall in a different year
GYM = 789123
NAME = "Secret title"
TAG = "secret topic"


def problem(cid, index="F1", rating=1700, name=None):
    return {"contestId": cid, "index": index, "type": "PROGRAMMING",
            "name": name or f"{NAME} {cid} {index}", "rating": rating, "tags": [TAG]}


def contest(cid, division="1", number=None, at=None):
    return {"id": cid, "name": f"Codeforces Round {number or cid} (Div. {division})",
            "startTimeSeconds": at or ROUND + cid, "durationSeconds": 7200}


def submission(identifier, p, verdict="OK", handle="tester", mode="PRACTICE", at=ROUND, start=None):
    author = {"participantType": mode, "members": [{"handle": handle}]}
    result = {"id": identifier, "contestId": p["contestId"], "problem": p, "author": author,
              "creationTimeSeconds": at, "verdict": verdict}
    if start is not None:
        author["startTimeSeconds"] = start
        result["relativeTimeSeconds"] = at - start
    return result


def row(handle, score, results, start=START, mode="VIRTUAL", rank=1):
    party = {"participantType": mode, "members": [{"handle": handle}]}
    if start is not None:
        party["startTimeSeconds"] = start
    return {"party": party, "rank": rank, "points": score, "penalty": 14, "problemResults": results}


class Terminal(io.StringIO):
    """Standard output as an interactive terminal would report it."""
    def isatty(self):
        return True


def result(points=0, at=None, rejected=0):
    r = {"points": points, "rejectedAttemptCount": rejected, "type": "FINAL"}
    if at is not None:
        r["bestSubmissionTimeSeconds"] = at
    return r


class MashupCase(unittest.TestCase):
    """A temporary user and catalog, and a mocked Codeforces. It has no tests of its own."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.patch(patch.multiple(gitgud_core, CONFIG_FILE=self.root / "config", USER_CACHE=self.root / "solved.json",
                                  CATALOG_CACHE=self.root / "catalog.json", NOTES_FILE=self.root / "data/notes.json"))
        self.patch(patch.dict(os.environ, GITGUD_CF_KEY="key-for-mock-api", GITGUD_CF_SECRET="not-a-real-secret"))
        self.now = START - 86400
        self.patch(patch.object(gitgud_core, "now_ts", side_effect=lambda: self.now))
        self.browser = self.patch(patch.object(gitgud_mashup_cli.webbrowser, "open", return_value=True))
        self.api = self.patch(patch.object(gitgud_core, "get_json", side_effect=self.respond))
        self.path = self.root / "data/mashups.json"
        gitgud_core.CONFIG_FILE.write_text("--handle Tester\n--no-progress\n")
        self.contests = [contest(cid) for cid in range(501, 513)]
        self.problems = [problem(c["id"], rating=rating) for c, rating in
                         zip(self.contests, [1500, 1800, 2100, 2200, 2500, 2900] * 2)]
        self.histories = {}
        self.native = []
        self.rounds = {}
        self.save_catalog()

    def patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def save_catalog(self):
        stats = [{"contestId": p["contestId"], "index": p["index"], "solvedCount": 998877} for p in self.problems]
        training.save_json(gitgud_core.CATALOG_CACHE, {"updated_at": self.now, "contests": self.contests,
                                                "problemset": {"problems": self.problems, "problemStatistics": stats}})

    def respond(self, method, params=None, verbose=False):
        if method == "user.status":
            batch = self.histories.get(params["handle"].lower(), [])
        elif method in ("contest.standings", "contest.ratingChanges") and params["contestId"] != GYM:
            self.assertEqual(set(params), {"contestId"})
            return self.rounds[params["contestId"]][method]
        else:
            self.assertIn("apiSig", params)
            self.assertNotIn("includeSources", params)
            self.assertNotIn("asManager", params)
            if method == "contest.list":
                self.assertEqual(params["gym"], "true")
                return self.gyms
            self.assertEqual(params["contestId"], GYM)
            if method == "contest.standings":
                self.assertEqual(params["showUnofficial"], "true")
                return self.standings
            self.assertEqual(method, "contest.status")
            batch = self.native
        start = params["from"] - 1
        return batch[start:start + params["count"]]

    def cli(self, *args, terminal=False):
        with redirect_stdout(Terminal() if terminal else io.StringIO()) as out, \
                redirect_stderr(io.StringIO()) as err:
            gitgud.main(args)
        return out.getvalue() + err.getvalue()

    def run_mashup(self, *args):
        return self.cli("mashup", *args)

    def records(self):
        return json.loads(self.path.read_text())["mashups"]

    def latest(self):
        return self.records()[-1]

    def saved_report(self):
        return self.latest()["reports"]["tester"]

    def user(self):
        return gitgud_core.load_json(gitgud_core.USER_CACHE)["tester"]

    def assert_blind(self, output):
        self.assertNotRegex(output, r"\b(998877|1500|2900)\b")
        for detail in (TAG, NAME, "Codeforces Round", "F1", "#gitgud=",
                       "key-for-mock-api", "not-a-real-secret"):
            self.assertNotIn(detail, output)

    def prepare_native(self, *args):
        self.run_mashup("--preset", "four", "--duration", "105", "--no-open", "--seed", "27", *args)
        record = self.latest()
        c = {"id": GYM, "name": record["manifest"]["name"], "startTimeSeconds": START - 120000,
             "durationSeconds": 6300, "phase": "FINISHED", "type": "ICPC"}
        self.gyms = [{"id": GYM + 1, "name": "something else"}, c]
        self.standings = {
            "contest": c, "problems": [{**p, "contestId": GYM, "index": letter}
                                       for letter, p in record["originals"].items()],
            "rows": [row("TESTER", 2, [result(1, 300, 1), result(0, None, 1), result(1, 900), result()]),
                     row("Peer", 1, [result(1, 1400)] + [result()] * 3, rank=2)]
        }
        self.native = [self.event(80, "D", 6600, mode="PRACTICE"), self.event(70, "B", 6300),
                       self.event(60, "B", 1500, handle="Peer"), self.event(50, "C", 900),
                       self.event(40, "B", 360, "TIME_LIMIT_EXCEEDED"), self.event(30, "A", 300),
                       self.event(20, "A", 120, "WRONG_ANSWER"), self.event(10, "A", 60, "COMPILATION_ERROR"),
                       self.event(8, "D", 60, start=START - 9000)]
        self.now = START + 9000
        self.api.reset_mock()
        return record

    def no_upsolves(self):
        """The fixture's accepted Gym submissions to B and D after the end become wrong answers."""
        for s in self.native[:2]:
            s["verdict"] = "WRONG_ANSWER"

    def event(self, identifier, letter, elapsed, verdict="OK", start=START, mode="VIRTUAL", handle="tester"):
        return submission(identifier, problem(GYM, letter), verdict, handle, mode, start + elapsed, start)


class MashupTests(MashupCase):
    # --- generation, profiles and transfer -----------------------------------

    def test_default_browser_transfer_does_not_leak_details_and_persists_first(self):
        links = []

        def browser(url, new):
            self.assertTrue(self.path.exists())
            self.assertTrue(all(name not in os.environ for name in gitgud_core.AUTH_ENV))
            links.append(url)
            return False

        self.browser.side_effect = browser
        output = self.run_mashup("--seed", "83172")
        self.assertEqual(os.environ["GITGUD_CF_SECRET"], "not-a-real-secret")
        self.assert_blind(output)
        self.assertIn("gitgud mashup open", output)
        record = self.latest()
        self.assertEqual(record["seed"], 83172)
        self.assertFalse(record["reports"])
        self.assertIsNone(record["contest_id"])
        self.assertEqual(record["preset"], "trio")
        self.assertEqual(record["parameters"]["ranges"], [[1400, 1700], [1700, 2100], [1800, 2200]])
        self.assertEqual(record["created_at"], self.now)
        self.assertEqual(record["parameters"]["from_year"], 2022)
        self.assertTrue(links[0].startswith(mashup.CREATOR + "#gitgud="))
        self.assertRegex(links[0].split("=")[1], "^[a-zA-Z0-9_-]+$")
        manifest = mashup.decode_manifest(links[0])
        self.assertEqual(manifest, record["manifest"])
        self.assertEqual(manifest["durationMinutes"], 105)
        self.assertEqual([p["letter"] for p in manifest["problems"]], list("ABC"))
        self.assertEqual(set(manifest), {"id", "v", "durationMinutes", "name", "problems"})
        self.assertNotIn("tester", json.dumps(manifest))
        self.assert_blind(self.run_mashup("--list") + self.run_mashup("status") + self.run_mashup("open"))
        self.assertEqual(links, [links[0], links[0]])
        self.assertEqual(self.api.call_count, 1)
        self.assertNotIn("active", self.user())
        self.assertEqual(self.user()["training"]["sessions"], [])

    def test_four_seed_is_deterministic_with_unchanged_pool_and_reversed_catalog(self):
        original = self.run_mashup("--preset", "four", "--seed", "495", "--no-open")
        self.assertIn("150 min", original)
        first = self.latest()
        self.assertEqual(len(first["originals"]), 4)
        self.assertEqual(first["parameters"]["ranges"], [[1400, 1700], [1700, 2100], [1900, 2200], [2100, 2400]])
        self.path.rename(self.root / "other-history.json")
        self.problems.reverse()
        self.save_catalog()
        self.run_mashup("--preset", "four", "--seed", "495", "--duration", "120", "--no-open")
        second = self.latest()
        self.assertEqual(second["manifest"]["durationMinutes"], 120)
        self.assertNotEqual(first["manifest"]["id"], second["manifest"]["id"])
        self.assertEqual(first["manifest"]["problems"], second["manifest"]["problems"])
        for (lo, hi), p in zip(mashup.PRESETS["four"][1], first["originals"].values()):
            self.assertTrue(lo <= p["rating"] <= hi)
        self.browser.assert_not_called()

    def test_custom_profile_and_overlapping_slots_keep_order(self):
        gitgud_core.CONFIG_FILE.write_text("--handle Tester\n--define-preset small:52:2000-2100,1500-1500\n"
                                      "--min-rating 3000 --max-rating 3200\n"
                                      "[fast]\n--preset small --duration 47 --no-preserve-unseen\n")
        self.run_mashup("--profile", "fast", "--no-open", "--duration", "43")
        record = self.latest()
        self.assertEqual(record["manifest"]["durationMinutes"], 43)
        self.assertEqual([p["rating"] for p in record["originals"].values()], [2100, 1500])
        self.assertEqual(record["parameters"]["profile"], "fast")
        self.assertFalse(record["parameters"]["preserve_unseen"])
        self.cli("stats", "--profile", "fast")
        self.assertEqual(gitgud.parse_args(["mashup", "--profile", "fast"]).duration, 47)

    def test_matching_leaves_only_feasible_slot_for_later_letter(self):
        self.problems = [problem(501, rating=1800), problem(502, rating=1700)]
        self.save_catalog()
        self.histories["tester"] = [submission(3, problem(501, "A"), "WRONG_ANSWER")]
        self.run_mashup("--define-preset", "two:15:1600-1800,1800-1800", "--preset", "two", "--no-open")
        self.assertEqual([p["contestId"] for p in self.latest()["manifest"]["problems"]], [502, 501])

    def test_matching_preserves_fresh_round_if_touched_assignment_exists(self):
        self.problems = [problem(501, rating=1800), problem(502, rating=1700), problem(503, rating=1800)]
        self.save_catalog()
        self.histories["tester"] = [submission(1, problem(501, "A")), submission(2, problem(502, "A"))]
        self.run_mashup("--define-preset", "two:15:1600-1800,1800-1800", "--preset", "two", "--seed", "1")
        self.assertEqual([p["contestId"] for p in self.latest()["manifest"]["problems"]], [502, 501])

    def test_no_duplicates_even_for_shared_divisions_or_duplicate_catalog_entries(self):
        self.contests = [contest(501, "1"), contest(502, "2", 501, ROUND + 501)]
        a, b = problem(501, "A", name="Shared"), problem(502, "C", name="Shared")
        self.problems = [a, a, b]
        self.save_catalog()
        with self.assertRaisesRegex(SystemExit, "not enough distinct"):
            self.run_mashup("--define-preset", "two:15:1600-1800,1500-1900", "--preset", "two")
        self.browser.assert_not_called()
        self.assertFalse(self.path.exists())
        self.assertEqual(self.cli("--min-rating", "1700", "--count", "2").count("https://"), 1)

    def test_year_and_division_filters_exclude_out_of_range(self):
        self.contests = [contest(501, "1", at=ROUND - 3 * 365 * 86400), contest(502, "2"), contest(503)]
        self.problems = [problem(c["id"]) for c in self.contests]
        self.save_catalog()
        self.run_mashup("--preset", "one", "--define-preset", "one:57:1700-1700", "--divs", "1", "--no-open")
        self.assertEqual(self.latest()["originals"]["A"]["contestId"], 503)
        with self.assertRaisesRegex(SystemExit, "not enough distinct"):
            self.run_mashup("--preset", "one", "--define-preset", "one:57:1700-1700", "--divs", "2",
                            "--to-year", "2022")
        self.assertEqual(len(self.records()), 1)

    def test_shared_histories_attempts_active_skips_and_notes_are_excluded(self):
        self.contests.append(contest(801, "2", 501, ROUND + 501))
        self.problems = [problem(n) for n in range(501, 509)]
        self.save_catalog()
        alias = problem(801, "G", name=self.problems[0]["name"])
        self.histories["peer"] = [submission(9, alias, "WRONG_ANSWER", "Peer"),
                                  submission(10, self.problems[1], "TESTING", "Peer")]
        self.histories["tester"] = [submission(11, self.problems[2])]
        active = {**self.problems[3], "picked_at": ROUND, "session_id": "independent"}
        sessions = [{"problem": self.problems[4], "id": "skipped", "started_at": ROUND, "ended_at": ROUND + 20,
                     "status": "replaced"}]
        training.save_json(gitgud_core.USER_CACHE, {"tester": {"active": active, "training": {"sessions": sessions}},
                                              "peer": {"suggestions": [self.problems[5]]}})
        training.save_json(gitgud_core.NOTES_FILE, {"peer": {"sessions": {"old": {"problem": self.problems[6]}}}})
        args = ["--handles", "tester,Peer,PEER", "--define-preset", "one:10:1700-1700", "--preset", "one"]
        self.run_mashup(*args)
        self.assertEqual(self.latest()["handles"], ["tester", "peer"])
        self.assertEqual(self.latest()["originals"]["A"]["contestId"], 508)
        self.assertEqual(self.user()["active"], active)
        self.assertEqual(self.user()["training"]["sessions"], sessions)
        self.assertEqual(self.api.call_count, 2)
        self.browser.assert_called_once()
        self.assertNotIn("peer", json.dumps(self.latest()["manifest"]))
        with self.assertRaisesRegex(SystemExit, "not enough distinct"):
            self.run_mashup(*args)
        with self.assertRaisesRegex(SystemExit, "not enough distinct"):
            self.run_mashup("--handle", "Peer", "--define-preset", "one:10:1700-1700", "--preset", "one",
                            "--divs", "3")
        self.assertIn(self.latest()["manifest"]["id"], self.run_mashup("status", "--handle", "peer"))

    def test_preservation_uses_other_division_then_falls_back_for_count_and_smart(self):
        self.contests.append(contest(801, "2", 501, ROUND + 501))
        self.problems = [problem(501, "B", name="Shared"), problem(501, "D"), problem(502, "C")]
        self.histories["tester"] = [submission(12, problem(801, "F", name="Shared"))]
        self.save_catalog()
        for smart in ([], ["--smart"]):
            output = self.cli("--min-rating", "1700", "--count", "2", *smart)
            self.assertLess(output.index("501D"), output.index("502C"))
            self.assertNotIn("501B", output)
            gitgud_core.USER_CACHE.unlink()
        opts = ["--define-preset", "one:10:1700-1700", "--preset", "one", "--no-open"]
        self.run_mashup(*opts)
        self.assertEqual(self.latest()["originals"]["A"]["contestId"], 501)
        self.run_mashup(*opts)
        self.assertEqual(self.latest()["originals"]["A"]["contestId"], 502)
        self.assertIn("No unsolved", self.cli("--min-rating", "1700"))

    def test_reservation_survives_cache_reset_and_includes_shared_counterpart(self):
        self.contests.append(contest(801, "2", 501, ROUND + 501))
        self.problems = [problem(501, "B", name="Shared"), problem(801, "E", name="Shared")]
        self.save_catalog()
        self.run_mashup("--handles", "Peer", "--define-preset", "one:10:1700-1700", "--preset", "one", "--divs", "1")
        gitgud_core.USER_CACHE.unlink()
        self.assertIn("No unsolved", self.cli("--min-rating", "1700", "--handle", "Peer", "--divs", "2"))
        self.assertIn("801E", self.cli("--min-rating", "1700", "--handle", "Other", "--divs", "2"))

    def test_export_import_idempotence_and_recovery_of_old_selection_without_api(self):
        self.run_mashup("--seed", "4", "--no-open")
        first = self.latest()
        local_id = first["manifest"]["id"]
        self.run_mashup("--no-open", "--seed", "5")
        self.api.reset_mock()
        path = self.root / "transfer.json"
        self.run_mashup("export", str(path), "--id", local_id)
        self.assertEqual(json.loads(path.read_text()), first["manifest"])
        self.assertNotIn(NAME, path.read_text())
        with self.assertRaisesRegex(SystemExit, "already exists"):
            self.run_mashup("export", str(path))
        self.assertIn("F1", self.run_mashup("manual", "--id", local_id))
        self.path.rename(self.root / "old.json")
        for _ in range(2):
            self.run_mashup("import", str(path))
        self.assertEqual(len(self.records()), 1)
        self.assertEqual(self.latest()["manifest"], first["manifest"])
        self.run_mashup("open")
        self.assertEqual(mashup.decode_manifest(self.browser.call_args.args[0]), first["manifest"])
        self.api.assert_not_called()

    def test_offline_import_checks_equivalence_in_the_cached_catalog(self):
        self.contests.append(contest(801, "2", 501, ROUND + 501))
        self.problems.append(problem(801, "G", name=self.problems[0]["name"]))
        self.save_catalog()
        local_id = "bc0123456789abcd"
        manifest = {"id": local_id, "v": 1, "name": "gitgud " + local_id, "durationMinutes": 75,
                    "problems": [{"letter": "A", "contestId": 501, "index": "F1"},
                                 {"letter": "B", "contestId": 801, "index": "G"}]}
        path = self.root / "shared.json"
        path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(SystemExit, "two copies"):
            self.run_mashup("import", str(path))
        self.assertFalse(self.path.exists())
        self.api.assert_not_called()

    def test_process_restart_preserves_the_selection_notes_and_report(self):
        self.prepare_native()
        self.save_catalog()
        data = self.root / "separate" / "gitgud"
        data.mkdir(parents=True)
        home = self.root / "home"
        env = {**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(self.root / "separate"),
               "XDG_DATA_HOME": str(self.root / "separate"), "XDG_CACHE_HOME": str(home / ".cache")}
        (data / "config").write_text("--handle Tester --no-progress\n")
        cache = home / ".cache/gitgud"
        cache.mkdir(parents=True)
        (cache / "catalog_cache.json").write_bytes(gitgud_core.CATALOG_CACHE.read_bytes())
        training.save_json(data / "responses.json", {"contest.list": self.gyms, "contest.standings": self.standings,
                                                     "contest.status": self.native, "user.status": []})
        transfer = self.root / "blind.json"
        self.run_mashup("export", str(transfer))
        script = """
import json
import os
from pathlib import Path
import gitgud
import gitgud_core
responses = json.loads(Path(gitgud_core.CONFIG_FILE).with_name("responses.json").read_text())
gitgud_core.get_json = lambda method, params=None, verbose=False: responses[method]
gitgud_core.now_ts = lambda: int(os.environ["TEST_NOW"])
gitgud.main()
"""
        def execute(*args, now=START + 9000):
            return subprocess.run([sys.executable, "-c", script, *args], env={**env, "TEST_NOW": str(now)},
                                  cwd=Path(gitgud.__file__).parent, text=True,
                                  capture_output=True, check=True, timeout=10).stdout

        execute("mashup", "import", str(transfer))
        execute("mashup", "note", "D", "switching back", now=START + 65)
        output = execute("mashup", "report")
        self.assertIn("| 1:05 | D | Note | switching back", output)
        self.assertIn("Solved 2/4", output)
        training.save_json(data / "responses.json", {"user.status": []})
        self.assertEqual(output, execute("mashup", "report", "--offline"))
        self.assertIn("(all time): 4", execute("solved"))  # A and C in the contest, B and D upsolved

    def test_reject_bad_inputs_and_preserve_unreadable_history(self):
        for args in (["attach", "0"], ["report", "more"], ["--list", "note"], ["--benchmark"],
                     ["--handles", "a,,b"], ["--duration", "0"], ["--preset", "missing"],
                     ["--define-preset", "broken:1:2100-2000"], ["report", "--benchmark-range", "bad"],
                     ["note", "B", "a", "b", "c"], ["status", "--no-benchmark"],
                     ["status", "--format", "markdown"], ["report", "--format", "html"]):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                self.run_mashup(*args)
        self.path.parent.mkdir(parents=True)
        self.path.write_text("corrupt")
        with self.assertRaisesRegex(SystemExit, "can't read mashups"):
            self.run_mashup()
        self.assertEqual(self.path.read_text(), "corrupt")
        self.api.assert_not_called()

    def test_manifest_validation_catches_malformed_letters_ids_duration_and_extras(self):
        self.run_mashup("--no-open")
        valid = self.latest()["manifest"]
        self.assertEqual(mashup.decode_manifest(mashup.encode_manifest(valid)), valid)
        for changes in ({"v": 2}, {"v": True}, {"id": "?"}, {"name": "other"}, {"durationMinutes": 0},
                        {"durationMinutes": True}, {"problems": []}, {"key": "unknown"}, {"problems": [{}]}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                mashup.decode_manifest(json.dumps({**valid, **changes}))
        for changes in ({"letter": "C"}, {"index": "B?x=1"}, {"contestId": -1}, {"contestId": True},
                        {"rating": 2100}, {**valid["problems"][1], "letter": "A"}):
            invalid = copy.deepcopy(valid)
            invalid["problems"][0].update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                mashup.encode_manifest(invalid)
        for text in ("x", "%%%%%%", "a" * 20000, "{", "[]", "NOT-valid"):
            with self.assertRaises(ValueError):
                mashup.decode_manifest(text)

    # --- native results and durable practice mapping -------------------------

    def test_discovery_report_virtual_clock_notes_and_offline_replay(self):
        before = self.prepare_native("--handles", "Tester,Peer")
        self.now = START + 180
        self.run_mashup("note", "b", "  switching  |  from A ")
        self.api.assert_not_called()
        self.assertEqual(self.latest(), before)
        self.assertEqual(self.user()["training"]["sessions"], [])
        self.assertIn("No", self.cli("notes"))
        self.now = START + 9000
        output = self.run_mashup("report", "--no-benchmark")
        self.assert_blind(output)
        self.assertEqual([c.args[0] for c in self.api.call_args_list],
                         ["contest.list", "contest.standings", "contest.status"])
        self.assertEqual(self.latest()["contest_id"], GYM)
        saved = self.saved_report()
        self.assertEqual(saved["started_at"], START)
        self.assertEqual(saved["duration_seconds"], 6300)
        self.assertTrue(saved["finished"])
        self.assertFalse(saved["pending"])
        self.assertEqual(saved["score"], 2)
        self.assertEqual(saved["problems"]["A"]["first_submission_at"], START + 60)
        self.assertEqual(saved["problems"]["A"]["solved_at"], START + 300)
        self.assertEqual(saved["problems"]["A"]["unsuccessful"], 2)
        self.assertEqual(saved["problems"]["A"]["failed_attempts"], 1)
        self.assertEqual([s["id"] for s in saved["submissions"]], [10, 20, 30, 40, 50])
        self.assertIn("Solved 2/4", output)
        self.assertIn("| A | 5:00 | 5:00 | 1 (3:00 to fix) |", output)
        self.assertIn("| B | unsolved | — | 1 (first at 6:00) |", output)
        self.assertIn("| C | 15:00 | 10:00 | 0 |", output, "10 minutes after A")
        self.assertIn("| D | no submissions | — | 0 |", output)
        self.assertIn("1:30:00 left for B, D after the last AC.", output)
        self.assertIn("· tester · finished", output, "a shared mashup says whose report it is")
        for noise in ("Codeforces score", "synced", before["manifest"]["id"]):
            self.assertNotIn(noise, output)
        self.assertIn("peer | virtual", output)
        self.assertIn(r"| 3:00 | B | Note | switching \| from A", output)
        self.assertLess(output.index("| CE |"), output.index("| WA |"))
        self.assertLess(output.index("| WA |"), output.index("| B | Note"))
        self.assertLess(output.index("| B | Note"), output.index("| AC |"))
        self.assertEqual([s["id"] for s in saved["later_submissions"]], [70, 80])
        self.assertIn("| B | upsolved (mashup) | 1:45:00 | 0:00 | 1 |", output)
        self.assertIn("| 1:50:00 | 5:00 | D | mashup | AC |", output)
        self.api.reset_mock()
        self.assertEqual(self.run_mashup("report", "--no-benchmark", "--offline"), output)
        self.assertEqual(self.run_mashup("report", "--no-benchmark"), output)
        self.assertIn("finished", self.run_mashup("status"))
        self.api.assert_not_called()
        self.assertNotIn("key-for-mock-api", self.path.read_text())
        self.assertNotIn("not-a-real-secret", self.path.read_text())

    def test_no_ambiguous_auto_attachment_and_manual_recovery(self):
        self.prepare_native()
        self.gyms.append({**self.standings["contest"], "id": GYM + 1})
        with self.assertRaisesRegex(SystemExit, "attach CONTEST_ID"):
            self.run_mashup("report", "--no-benchmark")
        self.assertIsNone(self.latest()["contest_id"])
        self.api.reset_mock()
        self.run_mashup("attach", str(GYM))
        self.api.assert_not_called()
        self.run_mashup("report", "--no-benchmark")
        self.assertEqual(self.api.call_count, 2)
        with self.assertRaisesRegex(SystemExit, "can't change"):
            self.run_mashup("attach", str(GYM + 1))
        with self.assertRaisesRegex(SystemExit, "already attached"):
            self.run_mashup("open")

    def test_native_credit_waits_for_the_actual_submission_time_and_id(self):
        self.prepare_native()
        accepted = self.native.pop(3)
        output = self.run_mashup("report")
        self.assertIn("Solved 2/4", output)
        self.assertIn("C | solved, no time yet | — | —", output)
        self.assertTrue(self.saved_report()["pending"])
        self.assertIsNone(self.saved_report()["problems"]["C"]["solved_at"])
        self.native.insert(3, accepted)
        self.assertIn("C | 15:00 | 10:00 | 0", self.run_mashup("report"))
        self.assertFalse(self.saved_report()["pending"])

    def test_details_are_separate_opt_ins_only_after_time_expires(self):
        self.prepare_native()
        self.now = START + 1500
        self.assert_blind(self.run_mashup("report", "--show-details", "--show-topics"))
        self.now = START + 7500
        details = self.run_mashup("report", "--show-details")
        self.assertIn("solvers 998877", details)
        self.assertNotIn(TAG, details)
        topics = self.run_mashup("report", "--show-topics")
        self.assertIn(TAG, topics)
        self.assertNotIn("solvers", topics)
        self.assert_blind(self.run_mashup("report"))

    def test_native_order_and_title_are_validated_before_status_requests(self):
        self.prepare_native()
        self.standings["problems"][0]["name"] = "Unexpected"
        with self.assertRaisesRegex(SystemExit, "doesn't match"):
            self.run_mashup("report")
        self.standings["problems"].reverse()
        with self.assertRaisesRegex(SystemExit, "letters"):
            self.run_mashup("report")
        self.assertEqual(self.latest()["reports"], {})
        self.assertNotIn("contest.status", [c.args[0] for c in self.api.call_args_list])

    def test_pending_and_live_reports_refresh_only_until_final(self):
        self.prepare_native()
        self.now = START + 2000
        self.run_mashup("report", "--no-benchmark")
        self.assertFalse(self.saved_report()["finished"])
        with self.assertRaisesRegex(SystemExit, "wait for"):
            self.run_mashup("resubmit")
        self.now += 9000
        self.native[4]["verdict"] = "TESTING"
        output = self.run_mashup("report", "--no-benchmark")
        self.assertTrue(self.saved_report()["pending"])
        self.assertIn("provisional", output)
        self.assertIn("synced", output)
        self.assertEqual(self.saved_report()["problems"]["B"]["unsuccessful"], 0)
        with self.assertRaisesRegex(SystemExit, "judging"):
            self.run_mashup("report", "--benchmark")
        self.native[4]["verdict"] = "OK"
        self.standings["rows"][0]["problemResults"][1] = result(1, 360)
        self.standings["rows"][0]["points"] = 3
        self.assertIn("Solved 3/4", self.run_mashup("report", "--no-benchmark"))
        self.assertFalse(self.saved_report()["pending"])
        self.api.reset_mock()
        self.run_mashup("report", "--no-benchmark")
        self.api.assert_not_called()
        self.run_mashup("report", "--no-benchmark", "--refresh")
        self.assertEqual(self.api.call_count, 2)

    def test_solving_everything_finishes_the_mashup_before_the_clock(self):
        self.prepare_native()
        self.now = START + 2700  # an hour left
        self.native = [s for s in self.native if s["id"] <= 60]
        self.native[:0] = [self.event(66, "D", 2600, "TESTING"), self.event(65, "B", 1800)]
        own = self.standings["rows"][0]
        own["points"], own["problemResults"][1] = 3, result(1, 1800, 1)
        self.run_mashup("report", "--no-benchmark")
        self.assertFalse(self.saved_report()["finished"], "D is still being judged")
        with self.assertRaisesRegex(SystemExit, "solve every problem"):
            self.run_mashup("resubmit")

        self.native[0]["verdict"] = "OK"
        own["points"], own["problemResults"][3] = 4, result(1, 2600)
        output = self.run_mashup("report", "--no-benchmark")
        self.assertTrue(self.saved_report()["finished"])
        self.assertIn("finished, all solved with 1:01:40 left", output)
        self.assertIn("Solved 4/4", output)
        self.assertNotIn("Upsolves", output)
        self.assert_blind(output)
        self.assertIn("finished", self.run_mashup("status"))
        self.assertIn("solvers 998877", self.run_mashup("report", "--no-benchmark", "--show-details"))
        self.assertIn("Accepted solution", self.run_mashup("resubmit"))
        self.api.reset_mock()
        self.assertEqual(self.run_mashup("report", "--no-benchmark"), output)
        self.api.assert_not_called()

    def test_official_start_fallback_native_duration_and_paginated_submissions(self):
        self.prepare_native()
        self.standings["contest"].update(startTimeSeconds=START, durationSeconds=500)
        own = self.standings["rows"][0]
        own["party"] = row("tester", 0, [], start=None, mode="CONTESTANT")["party"]
        own["points"] = 437
        own["problemResults"][2] = result()
        for s in self.native:
            if s["author"]["participantType"] == "VIRTUAL":
                s["author"]["participantType"] = "CONTESTANT"
        with patch.object(gitgud_core, "SUBMISSION_PAGE_SIZE", 3):
            self.run_mashup("report")
        self.assertEqual(self.saved_report()["score"], 437)
        shown = self.run_mashup("report")
        self.assertIn("Codeforces score 437", shown)
        self.assertIn("· contestant · ", shown)
        self.assertEqual(self.saved_report()["duration_seconds"], 500)
        self.assertEqual(self.saved_report()["started_at"], START)
        self.assertEqual([s["id"] for s in self.saved_report()["submissions"]], [10, 20, 30, 40])
        self.assertEqual([c.args[1]["from"] for c in self.api.call_args_list if c.args[0] == "contest.status"],
                         [1, 4, 7, 10])

    def test_derive_virtual_start_and_reject_team_and_practice_only(self):
        self.prepare_native()
        self.native.pop()
        self.standings["rows"][0]["party"].pop("startTimeSeconds")
        for s in self.native:
            s["author"].pop("startTimeSeconds")
        self.run_mashup("report")
        self.assertEqual(self.saved_report()["started_at"], START)
        snapshot = self.saved_report()
        for fields in ({"teamId": 12}, {"participantType": "PRACTICE"}):
            self.standings["rows"][0]["party"] = {"members": [{"handle": "tester"}],
                                                 "participantType": "VIRTUAL", **fields}
            with self.assertRaisesRegex(SystemExit, "no timed solo"):
                self.run_mashup("report", "--refresh")
            self.assertEqual(self.saved_report(), snapshot)

    def test_native_and_public_ac_count_once_keep_training_and_first_ac_time(self):
        record = self.prepare_native()
        self.run_mashup("report")
        self.save_catalog()
        saved_bytes = self.path.read_bytes()
        self.histories["tester"] = self.native[3:8]  # the same native IDs are also visible via user.status
        solved = self.cli("solved")
        self.assertIn("(all time): 4", solved)
        self.assertIn("| 2025-12 | 2 |", solved)  # A and C in the contest
        self.assertIn("| 2026-01 | 2 |", solved)  # B and D upsolved in the Gym
        topics = self.cli("topics", "--min-rating", "1000", "--max-rating", "3500")
        self.assertIn("| secret topic | 0.50 | 3 |", topics)
        self.assertIn("No tracked sessions yet", self.cli("stats"))
        self.assertIn("No solo virtual contests", self.cli("vc"))
        native_problem = self.user()["training"]["submissions"]["30"]["problem"]
        self.assertEqual(native_problem["contestId"], GYM)
        source = record["originals"]["A"]
        code = f"{source['contestId']}{source['index']}"
        self.assertIn("already solved", self.cli("start", code))
        self.histories["tester"].insert(0, submission(91, source, at=START + 8640))
        self.assertEqual(self.cli("solved"), solved)
        self.assertEqual(self.cli("topics", "--min-rating", "1000", "--max-rating", "3500"), topics)
        self.assertIn("Not logged", self.cli("log", code))
        self.assertEqual(self.path.read_bytes(), saved_bytes)
        gitgud_core.USER_CACHE.unlink()
        self.histories["tester"] = self.histories["tester"][:1]
        self.assertEqual(self.cli("solved", "--refresh-solved-cache"), solved)
        self.assertEqual(self.cli("topics", "--min-rating", "1000", "--max-rating", "3500"), topics)

    def test_raw_attached_mashup_submissions_map_before_a_report(self):
        record = self.prepare_native()
        self.run_mashup("attach", str(GYM))
        self.histories["tester"] = [self.event(30, "A", 360)]
        self.histories["tester"][0]["problem"].pop("contestId")
        self.save_catalog()
        p = record["originals"]["A"]
        self.assertIn("already solved", self.cli("start", f"{p['contestId']}{p['index']}"))
        self.assertIn("Not logged", self.cli("log", f"{p['contestId']}{p['index']}"))
        self.assertIn("Tracked virtual contests: 0", self.cli("vc", "--list"))
        self.assertTrue(all(c.args[0] == "user.status" for c in self.api.call_args_list))

    def test_public_ac_logged_before_attachment_is_not_a_second_training_observation(self):
        record = self.prepare_native()
        self.save_catalog()
        a = record["originals"]["A"]
        self.histories["tester"] = [submission(90, a, at=START + 8640)]
        self.assertIn("Logged", self.cli("log", f"{a['contestId']}{a['index']}", "hard"))
        before = self.user()["training"]["sessions"]
        self.run_mashup("report")
        topics = self.cli("topics", "--min-rating", "1000", "--max-rating", "3500")
        self.assertIn("| secret topic | 0.50 | 3 |", topics)
        self.assertIn("No tracked sessions yet", self.cli("stats"))
        self.assertEqual(self.user()["training"]["sessions"], before)

    def test_later_final_user_status_verdict_survives_pending_native_snapshot(self):
        self.prepare_native()
        self.no_upsolves()
        self.native[4]["verdict"] = "TESTING"
        self.run_mashup("report")
        self.save_catalog()
        self.assertIn("(all time): 2", self.cli("solved"))
        self.histories["tester"] = [{**self.native[4], "verdict": "OK"}]
        self.assertIn("(all time): 3", self.cli("solved"))
        self.assertTrue(self.saved_report()["pending"])
        self.assertIn("provisional", self.run_mashup("report", "--offline"))

    def test_resubmit_only_lists_missing_public_ac_and_opens_pages_on_request(self):
        record = self.prepare_native()
        self.no_upsolves()
        self.native.insert(3, self.event(52, "A", 901))  # first AC still wins
        self.save_catalog()
        self.histories["tester"] = [self.event(50, "C", 900), self.event(30, "A", 300)]
        output = self.run_mashup("resubmit")
        self.assertIn(f"/gym/{GYM}/submission/30", output)
        self.assertNotIn("/submission/52", output)
        self.assertIn(f"/gym/{GYM}/submission/50", output)
        self.browser.assert_not_called()
        saved = self.path.read_bytes()
        a, c = (record["originals"][letter] for letter in ("A", "C"))
        self.contests.append(contest(888, "2", a["contestId"], ROUND + a["contestId"]))
        other_division = problem(888, "E", name=a["name"])
        self.save_catalog()
        self.histories["tester"].insert(0, submission(100, other_division, at=START + 8400))
        self.histories["tester"].insert(0, submission(101, c, "WRONG_ANSWER", at=START + 8500))
        self.api.reset_mock()
        output = self.run_mashup("resubmit", "--open")
        self.assertNotIn("/submission/30", output)
        original = f"https://codeforces.com/problemset/submit/{c['contestId']}/{c['index']}"
        self.assertIn(original, output)
        self.assertEqual([c.args[0] for c in self.api.call_args_list], ["user.status"])
        self.assertEqual([c.args[0] for c in self.browser.call_args_list],
                         [f"https://codeforces.com/gym/{GYM}/submission/50", original])
        self.histories["tester"].insert(0, submission(102, c, at=START + 8600))
        self.assertIn("already have a public AC", self.run_mashup("resubmit", "--open"))
        self.assertEqual(self.browser.call_count, 2)
        self.assertEqual(self.path.read_bytes(), saved)

    def test_native_key_is_optional_local_signed_and_never_written_or_logged(self):
        self.prepare_native()
        with patch.dict(os.environ, GITGUD_CF_KEY="", GITGUD_CF_SECRET=""):
            with self.assertRaisesRegex(SystemExit, "requires an API key"):
                self.run_mashup("report")
            self.api.assert_not_called()
            training.save_json(self.root / "codeforces.json", {"key": "localkey", "secret": "localsecret"})
            with patch.object(gitgud_core.secrets, "token_hex", return_value="abcdef"):
                self.run_mashup("report")
            signed = self.api.call_args_list[0].args[1]
            self.assertEqual(signed["apiKey"], "localkey")
            payload = f"abcdef/contest.list?apiKey=localkey&gym=true&time={self.now}#localsecret"
            self.assertEqual(signed["apiSig"], "abcdef" + hashlib.sha512(payload.encode()).hexdigest())
            for value in ("localkey", "localsecret", "apiSig"):
                self.assertNotIn(value, self.path.read_text())
            self.api.side_effect = requests.ConnectionError("url?apiKey=localkey&apiSig=abc")
            with self.assertRaises(SystemExit) as caught:
                self.run_mashup("report", "--refresh")
            self.assertNotIn("localkey", str(caught.exception))
            self.assertNotIn("apiSig", str(caught.exception))

    # --- upsolves ----------------------------------------------------------------

    def test_upsolves_in_the_gym_and_on_the_original_never_change_the_result(self):
        record = self.prepare_native()
        self.no_upsolves()  # B: a wrong answer at the end; D: a wrong answer in practice
        d = record["originals"]["D"]
        self.contests.append(contest(888, "2", d["contestId"], ROUND + d["contestId"]))
        division_two = problem(888, "E", name=d["name"])
        self.problems.append(division_two)
        self.save_catalog()
        output = self.run_mashup("report", "--no-benchmark")
        # A report that contacts Codeforces also syncs public history while letters are open.
        self.assertEqual([c.args[0] for c in self.api.call_args_list],
                         ["contest.list", "contest.standings", "contest.status", "user.status"])
        self.assertIn("| B | not yet | — | — | 1 (1 rejected) |", output)
        self.assertIn("| D | not yet | — | — | 1 (1 rejected) |", output)
        self.assertIn("After the end, so the result above doesn't change.", output)
        fields = ("problems", "score", "penalty", "submissions", "participants", "started_at", "finished")
        contest_result = {field: self.saved_report()[field] for field in fields}

        self.native.insert(0, self.event(90, "B", 7200, mode="PRACTICE"))
        self.histories["tester"] = [submission(95, division_two, at=START + 2 * 86400 + 600)]
        self.api.reset_mock()
        self.assertEqual(self.run_mashup("report", "--no-benchmark"), output, "a final report is reused without --refresh")
        self.api.assert_not_called()
        self.cli("stats")  # any online command brings the public history up to date
        output = self.run_mashup("report", "--no-benchmark")
        self.assertIn("| D | upsolved (original) | 2d 0h | 1d 22h | 2 (1 rejected) |", output)
        self.assertIn("| B | not yet |", output)
        self.api.reset_mock()
        output = self.run_mashup("report", "--no-benchmark", "--refresh")
        self.assertEqual([c.args[0] for c in self.api.call_args_list], ["contest.standings", "contest.status"])
        self.assertIn("| B | upsolved (mashup) | 2:00:00 | 15:00 | 2 (1 rejected) |", output)
        self.assertIn("| 1:45:00 | 0:00 | B | mashup | WA |  |", output)
        self.assertIn("| 2:00:00 | 15:00 | B | mashup | AC |  |", output)
        self.assertIn("| 1:50:00 | 5:00 | D | mashup | WA |  |", output)
        self.assertIn("| 2d 0h | 1d 22h | D | original | AC |  |", output)
        self.assertIn("Solved 2/4", output)
        self.assertIn("| B | unsolved | — | 1 (first at 6:00) |", output)
        self.assertEqual({field: self.saved_report()[field] for field in fields}, contest_result)
        self.assert_blind(output)
        self.api.reset_mock()
        self.assertEqual(self.run_mashup("report", "--no-benchmark", "--offline"), output)
        self.assertEqual(self.run_mashup("report", "--no-benchmark"), output)
        self.api.assert_not_called()

    def test_upsolves_count_as_solves_and_resubmissions_but_not_as_contest_successes(self):
        record = self.prepare_native()  # B and D are accepted in the Gym after the end
        self.save_catalog()
        self.run_mashup("report")
        b, d = record["originals"]["B"], record["originals"]["D"]
        self.assertIn("(all time): 4", self.cli("solved"))
        # B's failed contest attempt stays a failure for --smart; D had no contest attempt.
        self.assertIn("| secret topic | 0.50 | 3 |", self.cli("topics", "--min-rating", "1000", "--max-rating", "3500"))
        self.assertIn("already solved", self.cli("start", f"{b['contestId']}{b['index']}"))
        self.assertIn("Not logged", self.cli("log", f"{b['contestId']}{b['index']}"))
        output = self.run_mashup("resubmit")
        for submission_id in (30, 50, 70, 80):
            self.assertIn(f"/gym/{GYM}/submission/{submission_id}", output)
        self.histories["tester"] = [submission(96, d, at=START + 8000)]
        output = self.run_mashup("resubmit")
        self.assertNotIn("/submission/80", output)
        self.assertIn("/submission/70", output)
        self.assertIn("(all time): 4", self.cli("solved"))

    def test_public_upsolve_logged_before_attachment_stays_a_contest_failure(self):
        record = self.prepare_native()
        self.no_upsolves()
        self.save_catalog()
        b = record["originals"]["B"]
        self.histories["tester"] = [submission(97, b, at=START + 8640)]
        self.assertIn("Logged", self.cli("log", f"{b['contestId']}{b['index']}"))
        self.assertIn("Logged solves", self.cli("stats"))
        self.assertIn("| B | upsolved (original) |", self.run_mashup("report"))
        self.assertNotIn("Logged solves", self.cli("stats"))
        self.assertIn("| secret topic | 0.50 | 3 |", self.cli("topics", "--min-rating", "1000", "--max-rating", "3500"))

    # --- notes and terminal reports ---------------------------------------------

    def test_mashup_note_asks_like_gitgud_note_and_the_report_shows_confidence(self):
        record = self.prepare_native()
        self.now = START + 120
        with patch("builtins.input", side_effect=["  trying  greedy ", "abc", "75"]):
            output = self.run_mashup("note", "b")
        self.assertIn("'abc' is not a confidence", output)
        self.assertIn("Note 1 on B (75% confident).", output)
        self.now = START + 150
        self.assertIn("Note 2 on B.", self.run_mashup("note", "B", "found a counterexample"))
        self.now = START + 180
        self.assertIn("Note 3 on C (40% confident).", self.run_mashup("note", "C", "sweep line?", "40%"), "the number `grade` takes")
        with patch("builtins.input", side_effect=[""]):
            self.assertIn("Nothing recorded.", self.run_mashup("note", "D"))
        with patch("builtins.input", side_effect=AssertionError("nothing may be asked")), \
                self.assertRaisesRegex(SystemExit, "no problem Z"):
            self.run_mashup("note", "Z")
        for args in (["note", "B", "trying", "greedy", "now"], ["note", "B", "idea", "150"], ["note", "BB", "x"],
                     ["note"]):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                self.run_mashup(*args)
        self.api.assert_not_called()
        store = json.loads(gitgud_core.NOTES_FILE.read_text())
        notes = store["tester"]["mashups"][record["manifest"]["id"]]
        self.assertEqual([(n["letter"], n["text"], n["confidence"]) for n in notes],
                         [("B", "trying greedy", 75), ("B", "found a counterexample", None), ("C", "sweep line?", 40)])
        notes.append({"at": START + 200, "letter": "A", "text": "from an older version"})
        training.save_json(gitgud_core.NOTES_FILE, store)
        self.now = START + 9000
        output = self.run_mashup("report")
        self.assertIn("| 2:00 | B | Note (75%) | trying greedy |", output)
        self.assertIn("| 2:30 | B | Note | found a counterexample |", output)
        self.assertIn("| 3:20 | A | Note | from an older version |", output)

    # --- which ideas were correct ----------------------------------------------

    def noted_mashup(self, *args):
        """prepare_native with notes from before the start until after the end (at 6300), not synced yet."""
        record = self.prepare_native(*args)
        for at, *note in ((-60, "A", "reading first"), (120, "B", "trying greedy", "75"), (150, "C", "sweep line", "95"),
                          (200, "B", "no, flows", "40"), (6700, "D", "it was parity", "85")):
            self.now = START + at
            self.run_mashup("note", *note)
        self.now = START + 9000
        self.api.assert_not_called()
        return record

    def grades(self, local_id):
        return [n.get("correct") for n in json.loads(gitgud_core.NOTES_FILE.read_text())["tester"]["mashups"][local_id]]

    def exit_code(self, *args):
        with self.assertRaises(SystemExit) as stopped:
            self.run_mashup(*args)
        return stopped.exception.code

    def test_ideas_are_graded_by_their_number_and_the_report_shows_the_grades(self):
        local_id = self.noted_mashup()["manifest"]["id"]
        ungraded = self.run_mashup("report", "--no-benchmark")
        self.assertNotIn("Graded", ungraded)
        self.api.reset_mock()
        saved = self.path.read_bytes()
        self.assertEqual(self.run_mashup("grade", "3+", "2-"), f"Graded on mashup {GYM}: 2 (B) incorrect, 3 (C) correct.\n"
                         "Still ungraded: 4 (B), 5 (D). Grade the ideas that failed too, or your confidence will look better than it is.\n")
        self.assertEqual(self.run_mashup("grade", str(GYM), "5+,", "4-"), f"Graded on mashup {GYM}: 4 (B) incorrect, 5 (D) correct.\n"
                         "`gitgud notes` compares your confidence with how often you were right.\n")
        self.assertEqual(self.grades(local_id), [None, False, True, False, True])
        report = self.run_mashup("report", "--no-benchmark")
        for line in ("| Elapsed | Problem | Event | Graded | Note |", "| 1:00 | A | CE |  |  |", "| 2:00 | B | Note (75%) | incorrect | trying greedy |",
                     "| 2:30 | C | Note (95%) | correct | sweep line |", "| Since start | Since end | Problem | Where | Event | Graded | Note |",
                     "| 1:45:00 | 0:00 | B | mashup | AC |  |  |", "| 1:51:40 | 6:40 | D |  | Note (85%) | correct | it was parity |"):
            self.assertIn(line, report)
        self.assertIn("4 (B) ungraded, 5 (D) ungraded", self.run_mashup("grade", "2?3? 4? 5?"))
        self.assertEqual(self.run_mashup("report", "--no-benchmark"), ungraded, "the grades change nothing else")
        self.assertEqual(self.path.read_bytes(), saved)
        self.api.assert_not_called()

    def test_without_grades_it_lists_the_notes_of_the_mashup_and_asks(self):
        local_id = self.noted_mashup()["manifest"]["id"]
        with patch("builtins.input", side_effect=["7+", "sure", "2- 3+"]) as asked:
            shown = self.run_mashup("grade")
        self.assertTrue(shown.startswith(f"# Notes on mashup {local_id}\n"), "it isn't known in the Gym yet")
        self.assertIn(f"| 2 | {training.local_label(START + 120)} | B | Note (75%) | trying greedy |\n", shown)
        self.assertIn(f"| 5 | {training.local_label(START + 6700)} | D | Note (85%) | it was parity |\n", shown)
        for part in ("Judge the idea, not the code", "There is no note 7: the notes are numbered 1 to 5.", "Write note numbers followed by",
                     f"Graded on mashup {local_id}: 2 (B) incorrect, 3 (C) correct."):
            self.assertIn(part, shown)
        self.assertEqual(asked.call_args.args[0], "Which conjectures were correct or incorrect? (e.g. 1- 3+, Enter to skip) ")
        before = gitgud_core.NOTES_FILE.read_bytes()
        for typed in ([""], KeyboardInterrupt, EOFError):
            with self.subTest(typed), patch("builtins.input", side_effect=typed) as asked:
                shown = self.run_mashup("grade")
                self.assertIn("| B | Note (75%) | incorrect | trying greedy |", shown)
                self.assertIn("Nothing graded.", shown)
                self.assertIn("Enter keeps the grades above", asked.call_args.args[0])
        self.assertEqual(gitgud_core.NOTES_FILE.read_bytes(), before)
        with patch("builtins.input", side_effect=[""]), patch.dict(os.environ, {"NO_COLOR": "1"}):
            self.assertRegex(self.cli("mashup", "grade", terminal=True), r"\n  2 +\S+ \S+ +B +Note \(75%\) +incorrect +trying greedy\n")
        self.api.assert_not_called()

    def test_grades_go_to_the_latest_mashup_with_notes_or_to_the_named_one(self):
        self.assertEqual(self.exit_code("grade"), "gitgud: no matching mashup for this handle. Run `gitgud mashup --list` or `gitgud mashup`.")
        older = self.noted_mashup()
        older_id, source = older["manifest"]["id"], older["manifest"]["problems"][0]
        self.run_mashup("report", "--no-benchmark")  # finds its contest in the Gym
        self.api.reset_mock()
        newer_id = "bc0123456789abcd"
        path = self.root / "newer.json"
        path.write_text(json.dumps({"id": newer_id, "v": 1, "name": "gitgud " + newer_id, "durationMinutes": 75,
                                    "problems": [{"letter": "A", "contestId": source["contestId"], "index": source["index"]}]}))
        self.run_mashup("import", str(path))
        self.assertIn(f"Graded on mashup {GYM}: 2 (B) correct.", self.run_mashup("grade", "2+"), "the newer one has no notes")
        self.assertEqual(self.exit_code("grade", "1+", "--id", newer_id), 3)
        self.run_mashup("note", "A", "two pointers", "60")
        self.assertIn(f"Graded on mashup {newer_id}: 1 (A) incorrect.", self.run_mashup("grade", "1-"))
        self.assertIn("2 (B) incorrect", self.run_mashup("grade", str(GYM), "2-"))
        self.assertIn("3 (C) correct", self.run_mashup("grade", "3+", "--id", older_id))
        self.assertEqual((self.grades(newer_id), self.grades(older_id)), ([False], [None, False, True, None, None]))
        before = gitgud_core.NOTES_FILE.read_bytes()
        self.assertIn("none of your mashups is known to be contest 1 in the Gym", self.exit_code("grade", "1", "2+"))
        for wrong in (["2+"], ["0+"], ["B+"], ["B", "1+"], ["1*"], ["1+", str(GYM)], [str(GYM), "1+", "--id", older_id], ["1+", "--format", "markdown"]):
            with self.subTest(wrong):
                self.assertEqual(self.exit_code("grade", *wrong), 2)
        self.assertEqual(gitgud_core.NOTES_FILE.read_bytes(), before)
        self.api.assert_not_called()

    def test_a_grade_never_lands_on_a_note_the_user_did_not_see(self):
        local_id = self.noted_mashup()["manifest"]["id"]

        def another_terminal(change):
            def answer(question):
                store = json.loads(gitgud_core.NOTES_FILE.read_text())
                change(store["tester"]["mashups"][local_id])
                training.save_json(gitgud_core.NOTES_FILE, store)
                return "2+"
            return patch("builtins.input", side_effect=answer)

        with another_terminal(lambda notes: notes.append({"at": START + 8000, "letter": "A", "text": "meanwhile", "confidence": 5})):
            self.assertIn("2 (B) correct.\nStill ungraded: 3 (C), 4 (B), 5 (D), 6 (A).", self.run_mashup("grade"))
        with another_terminal(lambda notes: notes.pop(0)):
            self.assertEqual(self.exit_code("grade"), 2)
        self.assertEqual(self.grades(local_id), [True, None, None, None, None], "the grade from before, and no other")

    def test_the_calibration_has_mashups_apart_and_upsolving_once_the_end_is_known(self):
        self.noted_mashup()
        self.run_mashup("grade", "1+", "2-", "3+", "5+")

        def calibration(*args):
            text = self.cli("notes", *args)
            return [line for line in text.splitlines() if line.startswith(("| mashups", "| upsolving"))]

        self.assertEqual(calibration(), ["| mashups | <50 | 0 | 1 | — | — |", "| mashups | 70-89 | 2 | 0 | 80% | 50%* |",
                                         "| mashups | 90-100 | 1 | 0 | 95% | 100%* |", "| mashups | all | 3 | 1 | 85% | 67%* |"])
        self.run_mashup("report", "--no-benchmark")
        expected = ["| mashups | <50 | 0 | 1 | — | — |", "| mashups | 70-89 | 1 | 0 | 75% | 0%* |", "| mashups | 90-100 | 1 | 0 | 95% | 100%* |",
                    "| mashups | all | 2 | 1 | 85% | 50%* |", "| upsolving | 70-89 | 1 | 0 | 85% | 100%* |"]
        self.assertEqual(calibration(), expected)
        self.assertIn("`gitgud mashup grade`", self.cli("notes"))
        found = json.loads(self.cli("digest", "--format", "json"))["contest_calibration"]
        self.assertEqual({where: [(b["graded"], b["ungraded"], b["avg_confidence"], b["accuracy"]) for b in buckets] for where, buckets in found.items()},
                         {"mashup": [(0, 1, None, None), (0, 0, None, None), (1, 0, 75, 0), (1, 0, 95, 1)],
                          "upsolving": [(0, 0, None, None), (0, 0, None, None), (1, 0, 85, 1), (0, 0, None, None)]})
        self.now = START + 86400 + 1000
        self.assertEqual(calibration("--days", "1"), expected[-1:], "only what was written since then")
        self.now += 86400
        self.assertEqual(calibration("--days", "1"), [])

    def test_terminal_layout_in_a_terminal_and_markdown_when_piped_or_asked(self):
        self.prepare_native()
        self.now = START + 200
        self.run_mashup("note", "B", " ".join(["maybe greedy works"] * 12), "60")
        self.now = START + 9000
        piped = self.run_mashup("report")
        self.assertIn("| Elapsed | Problem | Event | Note |", piped)
        with patch.dict(os.environ, {"COLUMNS": "72", "NO_COLOR": "1"}):
            self.assertEqual(self.cli("mashup", "report", "--format", "markdown", terminal=True), piped)
            self.assert_blind(self.cli("mashup", "report", terminal=True))
            shown = self.cli("mashup", "report", "--show-details", terminal=True)
        lines = shown.splitlines()
        self.assertTrue(all(len(line) <= 72 for line in lines), shown)
        for markup in ("https://", "|", "**", "](", "# ", "\x1b["):
            self.assertNotIn(markup, shown)
        self.assertIn("Mashup 789123 · finished", shown)
        self.assertRegex(shown, r"\n  A · \d+F1 · rating 1500 · solvers 998877\n")
        self.assertRegex(shown, r"\n  B +upsolved \(mashup\) +1:45:00 +0:00 +1\n")
        notes = [line for line in lines if "maybe" in line]
        self.assertGreater(len(notes), 2, "a long note wraps")
        self.assertEqual({line.index("maybe") for line in notes}, {notes[0].index("maybe")}, "under its column")
        with patch.dict(os.environ, {"COLUMNS": "72", "TERM": "xterm"}):
            os.environ.pop("NO_COLOR", None)
            colored = self.cli("mashup", "report", terminal=True)
            self.assertNotIn("\x1b[", self.cli("mashup", "report", "--format", "terminal"))
        self.assertIn("\x1b[32mAC\x1b[0m", colored)
        self.assertIn("\x1b[36mNote (60%)\x1b[0m", colored)
        self.assertIn("\x1b[35mupsolved (mashup)\x1b[0m", colored)

    # --- explicit historical comparison --------------------------------------

    def history_for(self, p):
        rows, changes = [], []
        for name, rating, r in [("lo", 2300, result(200, 600, 1)), ("hi", 2499, result(100, 1200)),
                                ("miss", 2400, result(0, rejected=3)), ("below", 2299, result(100, 50)),
                                ("above", 2500, result(200, 80)), ("tester", 2301, result(300, 1)),
                                ("virtual", 2305, result(100, 13)), ("team", 2310, result(100, 890))]:
            entry = row(name, r["points"], [result(), r], mode="CONTESTANT" if name != "virtual" else "VIRTUAL")
            if name == "team":
                entry["party"]["teamId"] = 15
            rows.append(entry)
            changes.append({"handle": name.upper(), "oldRating": rating, "newRating": 2420})
        return {"contest.standings": {"contest": {"id": p["contestId"], "phase": "FINISHED", "type": "CF"},
                                      "problems": [{"index": "Z"}, p], "rows": rows},
                "contest.ratingChanges": changes}

    def test_a_note_says_which_mashup_it_went_to_and_can_name_an_older_one(self):
        older = self.prepare_native()
        older_id, source = older["manifest"]["id"], older["manifest"]["problems"][0]
        self.now = START + 9000
        self.run_mashup("report", "--no-benchmark")           # finds its contest in the Gym
        gym = next(r for r in self.records() if r["manifest"]["id"] == older_id)["contest_id"]
        newer_id = "bc0123456789abcd"
        path = self.root / "newer.json"
        path.write_text(json.dumps({"id": newer_id, "v": 1, "name": "gitgud " + newer_id, "durationMinutes": 75,
                                    "problems": [{"letter": "A", "contestId": source["contestId"], "index": source["index"]}]}))
        self.run_mashup("import", str(path))
        self.api.reset_mock()
        self.assertRegex(self.run_mashup("note", "A", "on the new one"), rf"Note 1 on A\.\nMashup {newer_id} · .* · awaiting attachment\n")
        self.assertRegex(self.run_mashup("note", str(gym), "b", "it was parity", "90"),
                         rf"Note 1 on B \(90% confident\)\.\nMashup {older_id} · .* · Gym {gym} · finished")
        self.run_mashup("note", "B", "by its local ID", "--id", older_id)
        with patch("builtins.input", side_effect=["asked for", ""]):
            self.run_mashup("note", str(gym), "B")
        notes = json.loads(gitgud_core.NOTES_FILE.read_text())["tester"]["mashups"]
        self.assertEqual({k: [n["text"] for n in v] for k, v in notes.items()},
                         {newer_id: ["on the new one"], older_id: ["it was parity", "by its local ID", "asked for"]})
        with self.assertRaisesRegex(SystemExit, "none of your mashups is known to be contest 1 in the Gym"):
            self.run_mashup("note", "1", "B", "x")
        for args in (["note", str(gym)], ["note", str(gym), "B", "x", "--id", older_id], ["note", "0", "B", "x"],
                     ["note", str(gym), "Z", "x"], ["note", str(gym), "B", "not", "quoted", "60"]):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                self.run_mashup(*args)
        self.assertEqual(json.loads(gitgud_core.NOTES_FILE.read_text())["tester"]["mashups"], notes)
        self.api.assert_not_called()
        report = self.run_mashup("report", "--offline", "--no-benchmark", "--id", older_id)
        self.assertIn("it was parity", report.split("After the end, so")[1])

    def test_final_reports_compare_by_default_and_cache_both_methods(self):
        record = self.prepare_native()
        self.save_catalog()
        self.run_mashup("note", "A", "offline")
        self.run_mashup("status")
        self.run_mashup("report", "--no-benchmark")
        self.run_mashup("resubmit")
        self.cli("stats")
        self.cli("solved")
        self.assertFalse((self.root / "contest_analysis").exists())
        self.assertEqual([c.args[0] for c in self.api.call_args_list],
                         ["contest.list", "contest.standings", "contest.status", "user.status", "user.status", "user.status"])
        for p in record["manifest"]["problems"]:
            self.rounds[p["contestId"]] = self.history_for(p)
        self.api.reset_mock()
        plain = self.run_mashup("report", "--no-benchmark")
        self.assertEqual(self.run_mashup("report", "--offline"), plain, "nothing is saved yet")
        self.api.assert_not_called()
        output = self.run_mashup("report")
        self.assertEqual(self.api.call_count, 2 * len(self.rounds))
        slower, faster, missed = "▓" * 16, "█" * 16, "░" * 8
        self.assertIn(f"| A | 5:00 | 15:00 | 100% | 100% | {slower}{missed} | 2/3 (67%) |", output)
        # C was solved at 15:00, but only 10:00 after A: a tie with one of the two solvers. Whoever
        # didn't solve it is behind, so "everyone" is kinder than "solvers". The bar's ▓ is "Faster".
        self.assertIn(f"| C | 10:00 | 15:00 | 50% | 67% | {'█' * 8}{'▓' * 8}{missed} | 2/3 (67%) |", output)
        self.assertIn(f"| D | unsolved | 15:00 | — | — | {faster}{missed} | 2/3 (67%) |", output)
        self.assertNotIn("by rating", output, "nearby ranges with under four people say nothing")
        self.assertNotIn("First try", output)
        self.assertNotIn(TAG, output)
        self.assertEqual(len(list((self.root / "contest_analysis").glob("*.json"))), 2 * len(self.rounds))
        self.api.reset_mock()
        for args in ([], ["--benchmark"], ["--offline"]):
            self.assertEqual(self.run_mashup("report", *args), output)
        self.assertIn("| A | — | 1/2 | 0.5 | 1 | 0 |", self.run_mashup("report", "--benchmark", "--show-details"))
        self.assertIn("1/1 (100%)", self.run_mashup("report", "--benchmark", "--benchmark-range", "2500-2600"))
        self.assertNotIn("original rounds", self.run_mashup("report", "--no-benchmark"))
        self.api.assert_not_called()

    def test_benchmark_gaps_count_from_the_latest_earlier_ac_of_another_task(self):
        record = self.prepare_native()
        self.run_mashup("report")
        # Columns: Z, the target F1 and its other version F2. (time per column, None = unsolved) -> gap
        solvers = {"start": (None, 600, None), "after": (300, 1500, None), "before": (2400, 1800, None),
                   "version": (300, 2700, 2600)}  # 600, 1200, 1800 and 2400 seconds
        for p in record["manifest"]["problems"]:
            rows = [row(name, 1, [result(1, at) if at else result() for at in times], mode="CONTESTANT")
                    for name, times in solvers.items()]
            untimed = [result(1, 100), result(1), result()]  # solved, but Codeforces gives no time
            rows.append(row("untimed", 2, untimed, mode="CONTESTANT"))
            self.rounds[p["contestId"]] = {
                "contest.standings": {"contest": {"id": p["contestId"], "phase": "FINISHED", "type": "CF"},
                                      "problems": [{"index": "Z"}, p, {"index": "F2"}], "rows": rows},
                "contest.ratingChanges": [{"handle": r["party"]["members"][0]["handle"], "oldRating": 2400}
                                          for r in rows]}
        output = self.run_mashup("report", "--benchmark")
        self.assertIn(f"| A | 5:00 | 25:00 | 100% | 100% | {'▓' * 24} | 5/5 (100%) |", output)
        self.assertIn(f"| C | 10:00 | 25:00 | 75% | 75% | {'█' * 6}{'▓' * 18} | 5/5 (100%) |", output)
        self.assertIn(f"| B | unsolved | 25:00 | — | — | {'█' * 24} | 5/5 (100%) |", output)
        self.assertIn("| C | — | — | 75% | — |", output, "only the target range has enough people")
        self.assertIn("| B | — | — | 100% solved | — |", output)
        details = self.run_mashup("report", "--benchmark", "--show-details")
        self.assertIn("| B | 17:30–32:30 | 5/5 | 0.0 | 0 | 0 |", details)
        # The comparison sits right under the result; the long timeline moves to the end.
        for report, order in ((output, ("AC at", "Compared with", "by rating", "Native standings", "Timeline")),
                              (self.run_mashup("report", "--no-benchmark"), ("AC at", "Timeline", "Native standings"))):
            self.assertEqual(sorted(order, key=report.index), list(order))
            self.assertEqual(report.count("## Timeline"), 1)
        with patch.dict(os.environ, {"COLUMNS": "80", "TERM": "xterm"}):
            os.environ.pop("NO_COLOR", None)
            for args, code in (([], "94"), (["--bar-color", "magenta"], "95"), (["--bar-color", "#FF8800"], "38;2;255;136;0")):
                colored = self.cli("mashup", "report", "--benchmark", *args, terminal=True)
                self.assertIn(f"\x1b[{code}m{'▓' * 24}\x1b[0m", colored)
                self.assertIn(f"\x1b[{code}m█\x1b[0m\x1b[2m as fast as you or faster", colored, "the legend matches")
            self.assertIn(f"  {'▓' * 24}  5/5", self.cli("mashup", "report", "--benchmark", "--bar-color", "none", terminal=True))
            self.save_catalog()
            gitgud_core.CONFIG_FILE.write_text("--handle Tester --no-progress\n--bar-color ff8800\n")
            self.assertRegex(self.cli("solved", terminal=True), r"\x1b\[38;2;255;136;0m█+\x1b\[0m")
        for wrong in ("blurple", "ff88", "ff88zz"):
            with self.subTest(wrong=wrong), self.assertRaises(SystemExit):
                self.run_mashup("report", "--bar-color", wrong)
        with patch.dict(os.environ, {"COLUMNS": "80", "NO_COLOR": "1"}):
            shown = self.cli("mashup", "report", "--benchmark", terminal=True)
        self.assertRegex(shown, r"\n  C +10:00 +25:00 +75% +75% +█{6}▓{18} +5/5 \(100%\)\n")
        self.assertTrue(all(len(line) <= 80 for line in shown.splitlines()), shown)

    def test_missing_historical_results_do_not_damage_or_disclose_the_report(self):
        record = self.prepare_native()
        original = self.run_mashup("report", "--no-benchmark")
        saved = self.path.read_bytes()
        for p in list(record["manifest"]["problems"])[1:]:
            self.rounds[p["contestId"]] = self.history_for(p)
        output = self.run_mashup("report", "--benchmark")
        self.assertIn("| A | 5:00 | — | — | — |  | unavailable |", output)
        self.assertRegex(output, r"\| B \| unsolved .* 2/3 \(67%\) \|")
        self.assertEqual(self.run_mashup("report", "--no-benchmark"), original)
        self.assertEqual(self.path.read_bytes(), saved)

    def test_benchmark_falls_back_below_a_rating_ceiling_and_names_unrated_rounds(self):
        record = self.prepare_native()
        self.no_upsolves()
        self.native = self.native[2:]
        self.assertNotIn("Upsolves", self.run_mashup("report"), "nothing happened after the end")
        first, second = record["manifest"]["problems"][:2]
        # A Div. 2 round: the best official entrants are rated 2098, so 2300-2499 is empty.
        names = [f"p{i}" for i in range(6)]
        rows = [row(name, 1, [result(1, 240 + 120 * i, 0) if i < 4 else result(0, rejected=5 - i)], mode="CONTESTANT")
                for i, name in enumerate(names)]
        self.rounds[first["contestId"]] = {
            "contest.standings": {"contest": {"id": first["contestId"], "phase": "FINISHED", "type": "CF"},
                                  "problems": [first], "rows": rows},
            "contest.ratingChanges": [{"handle": name, "oldRating": 2098 - 10 * i} for i, name in enumerate(names)]}
        self.rounds[second["contestId"]] = {**self.history_for(second), "contest.ratingChanges": []}
        output = self.run_mashup("report", "--benchmark", "--show-details")
        # 4:00 was faster than A's 5:00; 6:00, 8:00 and 10:00 were slower; one failed, one never submitted.
        self.assertIn(f"| A* | 5:00 | 7:00 | 75% | 83% | {'█' * 4}{'▓' * 12}{'░' * 4}{'·' * 4} | 4/6 (67%) |", output)
        self.assertIn("A*: nobody rated 2300–2499 entered officially, compared with 1900–2099.", output)
        self.assertIn("| B | unsolved | — | — | — |  | unrated round |", output)
        self.assertIn("| Problem | 1900–2099 | 2100–2299 | 2300–2499 | 2500–2699 |", output)
        self.assertIn("| A | 83% | — | — | — |", output)
        self.assertIn("| A* | 5:30–8:30 | 4/4 | 0.0 | 1 | 1 |", output)

    def test_comparison_hides_problems_still_to_be_solved_until_an_upsolve_or_show_details(self):
        record = self.prepare_native()
        self.no_upsolves()
        problems = {p["letter"]: p for p in record["manifest"]["problems"]}
        for p in problems.values():
            self.rounds[p["contestId"]] = self.history_for(p)
        output = self.run_mashup("report", "--benchmark")
        self.assertIn("2/3 (67%)", output)
        for letter in "BD":
            self.assertIn(f"| {letter} | unsolved | — | — | — |  | hidden |", output)
        self.assertIn("B, D: hidden until you solve them, or use --show-details.", output)
        self.assertEqual(output.count("2/3 (67%)"), 2, "only A and C")
        read = {c.args[1]["contestId"] for c in self.api.call_args_list if c.args[0] == "contest.ratingChanges"}
        self.assertEqual(read, {problems[letter]["contestId"] for letter in "AC"})

        details = self.run_mashup("report", "--show-details")
        self.assertEqual(details.count("2/3 (67%)"), 4)
        self.assertNotIn("hidden", details)

        self.native.insert(0, self.event(90, "B", 7200, mode="PRACTICE"))
        output = self.run_mashup("report", "--refresh")
        self.assertRegex(output, r"\| B \| unsolved \| 15:00 .* 2/3 \(67%\) \|")
        self.assertIn("D: hidden until you solve it, or", output)

    def test_missing_rating_changes_are_saved_only_once_they_can_no_longer_come(self):
        record = self.prepare_native()
        recent, old = record["manifest"]["problems"][:2]
        for p, days in ((recent, 2), (old, 60)):
            data = self.history_for(p)
            data["contest.standings"]["contest"].update(startTimeSeconds=START - days * 86400, durationSeconds=7200)
            self.rounds[p["contestId"]] = {**data, "contest.ratingChanges": []}
        for p in record["manifest"]["problems"][2:]:
            self.rounds[p["contestId"]] = self.history_for(p)
        output = self.run_mashup("report")
        self.assertEqual(output.count("unrated round"), 2)
        self.api.reset_mock()
        self.assertEqual(self.run_mashup("report"), output)
        self.assertEqual([c.args for c in self.api.call_args_list],
                         [("contest.ratingChanges", {"contestId": recent["contestId"]})])

    def test_report_help_lists_only_what_changes_the_report(self):
        def shown(*args):
            with redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit) as done:
                gitgud.main(["mashup", *args])
            self.assertFalse(done.exception.code)
            return out.getvalue()
        output = shown("report", "--help")
        self.assertEqual(shown("--id", "abc", "report", "-h"), output)
        flags = [action.option_strings[0] for action in mashup.report_help()._actions]
        self.assertEqual(len(flags), 10)
        everything = shown("--help")
        for flag in flags:
            self.assertIn(flag, output)
            self.assertIn(flag, everything, "the real parser accepts it")
        for other in ("--min-rating", "--preset", "--note-reminder"):
            self.assertNotIn(other, output)
            self.assertIn(other, everything)

    def test_diversity_and_preservation_are_preferences(self):
        candidates = [{**problem(510, "A"), "contest": "Div. 1"}, {**problem(510, "B"), "contest": "Div. 1"},
                      {**problem(511, "B"), "contest": "Div. 2"}]
        def choose(n, touched, seed):
            return mashup.select(candidates, [(1700, 1700)] * n, training.key, gitgud_core.round_categories,
                                 set(), touched, seed)
        self.assertEqual(len({p["contestId"] for p in choose(2, Counter(), 4)}), 2)
        self.assertEqual(len(choose(3, Counter({510: 1}), 4)), 3)
        self.assertEqual(choose(1, Counter({511: 1}), 9)[0]["contestId"], 511)
        sampled = Counter(choose(1, Counter(), seed)[0]["contestId"] for seed in range(200))
        self.assertGreater(sampled[510], 2 * sampled[511])
        self.assertGreater(sampled[511], 0)
        # Two participants know round 510, one knows 512: use both before repeating one, and neither
        # before a round nobody has seen (511).
        candidates.append({**problem(512, "A"), "contest": "Div. 1"})
        for seed in range(10):
            chosen = [p["contestId"] for p in choose(3, Counter({510: 2, 512: 1}), seed)]
            self.assertEqual(chosen, [510, 512, 510])

    def test_a_shared_task_enters_the_draw_once_under_its_div1_code(self):
        contests = gitgud_core.index_contests([contest(501, "1", 9, ROUND), contest(801, "2", 9, ROUND), contest(502, "1")])
        candidates = [{**p, "contest": contests[p["contestId"]]["name"]}
                      for p in (problem(501, "A", name="Shared"), problem(801, "C", name="Shared"), problem(502, "B"))]
        def choose(touched, seed):
            return mashup.select(candidates, [(1700, 1700)], lambda p: gitgud_core.problem_identity(p, contests),
                                 gitgud_core.round_categories, set(), touched, seed)[0]["contestId"]
        sampled = Counter(choose(Counter(), seed) for seed in range(400))
        self.assertEqual(set(sampled), {501, 502})
        self.assertAlmostEqual(sampled[501], 200, delta=45)
        self.assertEqual(choose(Counter({801: 1}), 1), 801, "a known round still comes first")

    def test_versions_of_a_task_never_meet_in_a_mashup_or_follow_one_another(self):
        for (a, b), (easy, hard) in ((("F1", "F2"), ("Magic - 1", "Magic - 2")),
                                     (("B", "D"), ("Flip (Easy Version)", "Flip (Hard Version)"))):
            with self.subTest(a):
                self.contests = [contest(501), contest(502), contest(801, "2", 501, ROUND + 501)]
                self.problems = [problem(501, a, name=easy), problem(501, b, name=hard)]
                self.save_catalog()
                two = ["--define-preset", "two:15:1700-1700,1700-1700", "--preset", "two", "--no-open"]
                one = ["--define-preset", "one:15:1700-1700", "--preset", "one", "--no-open"]
                with self.assertRaisesRegex(SystemExit, "not enough distinct"):
                    self.run_mashup(*two)
                # Solving the easy version, even as the Div. 2 copy, spoils the hard one.
                self.histories["tester"] = [submission(1, problem(801, "G", name=easy))]
                with self.assertRaisesRegex(SystemExit, "not enough distinct"):
                    self.run_mashup(*one)
                # A version reserved for a mashup also keeps the other out of individual picks.
                self.histories["tester"] = []
                gitgud_core.USER_CACHE.unlink()
                self.problems.append(problem(502, "A"))
                self.save_catalog()
                self.run_mashup(*two)
                self.assertEqual({p["contestId"] for p in self.latest()["manifest"]["problems"]}, {501, 502})
                self.assertIn("No unsolved", self.cli("--min-rating", "1700"))
                self.path.unlink()
                gitgud_core.USER_CACHE.unlink()

    def test_tasks_linked_by_a_later_version_are_merged(self):
        a, b, c = (problem(501, index, name=name) for index, name in
                   (("C1", "Old title"), ("E", "New (Hard Version)"), ("C2", "New (Easy Version)")))
        tasks = mashup.group_tasks([a, b, c, problem(502, "C1", name="Old title")], training.key)
        self.assertEqual(len(set(tasks.values())), 2)
        self.assertEqual(tasks["501:C1"], tasks["501:E"])


class SelectionTests(MashupCase):
    """--preserve-divs, --contiguous and --reserve-contests: which problems a mashup may take."""

    def world(self, contests, problems):
        """Replace the catalog, and forget what earlier runs reserved."""
        self.contests, self.problems = contests, problems
        self.save_catalog()
        self.forget()

    def forget(self):
        for path in (self.path, Path(gitgud_core.USER_CACHE)):
            path.unlink(missing_ok=True)

    def make(self, ranges, *args):
        """Generate a mashup with a slot for each range. Returns the original codes, in order."""
        self.output = self.run_mashup("--define-preset", f"test:60:{ranges}", "--preset", "test", "--no-open", *args)
        return [f"{p['contestId']}{p['index']}" for p in self.latest()["originals"].values()]

    def assert_refused(self, message, ranges, *args):
        """No mashup: nothing is reserved and the browser stays closed."""
        before = self.path.read_bytes() if self.path.exists() else None
        with self.assertRaisesRegex(SystemExit, message) as refused:
            self.run_mashup("--define-preset", f"test:60:{ranges}", "--preset", "test", *args)
        self.assertEqual(self.path.read_bytes() if self.path.exists() else None, before)
        self.browser.assert_not_called()
        self.assertNotRegex(str(refused.exception), r"\b[5-9]\d\d\b|Round|Secret", "no codes, names or ratings")
        return str(refused.exception)

    def untouched(self, handle="tester"):
        return self.latest()["parameters"]["reserve"]["untouched"][handle]

    # --- options ---------------------------------------------------------------

    def test_options_follow_the_config_and_can_be_reset(self):
        gitgud_core.CONFIG_FILE.write_text(
            "--handle Tester --no-progress\n--define-preset standard:105:1700-2000,1900-2300,2100-2500\n"
            "--preserve-divs 1 --reserve-contests 1:5\n"
            "[standard]\n--preset standard\n--from-year 2022 --to-year 2025\n--divs 1,2,combined\n"
            "--preserve-divs 1,combined\n--reserve-contests 1,combined:10\n--contiguous --contiguous-tolerance 100\n")

        def chosen(*args):
            args = gitgud.parse_args(["mashup", *args])
            return args.preserve_divs, args.reserve_contests, args.contiguous, args.contiguous_tolerance
        self.assertEqual(chosen(), ({"1"}, ({"1"}, 5), False, 0))
        standard = ["--profile", "standard"]
        self.assertEqual(chosen(*standard), ({"1", "combined"}, ({"1", "combined"}, 10), True, 100))
        self.assertEqual(chosen(*standard, "--reserve-contests", "Combined, 2:0", "--preserve-divs", "educational", "--contiguous-tolerance", "0"),
                         ({"educational"}, ({"2", "combined"}, 0), True, 0))
        self.assertEqual(chosen(*standard, "--no-contiguous", "--no-reserve-contests", "--no-preserve-divs"), (None, None, False, 100))
        for command in (["stats"], ["solved"], ["next"], ["mashup", "--list"], ["mashup", "report", "--offline"], ["digest"], ["vc", "--list"]):
            with self.subTest(command):
                self.assertTrue(gitgud.parse_args([*command, *standard]).contiguous, "every command takes the config")
        self.assertIn("No tracked sessions", self.cli("stats", *standard))
        self.assertIn("No saved mashups", self.run_mashup("--list", *standard))

    def test_malformed_options_are_refused(self):
        for args in (["--reserve-contests", "1,combined"], ["--reserve-contests", "1:"], ["--reserve-contests", ":3"],
                     ["--reserve-contests", "1:-1"], ["--reserve-contests", "1:2.5"], ["--reserve-contests", "5:1"],
                     ["--reserve-contests", "1:2:3"], ["--reserve-contests", "1:²"], ["--reserve-contests", "all:3"],
                     ["--preserve-divs", ""], ["--preserve-divs", "1,global"], ["--contiguous-tolerance", "-100"],
                     ["--contiguous-tolerance", "ten"]):
            with self.subTest(args), self.assertRaises(SystemExit) as refused:
                self.run_mashup(*args)
            self.assertEqual(refused.exception.code, 2)
        self.api.assert_not_called()

    def test_without_the_new_options_a_seed_chooses_what_it_always_did(self):
        """The expected codes come from the version before these options existed."""
        rng = random.Random(11)
        names = ("Codeforces Round 1 (Div. 1)", "Codeforces Round 1 (Div. 2)", "Global Round 1")
        candidates = [{"contestId": 600 + i % 12, "index": "ABCDEFGH"[i // 12], "rating": rng.randrange(1400, 2500, 100),
                       "tags": rng.sample("abcdef", 2), "contest": names[i % 3]} for i in range(60)]
        for touched, expected in (
                (Counter(), ["606E 607B 602C 600C", "607D 604B 608B 602B", "600E 605A 609C 611C"]),
                (Counter({602: 1, 604: 2, 605: 1, 607: 1}), ["604A 605B 602C 607A", "604E 602D 605C 607A", "604A 602A 605C 607A"]),
                (Counter({603: 1}), ["603B 603A 603C 603D", "603B 603A 603C 603D", "603B 603C 603A 603E"])):
            chosen = [mashup.select(candidates, mashup.PRESETS["four"][1], training.key, gitgud_core.round_categories, {("key", "600:A")},
                                    touched, seed) for seed in range(3)]
            self.assertEqual([" ".join(f"{p['contestId']}{p['index']}" for p in problems) for problems in chosen], expected)
        self.run_mashup("--no-open", "--seed", "3")
        parameters = self.latest()["parameters"]
        self.assertEqual((parameters["mode"], parameters["preserve_divs"]), ("artificial", None))
        self.assertNotIn("reserve", parameters)

    # --- --preserve-divs ---------------------------------------------------------

    def test_only_the_divisions_to_preserve_are_held_back(self):
        educational = {**contest(504), "name": "Educational Codeforces Round 9 (Rated for Div. 2)"}
        self.world([contest(501), contest(502), contest(503, "2"), educational], [problem(n) for n in (501, 502, 503, 504)])
        self.histories["tester"] = [submission(1, problem(502, "A"))]

        def drawn(*args):
            found = Counter()
            for seed in range(40):
                self.forget()
                found.update(self.make("1700-1700", "--seed", str(seed), *args))
            return found
        self.assertEqual(set(drawn()), {"502F1"}, "by default, touched rounds come first")
        scoped = drawn("--preserve-divs", "1,combined")
        self.assertEqual(set(scoped), {"502F1", "503F1", "504F1"}, "501 is saved, and the fresh ones compete with 502")
        self.assertGreater(scoped["502F1"], scoped["503F1"], "Div. 1 rounds still weigh more")
        self.assertIn("501F1", drawn("--preserve-divs", "1,combined", "--no-preserve-unseen"))
        self.assertEqual(self.latest()["parameters"]["preserve_divs"], ["1", "combined"])

    def test_a_copy_in_div2_does_not_get_around_the_preference_or_the_reserve(self):
        self.world([contest(501), contest(801, "2", 501, ROUND + 501), contest(503, "2")],
                   [problem(501, "B", name="Shared"), problem(801, "D", name="Shared"), problem(801, "E"), problem(503, "C", 1800)])
        limited = (["--preserve-divs", "1"], ["--reserve-contests", "1:1"])
        for option in limited:
            for seed in range(8):
                self.forget()
                self.assertEqual(self.make("1700-1700", "--divs", "2", "--seed", str(seed), *option), ["801E"], "only in Div. 2: safe")
        self.problems = [p for p in self.problems if p["index"] != "E"]
        self.save_catalog()
        self.forget()
        self.assert_refused("reserve-contests", "1700-1700", "--divs", "2", *limited[1])
        self.assertEqual(self.make("1700-1700", "--divs", "2", *limited[0]), ["801D"], "a preference gives way")

    def test_a_safe_mashup_is_found_even_if_a_scarce_task_must_wait(self):
        self.world([contest(501), contest(502, "2"), contest(503, "2")], [problem(501, rating=1800), problem(502, rating=1800), problem(503)])
        for seed in range(12):
            self.forget()
            self.assertEqual(self.make("1600-1800,1800-1800", "--preserve-divs", "1", "--seed", str(seed)), ["503F1", "502F1"])

    def test_without_a_safe_mashup_as_few_rounds_as_possible_are_touched(self):
        self.world([contest(501), contest(502), contest(503), contest(504, "2")],
                   [problem(501, "A"), problem(502, "A"), problem(502, "B", 1900), problem(503, "B", 1900), problem(504, "A"),
                    problem(504, "C", 2100)])
        for seed in range(12):
            self.forget()
            codes = self.make("1700-1700,1900-1900,2100-2100", "--preserve-divs", "1", "--seed", str(seed))
            self.assertIn(codes, (["504A", "502B", "504C"], ["504A", "503B", "504C"]), "Div. 1 only where nothing else fits")
        self.problems = [p for p in self.problems if (p["contestId"], p["index"]) != (504, "A")]
        self.save_catalog()
        for seed in range(12):
            self.forget()
            self.assertEqual(self.make("1700-1700,1900-1900,2100-2100", "--preserve-divs", "1", "--seed", str(seed)), ["502A", "502B", "504C"])

    def test_a_round_that_one_participant_has_not_touched_is_still_saved(self):
        self.world([contest(501), contest(502), contest(503)], [problem(501), problem(502)])
        self.histories = {"tester": [submission(n, problem(n, "A")) for n in (501, 502)],
                          "peer": [submission(1, problem(502, "A"), handle="Peer")]}
        for seed in range(8):
            self.forget()
            self.assertEqual(self.make("1700-1700", "--preserve-divs", "1", "--handles", "Peer", "--seed", str(seed)), ["502F1"])
        # When both would lose some round, the one that fewer of them lose goes first.
        self.world(self.contests, [problem(501), problem(503)])
        for seed in range(8):
            self.forget()
            self.assertEqual(self.make("1700-1700", "--preserve-divs", "1", "--handles", "Peer", "--seed", str(seed)), ["501F1"])

    # --- --contiguous --------------------------------------------------------------

    def round_of(self, cid, ratings, division="2"):
        """A round from {index: rating}; None is an unrated problem."""
        problems = [problem(cid, index, rating) for index, rating in ratings.items()]
        for p in problems:
            if p["rating"] is None:
                del p["rating"]
        return contest(cid, division), problems

    def only(self, *made):
        self.world([c for c, _ in made], [p for _, problems in made for p in problems])

    CDE = "1700-2000,1500-1800,1900-2300"

    def test_a_window_keeps_the_order_of_the_round(self):
        self.only(self.round_of(501, {"A": 800, "B": 1200, "C": 1900, "D": 1600, "E": 2300, "F": 2700}))
        codes = self.make(self.CDE, "--contiguous", "--duration", "77")
        self.assertEqual(codes, ["501C", "501D", "501E"], "D is easier than C")
        record = self.latest()
        self.assertEqual([(p["letter"], p["index"]) for p in record["manifest"]["problems"]], [("A", "C"), ("B", "D"), ("C", "E")])
        self.assertEqual(record["manifest"]["durationMinutes"], 77)
        self.assertEqual(mashup.decode_manifest(mashup.encode_manifest(record["manifest"])), record["manifest"])
        self.assertEqual(set(record["manifest"]), {"v", "id", "name", "durationMinutes", "problems"})
        self.assertEqual({field: record["parameters"][field] for field in ("mode", "contiguous_tolerance", "applied_tolerance")},
                         {"mode": "contiguous", "contiguous_tolerance": 0, "applied_tolerance": 0})
        self.assertNotRegex(self.output, r"501|Round|Secret|1900")
        self.assert_refused("consecutive unseen problems", self.CDE, "--contiguous")

    def test_a_letter_that_cannot_be_used_breaks_the_window(self):
        whole = {"C": 1900, "D": 1700, "E": 1700, "F": 2000}  # D, E, F fits, and so would C, E, F if D were skipped
        self.only(self.round_of(501, whole))
        self.assertEqual(self.make(self.CDE, "--contiguous"), ["501D", "501E", "501F"])
        for name, ratings in (("missing", {k: v for k, v in whole.items() if k != "D"}), ("unrated", {**whole, "D": None}),
                              ("out of range", {**whole, "D": 1300})):
            with self.subTest(name):
                self.only(self.round_of(501, ratings), self.round_of(502, {"D": 1700}))
                self.assertIn("another preset", self.assert_refused("consecutive", self.CDE, "--contiguous"))
        self.only(self.round_of(501, whole))
        for handle in ("tester", "peer"):
            with self.subTest("seen by " + handle):
                self.forget()
                self.histories = {handle: [submission(1, problem(501, "D", 1700), "WRONG_ANSWER", handle)]}
                self.assert_refused("consecutive", self.CDE, "--contiguous", "--handles", "Peer")
        # The catalog lists a shared task under Div. 1 only: its place in Div. 2 stays empty.
        self.histories = {}
        self.only(self.round_of(501, {"A": 1700, "B": 2100}, "1"), self.round_of(801, {"C": 1900, "E": 1900}))
        self.contests[1]["startTimeSeconds"] = self.contests[0]["startTimeSeconds"]
        self.save_catalog()
        self.assert_refused("consecutive", self.CDE, "--contiguous")

    def test_versions_are_alternatives_for_one_letter(self):
        self.only(self.round_of(501, {"C1": 1700, "C2": 2000, "D1": 1300, "D2": 1700, "E": 1900}))
        found = set()
        for seed in range(12):
            self.forget()
            found.add(" ".join(self.make(self.CDE, "--contiguous", "--seed", str(seed))))
        self.assertEqual(found, {"501C1 501D2 501E", "501C2 501D2 501E"}, "never both, and D1 doesn't fit")
        self.forget()
        self.histories["tester"] = [submission(1, problem(501, "D1", 1300))]
        self.assert_refused("consecutive", self.CDE, "--contiguous")
        # Some rounds give the versions of a task a letter each.
        self.histories = {}
        contests, problems = self.round_of(501, {"C": 1900, "D": 1700, "E": 1900, "F": 1700, "G": 2000})
        problems[1]["name"], problems[2]["name"] = "Flip (Easy Version)", "Flip (Hard Version)"
        self.only((contests, problems))
        for seed in range(6):
            self.forget()
            self.assertEqual(self.make(self.CDE, "--contiguous", "--seed", str(seed)), ["501E", "501F", "501G"])

    def test_windows_fit_exactly_unless_none_does(self):
        near, exact = self.round_of(501, {"C": 2100, "D": 1500, "E": 2400}), self.round_of(502, {"A": 1700, "B": 1500, "C": 2300}, "1")
        self.only(near, exact)
        self.histories["tester"] = [submission(1, problem(501, "A", 800))]
        for seed in range(6):
            self.forget()
            self.assertEqual(self.make(self.CDE, "--contiguous", "--contiguous-tolerance", "100", "--preserve-divs", "1", "--seed", str(seed)),
                             ["502A", "502B", "502C"], "it fits, though it costs a Div. 1 round")
        self.assertEqual(self.latest()["parameters"]["applied_tolerance"], 0)
        self.only(near)
        self.assert_refused("tolerance", self.CDE, "--contiguous")
        self.assert_refused("tolerance", self.CDE, "--contiguous", "--contiguous-tolerance", "99")
        self.assertEqual(self.make(self.CDE, "--contiguous", "--contiguous-tolerance", "100"), ["501C", "501D", "501E"])
        self.assertEqual({k: v for k, v in self.latest()["parameters"].items() if "tolerance" in k},
                         {"contiguous_tolerance": 100, "applied_tolerance": 100})
        self.only(self.round_of(501, {"C": 2200, "D": 1600, "E": 2000}))
        self.assert_refused("tolerance", self.CDE, "--contiguous", "--contiguous-tolerance", "100")
        self.assert_refused("not enough distinct", "1700-1700,1700-1700", "--contiguous-tolerance", "900")

    def test_the_draw_is_between_rounds_and_favors_standalone_div2(self):
        def draws(standalone, *made):
            contests = {c["id"]: c["name"] for c, _ in made}
            candidates = [{**p, "contest": contests[p["contestId"]]} for _, problems in made for p in problems]
            return Counter(mashup.select_contiguous(candidates, [(1700, 1700)] * 2, training.key, set(), Counter(), seed, mashup.NO_LIMITS, 0,
                                                    standalone)[0][0]["contestId"] for seed in range(400))
        many = self.round_of(501, {f"{letter}{n}": 1700 for letter in "ABCDEF" for n in (1, 2, 3)})
        few = self.round_of(502, {"A": 1700, "B": 1700})
        self.assertAlmostEqual(draws((), many, few)[501], 200, delta=45)
        favored = draws({502}, many, few)
        self.assertGreater(favored[502], 2 * favored[501])
        self.assertGreater(favored[501], 0, "the others stay available")
        contests = gitgud_core.index_contests([contest(501), contest(801, "2", 501, ROUND + 501), contest(502, "2"), contest(503, "1 + Div. 2")])
        self.assertEqual([cid for cid, c in contests.items() if gitgud_core.standalone_div2(c)], [502])

    def test_a_window_respects_preferences_and_reserve(self):
        whole = {"C": 1900, "D": 1700, "E": 1900}
        self.only(self.round_of(501, whole, "1"), self.round_of(502, whole, "1"), self.round_of(503, whole))
        self.histories["tester"] = [submission(1, problem(502, "A"))]
        found = {}
        for name, args in (("default", []), ("scoped", ["--preserve-divs", "1"]), ("any", ["--no-preserve-unseen"]),
                           ("reserve", ["--no-preserve-unseen", "--reserve-contests", "1:1"])):
            found[name] = set()
            for seed in range(25):
                self.forget()
                found[name].add(self.make(self.CDE, "--contiguous", "--seed", str(seed), *args)[0])
        self.assertEqual(found, {"default": {"502C"}, "scoped": {"502C", "503C"}, "any": {"501C", "502C", "503C"}, "reserve": {"502C", "503C"}})
        self.only(self.round_of(501, whole, "1"))
        self.assertIn("untouched rounds", self.assert_refused("reserve-contests", self.CDE, "--contiguous", "--reserve-contests", "1:1"))
        self.make(self.CDE, "--contiguous", "--reserve-contests", "1:1", "--no-reserve-contests")

    # --- --reserve-contests -----------------------------------------------------------

    def test_the_reserve_is_spent_down_to_its_floor_and_no_further(self):
        """Nothing is ever submitted: the reservations alone count."""
        self.world([contest(n) for n in range(501, 507)] + [contest(507, "2")],
                   [problem(n) for n in range(501, 507)] + [problem(507, letter) for letter in "ABC"])
        reserve = ["--reserve-contests", "1,combined:4", "--no-preserve-unseen"]
        for before in (6, 5):
            self.make("1700-1700", "--divs", "1", *reserve)
            self.assertEqual(self.untouched(), {"before": before, "after": before - 1})
        self.assert_refused("smaller reserve", "1700-1700", "--divs", "1", *reserve)
        for seed in range(2):
            self.assertEqual([c[:3] for c in self.make("1700-1700", "--seed", str(seed), *reserve)], ["507"], "the rest is unrestricted")
            self.assertNotIn("warning", self.output)
        self.assertEqual(self.untouched(), {"before": 4, "after": 4})
        self.assertEqual(self.latest()["parameters"]["reserve"]["divs"], ["1", "combined"], "one total for both")
        more = ["--reserve-contests", "1:5", "--no-preserve-unseen", "--no-progress"]
        codes = self.make("1700-1700", *more)
        self.assertEqual(codes[0][:3], "507", "below the floor, only what costs nothing")
        self.assertIn("warning: tester already has fewer untouched rounds than --reserve-contests keeps (4 of 5)", self.output)
        self.assertNotRegex(self.output, r"50\d|Codeforces Round|1700")
        self.assert_refused("reserve-contests", "1700-1700", *more)
        self.assertEqual(self.make("1700-1700", "--reserve-contests", "1:0")[0][-2:], "F1", "0 is no limit")
        self.assertNotIn("reserve", self.latest()["parameters"])

    def test_several_problems_of_a_round_cost_it_once_and_a_shared_one_costs_every_round(self):
        self.world([contest(501), contest(502)], [problem(501, letter) for letter in "ABC"] + [problem(502, "A", 1800)])
        self.assertEqual(sorted(self.make("1700-1700,1700-1700,1700-1700", "--reserve-contests", "1:1")), ["501A", "501B", "501C"])
        self.assertEqual(self.untouched(), {"before": 2, "after": 1})
        self.forget()
        self.assert_refused("reserve", "1700-1700,1800-1800", "--reserve-contests", "1:1")  # each fits alone, both don't
        shared = [contest(501), contest(801, "2", 501, ROUND + 501), contest(502)]
        self.world(shared, [problem(501, "A", name="Shared"), problem(801, "C", name="Shared"), problem(502, "B", 1900)])
        self.assert_refused("reserve", "1700-1700", "--reserve-contests", "1,2:2", "--divs", "2")
        self.make("1700-1700", "--reserve-contests", "1,2:1", "--divs", "2")
        self.assertEqual(self.untouched(), {"before": 3, "after": 1})
        self.assertEqual(self.make("1900-1900", "--reserve-contests", "2:0", "--reserve-contests", "1:0"), ["502B"])

    def test_which_rounds_the_reserve_counts(self):
        new_year = 1672531200  # 2023-01-01 00:00 UTC
        listed = {501: contest(501, at=new_year - 1), 502: contest(502, at=new_year), 503: contest(503, "1 + Div. 2"),
                  504: contest(504, "2"), 505: {**contest(505), "phase": "CODING"}, 506: contest(506), 507: contest(507),
                  508: {**contest(508), "phase": "FINISHED"}, 509: {**contest(509), "name": "Kotlin Heroes 3"}}
        problems = [problem(n) for n in (501, 502, 503, 504, 505, 508, 509)] + [problem(507, "01")]  # 506 has none, 507 none to use
        del problems[5]["rating"]
        problemset, contests = {"problems": problems}, gitgud_core.index_contests(listed.values())

        def counted(divs, first=2022, last=2025):
            return gitgud_core.reserve_contests(problemset, contests, divs, first, last)
        self.assertEqual(counted({"1", "combined"}), {501, 502, 503, 508})
        self.assertEqual(counted({"1"}, 2023), {502, 508}, "years are UTC")
        self.assertEqual(counted({"1"}, 2022, 2022), {501})
        self.assertEqual(counted({"2"}), {504})

    def test_everything_that_exposes_a_round_takes_it_out_of_the_reserve(self):
        numbers = range(501, 508)
        self.world([contest(n) for n in numbers] + [contest(801, "2", 501, ROUND + 501), contest(901, "2")],
                   [problem(n, letter) for n in numbers for letter in "AB"] + [problem(901, "C")])
        self.histories["tester"] = [submission(1, problem(801, "D", name=f"{NAME} 501 A"), "WRONG_ANSWER")]
        old = {"problem": problem(502, "A"), "id": "s", "started_at": ROUND, "ended_at": ROUND + 9, "status": "replaced"}
        training.save_json(gitgud_core.USER_CACHE, {"tester": {
            "active": {**problem(503, "A"), "picked_at": ROUND, "session_id": "now"}, "suggestions": [problem(504, "A")],
            "training": {"sessions": [old]}}})
        training.save_json(gitgud_core.NOTES_FILE, {"tester": {"sessions": {"x": {"problem": problem(505, "A")}}}})
        self.make("1700-1700", "--divs", "2", "--no-preserve-unseen", "--reserve-contests", "1:1")
        self.assertEqual(self.untouched(), {"before": 2, "after": 2})

    def test_each_participant_has_their_own_reserve(self):
        self.world([contest(n) for n in (501, 502, 503)], [problem(n, rating=rating) for n, rating in ((501, 1700), (502, 1800), (503, 1900))])
        self.histories = {"tester": [submission(1, problem(501, "A"))], "peer": [submission(2, problem(502, "A"), handle="Peer")]}
        both = ["--handles", "Peer", "--reserve-contests", "1:1", "--no-preserve-unseen"]
        # Together these touch two rounds, but only one that is new for each of them.
        self.assertEqual(self.make("1700-1700,1800-1800", *both), ["501F1", "502F1"])
        self.assertEqual((self.untouched("tester"), self.untouched("peer")), ({"before": 2, "after": 1},) * 2)
        self.forget()
        self.assertEqual(self.make("1700-1700,1900-1900", *both[2:]), ["501F1", "503F1"])
        self.forget()
        self.assert_refused("reserve", "1700-1700,1900-1900", *both)

    def test_the_budget_needs_more_than_matching_and_greedy_choices(self):
        # 502 is the only round that covers both slots, whatever looks better for the first.
        self.world([contest(n) for n in range(501, 507)],
                   [problem(n) for n in (501, 502, 503, 504)] + [problem(n, "G", 1900) for n in (502, 505, 506)])
        for seed in range(10):
            self.forget()
            self.assertEqual(self.make("1700-1700,1900-1900", "--reserve-contests", "1:5", "--seed", str(seed)), ["502F1", "502G"])
        self.problems = [p for p in self.problems if p["contestId"] != 502]
        self.save_catalog()
        self.forget()
        self.assert_refused("reserve", "1700-1700,1900-1900", "--reserve-contests", "1:4")
        self.assertEqual(len(self.make("1700-1700,1900-1900", "--reserve-contests", "1:3")), 2)

    def test_the_copy_of_a_task_that_fits_the_budget_is_used(self):
        """The hard version is Div. 1 material only; the easy one is also in the Div. 2 round, which must stay untouched."""
        self.world([contest(501), contest(801, "2", 501, ROUND + 501), contest(502, "2")],
                   [problem(501, "B1", name="Magic"), problem(501, "B2"), problem(801, "D", name="Magic")])
        for seed in range(8):
            self.forget()
            self.assertEqual(self.make("1700-1700", "--reserve-contests", "2:1", "--seed", str(seed)), ["501B2"])

        # In a mashup that has to touch a Div. 2 round anyway (504), the first slot still doesn't need to.
        self.world([*self.contests, contest(504, "2")], [*self.problems, problem(504, "A"), problem(504, "B", 1900)])
        for seed in range(12):
            self.forget()
            self.assertEqual(self.make("1700-1700,1900-1900", "--preserve-divs", "2", "--seed", str(seed)), ["501B2", "504B"])

    def test_a_round_that_only_a_teammate_knows_still_counts_for_the_reserve(self):
        self.world([contest(501), contest(502, "2")], [problem(501), problem(502)])
        self.histories["peer"] = [submission(1, problem(501, "A"), handle="Peer")]
        team = ["1700-1700", "--handles", "Peer"]
        self.assertEqual(self.make(*team), ["501F1"], "touched rounds come first")
        self.forget()
        self.assertEqual(self.make(*team, "--reserve-contests", "1:1"), ["502F1"])
        self.assertIn("warning: peer already has", self.output)

    # --- other terminals ------------------------------------------------------------

    def compete(self, change):
        """Another terminal calls `change()` once this one has chosen its problems."""
        real = mashup.generate

        def generate(*args):
            record = real(*args)
            change()
            return record
        return patch.object(mashup, "generate", side_effect=generate)

    def reserve_elsewhere(self, p):
        history = mashup.History(self.path)
        local_id = f"{p['contestId']:016x}"
        manifest = {"v": 1, "id": local_id, "name": "gitgud " + local_id, "durationMinutes": 60,
                    "problems": [{"letter": "A", "contestId": p["contestId"], "index": p["index"]}]}
        history.import_manifest(manifest, "tester", self.now)
        history.save()

    def test_a_competing_reservation_cannot_break_the_floor(self):
        self.world([contest(n) for n in (501, 502, 503)], [problem(501), problem(502, rating=1900), problem(503, rating=2100)])
        args = ["1700-1700", "--reserve-contests", "1:2"]
        with self.compete(lambda: self.reserve_elsewhere(problem(502, rating=1900))):
            with self.assertRaisesRegex(SystemExit, "run the same command again"):
                self.make(*args)
        self.assertEqual([r["preset"] for r in self.records()], ["imported"], "only what the other one saved")
        self.browser.assert_not_called()
        self.forget()

        def pick_elsewhere():
            cache = gitgud_core.load_json(gitgud_core.USER_CACHE)
            cache["tester"]["active"] = {**problem(503), "picked_at": self.now, "session_id": "other"}
            training.save_json(gitgud_core.USER_CACHE, cache)
        with self.compete(pick_elsewhere), self.assertRaisesRegex(SystemExit, "Nothing was saved"):
            self.make(*args)
        self.assertFalse(self.path.exists())

    def test_a_competing_reservation_that_leaves_room_is_kept_next_to_this_one(self):
        self.world([contest(n) for n in (501, 502, 503)], [problem(501), problem(502, rating=1900), problem(503, rating=2100)])
        with self.compete(lambda: self.reserve_elsewhere(problem(502, rating=1900))):
            self.assertEqual(self.make("1700-1700", "--reserve-contests", "1:1"), ["501F1"])
        self.assertEqual([r["preset"] for r in self.records()], ["imported", "test"])
        self.assertEqual(self.untouched(), {"before": 2, "after": 1}, "counted with the other one")
        with self.compete(lambda: self.reserve_elsewhere(problem(503, "Z"))):
            self.forget()
            self.make("1700-1700")  # without a reserve nothing changes
        self.assertEqual(len(self.records()), 2)

    # --- all together -----------------------------------------------------------------

    def test_all_three_from_a_profile_to_the_report(self):
        four = {"B": 1500, "C": 1900, "D": 2000, "E": 2300}
        self.only(self.round_of(501, four, "1"), self.round_of(502, four), self.round_of(503, {**four, "D": 2300}),
                    self.round_of(504, {"A": 1500}, "1 + Div. 2"))
        gitgud_core.CONFIG_FILE.write_text(
            "--handle Tester\n--no-progress\n[all]\n--divs 1,2,combined\n--contiguous --preserve-divs 1,combined\n"
            "--reserve-contests 1,combined:2\n")
        record = self.prepare_native("--profile", "all")
        self.assertEqual([p["index"] for p in record["originals"].values()], list("BCDE"))
        self.assertEqual({p["contestId"] for p in record["originals"].values()}, {502})
        self.assertEqual(record["parameters"]["reserve"], {"divs": ["1", "combined"], "minimum": 2, "untouched": {"tester": {"before": 2, "after": 2}}})
        path = self.root / "export.json"
        shown = [self.run_mashup(*args, "--profile", "all") for args in (["status"], ["--list"], ["export", str(path)], ["report", "--no-benchmark"])]
        for output in shown:
            self.assertNotRegex(output, r"\b50\d\b|Codeforces Round|Secret|\b(1500|1900|2300)\b|contiguous|reserve")
        self.assertIn("Solved 2/4", shown[-1])
        self.assertEqual(json.loads(path.read_text()), record["manifest"])
        self.assertIn("Accepted solution", self.run_mashup("resubmit", "--profile", "all"))
        self.save_catalog()
        self.run_mashup("--profile", "all", "--no-contiguous", "--no-open", "--define-preset", "one:30:2300-2300", "--preset", "one")
        self.assertEqual(self.latest()["parameters"]["mode"], "artificial")
        self.assertEqual(self.latest()["originals"]["A"]["contestId"], 503)

    def test_records_from_before_these_options_still_work(self):
        record = self.prepare_native()
        self.save_catalog()
        for parameters in ({}, {k: v for k, v in record["parameters"].items() if k not in ("mode", "preserve_divs")}):
            training.save_json(self.path, {"version": 1, "mashups": [{**record, "parameters": parameters}]})
            self.assertIn("Solved 2/4", self.run_mashup("report", "--no-benchmark"))
            self.assertIn("finished", self.run_mashup("status"))
            count = len(self.problems)
            self.run_mashup("--reserve-contests", "1:1", "--no-open", "--define-preset", "one:30:1500-2900", "--preset", "one")
            self.assertEqual(self.untouched(), {"before": count - 4, "after": count - 5}, "their problems count as reserved")

    def test_help_explains_the_preference_and_the_limit(self):
        with redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit):
            gitgud.main(["mashup", "--help"])
        for text in ("gitgud mashup --reserve-contests 1,combined:10 ", "--no-preserve-divs", "--no-contiguous", "--no-reserve-contests",
                     "preference", "limit"):
            self.assertIn(text, out.getvalue())

    def test_small_random_catalogs_against_every_possible_mashup(self):
        """Existence, limits and preferences, compared with an exhaustive search that counts with exposure() itself."""
        outcomes = Counter()
        for seed in range(260):
            with self.subTest(seed):
                outcomes[self.compare_with_every_mashup(random.Random(seed))] += 1
        for mode in ("artificial", "contiguous"):
            self.assertGreater(outcomes[mode, "found"], 25, outcomes)
            self.assertGreater(outcomes[mode, "only the reserve forbids it"], 4, outcomes)

    def compare_with_every_mashup(self, rng):
        contests, problems = [], []
        for n in range(rng.randint(2, 5)):
            divisions = rng.choice([["1"], ["2"], ["1", "2"], ["1 + Div. 2"]])
            made = [contest(501 + n + 100 * i, division, at=ROUND + n) for i, division in enumerate(divisions)]
            contests += made
            for c in made:
                for letter in "ABCD"[:rng.randint(2, 4)]:
                    if rng.random() < .1:
                        continue
                    for version in rng.choice([[""], [""], [""], ["1", "2"]]):
                        name = f"task {n} {rng.randint(1, 5)}" if len(made) > 1 else None  # some are in both divisions
                        name = f"Flip {n} (Version {letter})" if rng.random() < .1 else name
                        problems.append(problem(c["id"], letter + version, rng.randrange(1600, 2100, 100), name))
        contests = gitgud_core.index_contests(contests)
        problemset = {"problems": problems, "problemStatistics": []}
        ranges = [(low, low + rng.choice([0, 100, 200])) for low in (rng.randrange(1600, 2000, 100) for _ in range(rng.randint(2, 3)))]
        contiguous, tolerance, scoped, minimum = rng.random() < .5, rng.choice([0, 100]), rng.random() < .5, rng.randint(0, 5)
        args = gitgud.parse_args(["mashup", f"--define-preset=x:9:{','.join(f'{a}-{b}' for a, b in ranges)}", "--preset=x",
                                  f"--divs={rng.choice(['1,2,combined', '2', '1,combined'])}", f"--seed={rng.randint(0, 99)}",
                                  "--handles=peer", f"--contiguous-tolerance={tolerance}", f"--reserve-contests=1,combined:{minimum}",
                                  *(["--contiguous"] if contiguous else []), *(["--preserve-divs=1,combined"] if scoped else [])])

        # What each participant has seen, and what each problem would touch, both as exposure() says.
        people, seen, liked = {}, set(), Counter()
        for handle in args.participants:
            user = {"suggestions": rng.sample(problems, min(len(problems), rng.randint(0, 2)))}
            tracker = training.Tracker({}, problems, contests, lambda p: gitgud_core.problem_identity(p, contests), self.now)
            exposed, people[handle], _ = mashup.exposure(user, tracker, [])
            seen |= exposed
            liked.update(people[handle])
        codes = {training.key(p): p for p in problems}
        touches = {code: mashup.exposure({"suggestions": [p]}, tracker, [])[1] for code, p in codes.items()}
        reserve = gitgud_core.reserve_contests(problemset, contests, {"1", "combined"}, 2022, 2100)
        to_save = {cid for cid in contests if gitgud_core.round_categories(contests[cid]["name"]) & {"1", "combined"}}
        margin = tolerance if contiguous else 0
        candidates = gitgud_core.build_candidates(problemset, contests, args, (min(a for a, _ in ranges) - margin, max(b for _, b in ranges) + margin))
        free = [p for p in candidates if not mashup.has_problem(p, seen, tracker.identify)]
        tasks = mashup.group_tasks(sorted(free, key=training.key), tracker.identify)

        def every_mashup(margin):
            for chosen in product(*([p for p in free if a - margin <= p["rating"] <= b + margin] for a, b in ranges)):
                letters = [ord(p["index"][0]) for p in chosen]
                if len({tasks[training.key(p)] for p in chosen}) == len(chosen) and (not contiguous or (
                        len({p["contestId"] for p in chosen}) == 1 and letters == list(range(letters[0], letters[0] + len(letters))))):
                    yield chosen

        def touched(chosen):
            return set().union(*(touches[training.key(p)] for p in chosen))

        def within_reserve(chosen):
            return all(len(touched(chosen) & (reserve - known)) <= max(0, len(reserve - known) - minimum) for known in people.values())

        def losses(chosen):
            return len({c for c in touched(chosen) & to_save if any(c not in known for known in people.values())})

        applied, possible = 0, [c for c in every_mashup(0) if within_reserve(c)]
        if not possible and margin:
            applied, possible = margin, [c for c in every_mashup(margin) if within_reserve(c)]
        with redirect_stderr(io.StringIO()):
            limits = gitgud_mashup_cli.mashup_limits(args, contests, tracker, people, reserve if minimum else set(), minimum)
        mode = "contiguous" if contiguous else "artificial"
        try:
            record = mashup.generate(args, candidates, tracker.identify, gitgud_core.round_categories, seen, liked, self.now, limits)
        except RuntimeError as error:
            self.assertEqual(possible, [])
            self.assertEqual("--reserve-contests" in str(error), any(every_mashup(margin)), "the message says what stands in the way")
            return mode, "only the reserve forbids it" if any(every_mashup(margin)) else "impossible"
        chosen = tuple(record["originals"].values())
        self.assertIn([training.key(p) for p in chosen], [[training.key(p) for p in c] for c in possible])
        self.assertEqual(record["parameters"].get("applied_tolerance", 0), applied)
        if scoped:
            self.assertEqual(losses(chosen), min(map(losses, possible)))
        return mode, "found"


if __name__ == "__main__":
    unittest.main()
