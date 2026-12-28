import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import gitgud
import gitgud_core
import gitgud_artifacts as artifacts
import gitgud_coach as coach
import gitgud_digest as digest
import gitgud_hints as hints
import gitgud_mashup as mashup
import gitgud_training as training


class DigestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cache_path = self.root / "cache" / "solved_cache.json"
        self.catalog_path = self.root / "cache" / "catalog_cache.json"
        self.notes_path = self.root / "data" / "notes.json"
        self.config_path = self.root / "config" / "config"
        for name, value in (
            ("USER_CACHE", str(self.cache_path)),
            ("CATALOG_CACHE", str(self.catalog_path)),
            ("CONFIG_FILE", str(self.config_path)),
            ("NOTES_FILE", str(self.notes_path)),
        ):
            p = patch.object(gitgud_core, name, value)
            p.start()
            self.addCleanup(p.stop)

        self.now = 1766700000
        self.contests = [
            {"id": 1817, "name": "Codeforces Round 869 (Div. 1)", "startTimeSeconds": self.now - 100 * 86400, "durationSeconds": 7200, "type": "CF", "phase": "FINISHED"},
            {"id": 1975, "name": "Codeforces Round 947 (Div. 1 + Div. 2)", "startTimeSeconds": self.now - 20 * 86400, "durationSeconds": 7200, "type": "CF", "phase": "FINISHED"},
        ]
        self.problems = [
            {"contestId": 1817, "index": "C", "name": "Similar Polynomials", "rating": 2400, "tags": ["math", "combinatorics"], "type": "PROGRAMMING"},
            {"contestId": 1975, "index": "D", "name": "Paint the Tree", "rating": 1900, "tags": ["trees", "dfs and similar"], "type": "PROGRAMMING"},
            {"contestId": 1975, "index": "E", "name": "Chain Queries", "rating": 2100, "tags": ["trees", "data structures"], "type": "PROGRAMMING"},
        ]
        training.save_json(self.catalog_path, {
            "updated_at": self.now - 600,
            "contests": self.contests,
            "problemset": {"problems": self.problems, "problemStatistics": [
                {"contestId": p["contestId"], "index": p["index"], "solvedCount": 1234} for p in self.problems
            ]},
        })
        # Active session on 1817C + saved VC on 1975
        self.active_sid = "sess_active_001"
        training.save_json(self.cache_path, {
            "tester": {
                "last_checked": self.now - 1000,
                "submission_format": gitgud_core.SUBMISSION_FORMAT,
                "active": {**self.problems[0], "picked_at": self.now - 1800, "session_id": self.active_sid},
                "suggestions": [],
                "training": {
                    "submissions": {
                        "1": {"id": 1, "contestId": 1817, "creationTimeSeconds": self.now - 900, "verdict": "WRONG_ANSWER",
                              "passedTestCount": 3, "problem": self.problems[0],
                              "author": {"participantType": "PRACTICE", "members": [{"handle": "tester"}]}},
                    },
                    "sessions": [
                        {"id": self.active_sid, "problem": self.problems[0], "started_at": self.now - 1800,
                         "status": "active", "attempts": 1, "failed_attempts": 1, "first_submission_at": self.now - 900},
                    ],
                    "virtual_reports": {
                        "1975:1": {"contestId": 1975, "name": self.contests[1]["name"], "started_at": self.now - 5 * 86400,
                                   "duration_seconds": 7200, "finished": True, "score": 1500, "penalty": 0,
                                   "scoring_validated": True, "rank": 200, "field_size": 1000,
                                   "performance": {"rating": 2250, "bound": "~"}, "prior_exposure": [], "notes": [],
                                   "problems": [{"problem": self.problems[1], "status": "solved", "attempts": 1,
                                                 "failed_attempts": 0, "first_submission_at": self.now - 5 * 86400 + 600,
                                                 "solved_elapsed_seconds": 600, "points": 1500}]},
                    },
                    "live_reports": {
                        "1975:2": {"contestId": 1975, "name": self.contests[1]["name"], "started_at": self.now - 8 * 86400, "mode": "CONTESTANT",
                                   "duration_seconds": 7200, "finished": True, "score": 1000, "penalty": 0, "scoring_validated": True,
                                   "official": True, "official_rank": 77, "rating_change": {"old": 2200, "new": 2150},
                                   "rank": 70, "field_size": 1000, "performance": {"rating": 2050, "bound": "~"}, "prior_exposure": [],
                                   "notes": [], "problems": [{"problem": self.problems[1], "status": "attempted, unsolved", "attempts": 2,
                                                              "failed_attempts": 2, "first_submission_at": self.now - 8 * 86400 + 600,
                                                              "solved_elapsed_seconds": None, "points": 0}]},
                    },
                    "baseline": {"current_rating": 2200},
                },
            }
        })
        # Two mashups: m_finished (finished with open letter B -> upsolving!) and m_generated (newer, not started)
        self.m_fin_id = "1111111111111111"
        self.m_gen_id = "2222222222222222"
        hist = mashup.History(self.root / "data" / "mashups.json")
        hist.records = [
            {
                "manifest": {"v": 1, "id": self.m_fin_id, "name": "gitgud " + self.m_fin_id, "durationMinutes": 105,
                             "problems": [{"letter": "A", "contestId": 1975, "index": "D"},
                                          {"letter": "B", "contestId": 1975, "index": "E"}]},
                "created_at": self.now - 2 * 86400, "preset": "trio", "seed": 1, "parameters": {},
                "handles": ["tester"], "contest_id": 555001,
                "originals": {"A": {**self.problems[1], "solvedCount": 2000}, "B": {**self.problems[2], "solvedCount": 900}},
                "reports": {"tester": {
                    "started_at": self.now - 2 * 86400 + 100, "duration_seconds": 105 * 60, "finished": True,
                    "synced_at": self.now - 2 * 86400 + 7000, "mode": "VIRTUAL", "handle": "tester",
                    "score": 1, "penalty": 20, "pending": False,
                    "problems": {
                        "A": {"attempts": 1, "failed_attempts": 0, "first_submission_at": self.now - 2 * 86400 + 1300,
                              "solved_at": self.now - 2 * 86400 + 1300, "pending": False, "solved": True, "incomplete": False, "rejected": 0},
                        "B": {"attempts": 0, "failed_attempts": 0, "first_submission_at": None,
                              "solved_at": None, "pending": False, "solved": False, "incomplete": False, "rejected": 0},
                    },
                    "submissions": [{"at": self.now - 2 * 86400 + 1300, "letter": "A", "id": 50, "verdict": "OK"}],
                    "participants": [{"handle": "tester", "mode": "VIRTUAL", "score": 1, "rank": 1, "penalty": 20}],
                    "later_submissions": [],
                }},
            },
            {
                "manifest": {"v": 1, "id": self.m_gen_id, "name": "gitgud " + self.m_gen_id, "durationMinutes": 105,
                             "problems": [{"letter": "A", "contestId": 1817, "index": "C"}]},
                "created_at": self.now - 3600, "preset": "trio", "seed": 2, "parameters": {},
                "handles": ["tester"], "contest_id": None,
                "originals": {"A": {**self.problems[0], "solvedCount": 1234}},
                "reports": {},
            },
        ]
        hist.save()

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with patch.object(gitgud_core, "now_ts", return_value=self.now), redirect_stdout(out), redirect_stderr(err):
            try:
                gitgud.main(argv)
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 1
        return code, out.getvalue(), err.getvalue()

    def test_overview_mashup_pointers_and_strict_spoiler_protection(self):
        code, out, err = self.run_cli(["digest", "--handle", "tester", "--format", "json"])
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["freshness"]["mode"], "cached")
        # Mashup pointers distinguish generated vs finished vs upsolving!
        ptrs = data["mashups"]["pointers"]
        self.assertEqual(ptrs["latest_generated"], self.m_gen_id)
        self.assertEqual(ptrs["latest_started"], self.m_fin_id)
        self.assertEqual(ptrs["latest_finished"], self.m_fin_id)
        self.assertEqual(ptrs["currently_upsolving"], [self.m_fin_id])
        # Active problem MUST NOT leak rating, solvedCount, or tags without --show-details/--show-topics!
        ap = data["active_problem"]["problem"]
        self.assertNotIn("rating", ap)
        self.assertNotIn("solvedCount", ap)
        self.assertNotIn("tags", ap)

        # Markdown format renders cleanly from the same structure
        code_md, md_out, _ = self.run_cli(["digest", "--handle", "tester", "--format", "markdown"])
        self.assertEqual(code_md, 0)
        self.assertIn("# gitgud digest", md_out)
        self.assertNotIn("2400", md_out)

    def test_current_digest_spoiler_free_and_with_explicit_flags(self):
        code, out, err = self.run_cli(["digest", "--current", "--include-statement", "--include-code",
                                       "--handle", "tester", "--format", "json"])
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertNotIn("2400", out)
        self.assertNotIn("combinatorics", out)
        # Missing statement & code reported explicitly in freshness.unavailable
        comps = {u["component"] for u in data["freshness"]["unavailable"]}
        self.assertIn("statement", comps)
        self.assertIn("code", comps)

        # With --show-details --show-topics they appear
        code2, out2, _ = self.run_cli(["digest", "--current", "--show-details", "--show-topics",
                                       "--handle", "tester", "--format", "json"])
        self.assertEqual(code2, 0)
        d2 = json.loads(out2)
        self.assertEqual(d2["session"]["problem"]["rating"], 2400)
        self.assertEqual(d2["session"]["problem"]["tags"], ["math", "combinatorics"])

    def test_mashup_selectors_and_blind_spoiler_filtering(self):
        # Resolve upsolving mashup, letter B (unsolved -> MUST NOT leak 1975E, "Chain Queries", 2100, or "data structures")
        code, out, err = self.run_cli(["digest", "--mashup", "upsolving", "--problem", "B",
                                       "--handle", "tester", "--format", "json"])
        self.assertEqual(code, 0, err)
        self.assertNotIn("1975", out)
        self.assertNotIn("Chain Queries", out)
        self.assertNotIn("2100", out)
        self.assertNotIn("data structures", out)
        data = json.loads(out)
        self.assertEqual(data["mashup"]["local_id"], self.m_fin_id)
        self.assertEqual(list(data["mashup"]["problems"].keys()), ["B"])

        # latest-generated resolves m_gen_id (unattached) and leaks nothing about 1817C
        code2, out2, _ = self.run_cli(["digest", "--mashup", "latest-generated", "--handle", "tester", "--format", "json"])
        self.assertEqual(code2, 0)
        self.assertNotIn("1817", out2)
        self.assertNotIn("Similar Polynomials", out2)
        self.assertEqual(json.loads(out2)["mashup"]["local_id"], self.m_gen_id)

    def test_the_notes_on_a_mashup_have_their_number_confidence_and_grade(self):
        start = self.now - 2 * 86400 + 100
        for at, *note in ((60, "A", "greedy", "80"), (90, "B", "no idea yet"), (120, "B", "hld?", "30"), (6400, "B", "it was hld", "90")):
            with patch.object(self, "now", start + at):
                self.assertEqual(self.run_cli(["mashup", "note", *note, "--id", self.m_fin_id, "--handle", "tester"])[0], 0)
        ungraded = self.text_cli("digest", "--mashup", self.m_fin_id)
        self.assertIn("| 1m 0s | A | note (80%) | greedy |", ungraded)
        self.assertIn("| 1m 30s | B | note | no idea yet |", ungraded)
        self.assertEqual(self.run_cli(["mashup", "grade", "555001", "1+", "3-", "4+", "--handle", "tester"])[0], 0)
        whole = self.json_cli("digest", "--mashup", self.m_fin_id)["mashup"]
        events = [e for e in whole["contest_timeline"] + whole["upsolve_timeline"] if e["type"] == "note"]
        self.assertEqual(events[2], {"at": start + 120, "elapsed_seconds": 120, "letter": "B", "type": "note", "number": 3, "text": "hld?",
                                     "confidence": 30, "correct": False})
        self.assertEqual([(e["number"], e["confidence"], e["correct"]) for e in events], [(1, 80, True), (2, None, None), (3, 30, False), (4, 90, True)])
        self.assertEqual((events[3]["since_end_seconds"], len(whole["upsolve_timeline"])), (100, 1))
        letter = self.json_cli("digest", "--mashup", self.m_fin_id, "--problem", "B")["mashup"]
        self.assertEqual([e["number"] for e in letter["contest_timeline"] + letter["upsolve_timeline"]], [2, 3, 4], "the numbers that `grade` takes")
        text = self.text_cli("digest", "--mashup", self.m_fin_id)
        for line in ("| Elapsed | Letter | Type | Graded | Detail |", "| 1m 0s | A | note (80%) | correct | greedy |", "| 2m 0s | B | note (30%) | incorrect | hld? |",
                     "| 20m 0s | A | submission |  | AC |", "| 1m 40s | B | note (90%) | correct | it was hld |"):
            self.assertIn(line, text)
        self.assertEqual(self.run_cli(["mashup", "note", "A", "not played yet", "50", "--handle", "tester"])[0], 0)
        unplayed = self.json_cli("digest", "--mashup", self.m_gen_id)["mashup"]["contest_timeline"]
        self.assertEqual(unplayed, [{"at": self.now, "letter": "A", "type": "note", "number": 1, "text": "not played yet", "confidence": 50, "correct": None}])

    def test_digest_refresh_is_strictly_read_only_never_closes_active_session(self):
        # Even if Codeforces returns an AC on the active problem 1817C, `digest --refresh` MUST NOT close it or pick a new one!
        ac_sub = {"id": 999, "contestId": 1817, "creationTimeSeconds": self.now - 10, "verdict": "OK",
                  "passedTestCount": 20, "problem": self.problems[0],
                  "author": {"participantType": "PRACTICE", "members": [{"handle": "tester"}]}}
        with patch.object(gitgud_core, "get_json", return_value=[ac_sub]):
            code, out, err = self.run_cli(["digest", "--current", "--refresh", "--handle", "tester", "--format", "json"])
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(data["freshness"]["mode"], "refreshed")
        # Active session is STILL active in solved_cache.json (digest never closes or picks!)
        saved_user = json.loads(self.cache_path.read_text(encoding="utf-8"))["tester"]
        self.assertIsNotNone(saved_user["active"])
        self.assertEqual(saved_user["active"]["session_id"], self.active_sid)
        self.assertEqual(saved_user["training"]["sessions"][0]["status"], "active")

    def test_problem_session_and_vc_scopes(self):
        code, out, _ = self.run_cli(["digest", "--problem", "1817C", "--handle", "tester", "--format", "json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["scope"]["kind"], "problem")

        code, out, _ = self.run_cli(["digest", "--session", self.active_sid, "--handle", "tester", "--format", "json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["session"]["session_id"], self.active_sid)

        code, out, _ = self.run_cli(["digest", "--vc", "1975", "--handle", "tester", "--format", "json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["virtual_contest"]["performance"]["rating"], 2250)

        # Missing VC exits with code 3
        code, _, _ = self.run_cli(["digest", "--vc", "9999", "--handle", "tester", "--format", "json"])
        self.assertEqual(code, 3)

    # --- refreshing one contest ---

    def contest_api(self, **answers):
        """Codeforces after the user solved 1975D in a new virtual participation and then the active problem. Returns
        (what get_json does, when that participation began)."""
        start = self.now - 3 * 86400
        party = {"participantType": "VIRTUAL", "members": [{"handle": "tester"}], "startTimeSeconds": start}
        sent = [{"id": n, "contestId": p["contestId"], "problem": p, "author": author, "verdict": "OK", "passedTestCount": 9,
                 "creationTimeSeconds": at, **({"relativeTimeSeconds": at - start} if n == 70 else {})}
                for n, p, author, at in ((71, self.problems[0], {**party, "participantType": "PRACTICE"}, self.now - 50),
                                         (70, self.problems[1], party, start + 900))]
        answers = {"user.status": sent, "user.rating": [], "contest.ratingChanges": [],
                   "contest.standings": {"contest": self.contests[1], "problems": self.problems[1:], "rows": []}, **answers}

        def respond(method, params=None, verbose=False):
            if isinstance(answers[method], Exception):
                raise answers[method]
            return answers[method]
        return patch.object(gitgud_core, "get_json", side_effect=respond), start

    def test_refreshing_a_contest_saves_its_report_and_closes_nothing(self):
        api, start = self.contest_api()
        for wanted in ("latest", "1975"):
            with api:
                shown = self.json_cli("digest", "--vc", wanted, "--refresh")
            self.assertEqual((shown["scope"]["contest_id"], shown["virtual_contest"]["started_at"]), (1975, start))
            self.assertEqual(shown["freshness"]["unavailable"], [])
        self.assertEqual(self.json_cli("digest", "--vc", "latest")["virtual_contest"]["started_at"], start)
        user = self.user()
        self.assertEqual((user["active"]["session_id"], user["training"]["sessions"][0]["status"]), (self.active_sid, "active"))
        self.assertIn("71", user["training"]["submissions"])

    def test_a_contest_that_cannot_be_refreshed_is_not_one_that_was_never_played(self):
        api, _ = self.contest_api(**{"contest.standings": RuntimeError("Codeforces is down")})
        with api:
            shown = self.json_cli("digest", "--vc", "1975", "--refresh")  # an older participation was saved
            self.assertEqual(shown["virtual_contest"]["performance"]["rating"], 2250)
            (gap,) = shown["freshness"]["unavailable"]
            self.assertEqual(gap["component"], "contest_sync:1975")
            self.assertIn("Codeforces is down", gap["reason"])
            self.edit_user(lambda user: user["training"].update(virtual_reports={}, submissions={}, live_reports={}))
            self.edit_user(lambda user: user.pop("last_checked"))
            for argv, code in ((["--vc", "1975"], 4), (["--vc", "latest"], 4), (["--vc", "1817"], 3), (["--live", "latest"], 3)):
                got, _, err = self.run_cli(["digest", *argv, "--refresh", "--handle", "tester", "--format", "json"])
                self.assertEqual(got, code, err)
            self.assertIn("gitgud vc 1975", self.run_cli(["digest", "--live", "1975", "--refresh", "--handle", "tester"])[2])
        self.assertIn("70", self.user()["training"]["submissions"], "what was synced is kept")

    def test_a_contest_digest_lists_only_the_last_rating_changes(self):
        changes = [{"contestId": n, "newRating": 1500 + n, "ratingUpdateTimeSeconds": n} for n in range(172)]
        self.edit_user(lambda user: user["training"]["baseline"].update(rating_history=changes))
        baseline = self.json_cli("digest", "--live", "latest")["baseline"]
        self.assertEqual((baseline["rated_contests"], baseline["rating_history"]), (172, changes[-digest.BASELINE_CONTESTS:]))
        self.assertEqual(self.user()["training"]["baseline"]["rating_history"], changes)

    def test_hints_never_name_the_original_of_an_open_letter(self):
        text = "Try 1975E (Chain Queries) on a path first"
        recorded = self.json_cli("hint", "record", "--level", "1", "--text", text, "--mashup", self.m_fin_id, "--problem", "B")
        self.json_cli("hint", "evaluate", recorded["hint"]["id"], "--helpful", "--note", "chain queries!")
        everywhere = [recorded, self.json_cli("hint", "list"), self.json_cli("hint", "show", recorded["hint"]["id"]),
                      self.json_cli("digest", "--mashup", self.m_fin_id)]
        for shown in map(json.dumps, everywhere):
            self.assertIn("B (mashup 11111111)", shown)
            self.assertNotIn("1975E", shown)
            self.assertNotIn("chain queries", shown.casefold())
        code, report, err = self.run_cli(["mashup", "report", "--id", self.m_fin_id, "--offline", "--handle", "tester", "--format", "markdown"])
        self.assertEqual(code, 0, err)
        self.assertIn("Try B (mashup 11111111)", report)
        self.assertNotIn("1975E", report)
        # In a hint on another problem, changing the code would tell that 1975E is a letter.
        own = self.json_cli("hint", "record", "--level", "1", "--text", "The trick is as in 1975E", "--session", self.active_sid)
        self.assertEqual(own["hint"]["text"], "The trick is as in 1975E")

    # --- helpers for the regression tests below ---

    def json_cli(self, *argv, code=0):
        got, out, err = self.run_cli([*argv, "--handle", "tester", "--format", "json"])
        self.assertEqual(got, code, err)
        return json.loads(out) if out.strip() else err

    def text_cli(self, *argv, fmt="markdown"):
        code, out, err = self.run_cli([*argv, "--handle", "tester", "--format", fmt])
        self.assertEqual(code, 0, err)
        return out

    def user(self):
        return json.loads(self.cache_path.read_text(encoding="utf-8"))["tester"]

    def edit_user(self, change):
        cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
        change(cache["tester"])
        training.save_json(self.cache_path, cache)

    def edit_mashups(self, change):
        history = mashup.History(self.root / "data" / "mashups.json")
        change({r["manifest"]["id"]: r for r in history.records})
        history.save()

    def submission(self, identifier, verdict, ago, problem=None):
        p = problem or self.problems[0]
        return {"id": identifier, "contestId": p["contestId"], "creationTimeSeconds": self.now - ago, "verdict": verdict,
                "problem": p, "author": {"participantType": "PRACTICE", "members": [{"handle": "tester"}]}}

    def give_up_elsewhere(self):
        """What `gitgud give-up` in another terminal saves."""
        def change(user):
            user["active"] = None
            user["training"]["sessions"][0].update(status="given_up", ended_at=self.now, elapsed_seconds=1800)
        self.edit_user(change)

    def source(self, name, text="int main(){}\n", edited_ago=None):
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        if edited_ago is not None:
            os.utime(path, (self.now - edited_ago, self.now - edited_ago))
        return str(path)

    # --- concurrent runs ---

    def test_a_sync_never_undoes_what_another_terminal_saved_meanwhile(self):
        def api(method, params=None, verbose=False):
            self.give_up_elsewhere()
            return [self.submission(7, "WRONG_ANSWER", 100)]

        for argv in (["digest", "--current", "--refresh"], ["stats"], ["mashup", "resubmit", "--id", self.m_fin_id]):
            with self.subTest(argv[0]):
                self.edit_user(lambda u: (u.update(active={**self.problems[0], "picked_at": self.now - 1800,
                                                           "session_id": self.active_sid}),
                                          u["training"]["sessions"][0].update(status="active"),
                                          u["training"]["submissions"].pop("7", None)))
                with patch.object(gitgud_core, "get_json", side_effect=api):
                    self.run_cli([*argv, "--handle", "tester", "--no-progress"])
                user = self.user()
                self.assertIsNone(user["active"])
                self.assertEqual(user["training"]["sessions"][0]["status"], "given_up")
                self.assertIn("7", user["training"]["submissions"], "and the sync itself is kept")

    def test_two_runs_that_pick_at_once_leave_one_active_problem(self):
        cache, read = gitgud_core.load_cache()
        for user, sid in ((cache["tester"], "mine"),):
            user["active"] = {**self.problems[1], "picked_at": self.now, "session_id": sid}
            user["training"]["sessions"][0].update(status="given_up", ended_at=self.now)
            user["training"]["sessions"].append({"id": sid, "problem": self.problems[1], "started_at": self.now, "status": "active"})

        def other(user):
            user["active"] = {**self.problems[2], "picked_at": self.now, "session_id": "theirs"}
            user["training"]["sessions"].append({"id": "theirs", "problem": self.problems[2], "started_at": self.now, "status": "active"})
        self.edit_user(other)
        gitgud_core.save_cache(cache, read)
        user = self.user()
        self.assertEqual(user["active"]["session_id"], "mine")
        self.assertEqual({s["id"]: s["status"] for s in user["training"]["sessions"]},
                         {self.active_sid: "given_up", "theirs": "replaced", "mine": "active"})

    def test_saving_mashups_keeps_newer_data_and_never_overwrites_a_damaged_file(self):
        path = self.root / "data" / "mashups.json"
        stale, fresh = mashup.History(path), mashup.History(path)
        fresh.attach(fresh.find("tester", self.m_gen_id), 777)
        stale.find("tester", self.m_fin_id)["contest_id"] = 555002
        stale.save()
        saved = {r["manifest"]["id"]: r["contest_id"] for r in mashup.History(path).records}
        self.assertEqual(saved, {self.m_fin_id: 555002, self.m_gen_id: 777})
        # The caller goes on with the record it had, and the next save still knows what it changed.
        stale.find("tester", self.m_fin_id)["contest_id"] = 555003
        stale.save()
        self.assertEqual({r["contest_id"] for r in mashup.History(path).records}, {555003, 777})
        path.write_text("{damaged", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            stale.save()
        self.assertEqual(path.read_text(encoding="utf-8"), "{damaged")

    def test_the_notes_stay_open_to_other_terminals_during_the_postmortem(self):
        session = {**self.user()["training"]["sessions"][0], "status": "solved", "ended_at": self.now, "solved_at": self.now}

        def questions(*_args, **_options):
            self.run_cli(["note", "written meanwhile", "--handle", "tester"])  # would wait forever for the lock
            return {"lesson": "check small cases"}

        with patch.object(gitgud.notes, "ask_postmortem", side_effect=questions), redirect_stdout(io.StringIO()):
            gitgud.run_postmortem("tester", session)
        entry = json.loads(self.notes_path.read_text(encoding="utf-8"))["tester"]["sessions"][self.active_sid]
        self.assertEqual(([n["text"] for n in entry["notes"]], entry["lesson"]), (["written meanwhile"], "check small cases"))

    # --- refresh and freshness ---

    def test_freshness_is_when_gitgud_synced_not_when_the_user_submitted(self):
        self.edit_user(lambda u: u.update(last_checked=self.now - 3 * 86400))
        self.assertIn("doesn't say when", self.json_cli("digest")["freshness"]["stale_warnings"][0])
        with patch.object(gitgud_core, "get_json", return_value=[]):
            self.assertEqual(self.json_cli("digest", "--refresh")["freshness"]["submissions_age_seconds"], 0)
        cached = self.json_cli("digest")["freshness"]
        self.assertEqual((cached["submissions_age_seconds"], cached["stale_warnings"]), (0, []))
        self.assertEqual(cached["newest_submission_at"], self.now - 3 * 86400)

    def test_current_digest_counts_submissions_synced_by_the_same_run(self):
        new = [self.submission(3, "OK", 60), self.submission(2, "WRONG_ANSWER", 300)]
        with patch.object(gitgud_core, "get_json", return_value=new):
            session = self.json_cli("digest", "--current", "--refresh")["session"]
        self.assertEqual((session["attempts"], session["failed_attempts"], session["ac_minute"]), (3, 2, 29))
        self.assertEqual(session["status"], "active", "a digest still closes nothing")
        self.assertEqual(self.user()["training"]["sessions"][0]["attempts"], 1)

    def native_api(self, calls, solved=False, gym=None, fail=()):
        """The signed API for the played mashup: a Gym list without the one that was never started."""
        start = self.now - 7200
        author = {"participantType": "VIRTUAL", "startTimeSeconds": start, "members": [{"handle": "tester"}]}

        def call(method, params):
            calls.append(method)
            if method in fail:
                raise RuntimeError(f"{method} failed")
            if method == "contest.list":
                return gym if gym is not None else [{"id": 555001, "name": f"gitgud {self.m_fin_id}"}]
            if method == "contest.status":
                return [{"id": 90, "contestId": 555001, "creationTimeSeconds": self.now - 60, "verdict": "OK",
                         "problem": {"contestId": 555001, "index": "B"},
                         "author": {"participantType": "PRACTICE", "members": [{"handle": "tester"}]}}] if solved else []
            return {"contest": {"id": 555001, "name": f"gitgud {self.m_fin_id}", "durationSeconds": 6300, "type": "ICPC",
                                "phase": "FINISHED"},
                    "problems": [{"index": "A"}, {"index": "B"}],
                    "rows": [{"party": author, "points": 0, "penalty": 0,
                              "problemResults": [{"points": 0, "rejectedAttemptCount": 0}] * 2}]}
        return call

    def test_refresh_finds_the_contest_just_played_behind_one_never_started(self):
        self.edit_mashups(lambda m: m[self.m_fin_id].update(reports={}, contest_id=None))
        calls = []
        with patch.object(gitgud_core, "get_json", return_value=[]), \
                patch.object(gitgud_core, "private_api", return_value=self.native_api(calls)):
            data = self.json_cli("digest", "--mashup", "latest-finished", "--refresh", "--no-benchmark")
        self.assertEqual((data["mashup"]["local_id"], data["mashup"]["contest_id"]), (self.m_fin_id, 555001))
        self.assertEqual(calls.count("contest.list"), 1, "one request for the Gym list, however many are missing")
        self.assertEqual([u["component"] for u in data["freshness"]["unavailable"]], [f"mashup_sync:{self.m_gen_id}"])

    def test_refresh_fetches_a_finished_mashup_again_for_its_upsolves(self):
        with patch.object(gitgud_core, "get_json", return_value=[]), \
                patch.object(gitgud_core, "private_api", return_value=self.native_api([], solved=True)):
            data = self.json_cli("digest", "--mashup", self.m_fin_id, "--refresh", "--no-benchmark")
        self.assertEqual(data["mashup"]["synced_at"], self.now)
        self.assertEqual(data["mashup"]["upsolved_letters"], ["B"])

    def test_a_failed_mashup_sync_shows_the_saved_result_and_says_so(self):
        with patch.object(gitgud_core, "get_json", return_value=[]), \
                patch.object(gitgud_core, "private_api", return_value=self.native_api([], fail=("contest.standings",))):
            data = self.json_cli("digest", "--mashup", self.m_fin_id, "--refresh", "--no-benchmark")
        self.assertEqual(data["mashup"]["solved_count"], 1)
        self.assertIn("showing the results saved", data["freshness"]["unavailable"][0]["reason"])

    def test_an_explicit_cache_folder_still_shows_the_older_log(self):
        """Versions before XDG_CACHE_HOME was respected kept the log in ~/.cache whatever it said."""
        home, xdg = self.root / "home", self.root / "xdg"
        old = home / ".cache" / "gitgud" / "solved_cache.json"
        training.save_json(old, {"tester": self.user()})
        before = old.read_bytes()
        env = {**os.environ, "HOME": str(home), "XDG_CACHE_HOME": str(xdg)}
        script = ("import gitgud_core\nc, read = gitgud_core.load_cache()\nprint(len(c['tester']['training']['sessions']))\n"
                  "c['tester']['active'] = None\ngitgud_core.save_cache(c, read)\n"
                  "print(gitgud_core.load_cache()[0]['tester']['active'], gitgud_core.USER_CACHE)")
        out = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True,
                             cwd=Path(gitgud.__file__).parent, check=True).stdout.split()
        self.assertEqual(out, ["1", "None", str(xdg / "gitgud" / "solved_cache.json")])
        self.assertEqual(old.read_bytes(), before, "the old file is only read")

    # --- spoilers ---

    def leak_review(self):
        """What an agent that had seen the details may have saved."""
        coach.add_review(gitgud_core.coaching_file(), "tester", {
            "scope": {"kind": "mashup", "mashup_id": self.m_fin_id}, "summary": "Never opened 1975E (Chain Queries).",
            "refs": [{"kind": "mashup", "id": self.m_fin_id},
                     {"kind": "problem", "id": "1975E", "name": "Chain Queries", "rating": 2100, "tags": ["data structures"],
                      "url": "https://codeforces.com/contest/1975/problem/E"},
                     {"kind": "session", "id": "s", "rating": 2100}],
            "facts": [{"text": "B had no submission", "evidence": {"contestId": 1975, "index": "E", "rating": 2100}}],
            "interpretations": [{"text": "Skipped chain queries", "tags": ["triage"]}]}, self.now)
        coach.add_review(gitgud_core.coaching_file(), "tester", {
            "scope": {"kind": "problem", "problem": "1817C"}, "summary": "Own practice.",
            "refs": [{"kind": "problem", "id": "1817C", "rating": 2400}]}, self.now + 1)

    def test_saved_reviews_follow_the_spoiler_rules(self):
        self.leak_review()
        secrets = ("1975E", "contest/1975", "Chain Queries", "chain queries", "2100", "data structures", "2400")
        for argv in (["digest", "--mashup", self.m_fin_id], ["digest"], ["coach"], ["coach", "history"], ["coach", "patterns"],
                     ["digest", "--problem", "1817C"]):
            for fmt in ("json", "markdown"):
                with self.subTest(argv, fmt=fmt):
                    text = self.text_cli(*argv, fmt=fmt)
                    self.assertEqual([s for s in secrets if s in text], [])
        reviews = self.json_cli("coach", "history")["reviews"]
        self.assertEqual(reviews[0]["refs"][0]["id"], "1817C", "the user's own practice is no secret")
        self.assertIn("B (mashup 11111111)", reviews[1]["summary"])
        self.assertEqual(reviews[1]["interpretations"][0]["tags"], ["triage"], "themes aren't problem tags")
        self.assertEqual(self.json_cli("coach", "history", "--problem", "1975E")["reviews"], [],
                         "or looking the problem up would tell which letter it is")
        # A command that changes a record shows all of it, also what another agent saved in it before.
        objective, _ = coach.add_objective(gitgud_core.coaching_file(), "tester", {
            "title": "x", "intervention": "y", "relevant_refs": [{"kind": "problem", "id": "1975E", "rating": 2100}]}, self.now)
        updated = json.dumps(self.json_cli("coach", "objective", "update", objective["id"], "--title", "z"))
        self.assertEqual([s for s in secrets if s in updated], [])
        shown = self.json_cli("coach", "history", "--show-details", "--show-topics")["reviews"][1]
        self.assertEqual((shown["refs"][1]["id"], shown["refs"][1]["rating"]), ("1975E", 2100))

    def test_codes_written_with_a_cf_prefix_follow_the_spoiler_rules(self):
        forms = ("CF1975E", "cf1975e", "CF 1975E", "CF-1975E", "Cf1975/E", "cf_1975_E")  # the last: a statement's key
        coach.add_review(gitgud_core.coaching_file(), "tester", {
            "scope": {"kind": "mashup", "mashup_id": self.m_fin_id}, "summary": "Never opened " + ", ".join(forms) + ".",
            "refs": [{"kind": "mashup", "id": self.m_fin_id}, *({"kind": "problem", "id": form} for form in forms)],
            "facts": [{"text": f"({form}) had no submission", "evidence": form} for form in forms],
            "interpretations": ["Skipped cf1975e; CF1817C and CF19750E are other problems"]}, self.now)
        for argv in (["digest", "--mashup", self.m_fin_id], ["digest"], ["coach"], ["coach", "history"]):
            for fmt in ("json", "markdown"):
                with self.subTest(argv, fmt=fmt):
                    self.assertNotRegex(self.text_cli(*argv, fmt=fmt), r"(?i)1975[\W_]?E")
        review = self.json_cli("coach", "history")["reviews"][0]
        letter = "B (mashup 11111111)"
        self.assertEqual(review["summary"], "Never opened " + ", ".join([letter] * len(forms)) + ".")
        self.assertEqual({ref["id"] for ref in review["refs"][1:]}, {letter})
        self.assertEqual(review["interpretations"][0]["text"], f"Skipped {letter}; CF1817C and CF19750E are other problems")
        self.assertIn("CF1975E", self.json_cli("coach", "history", "--show-details")["reviews"][0]["summary"])

    def test_topics_and_mashup_references_do_not_give_away_open_letters(self):
        def fail_b(m):
            report = m[self.m_fin_id]["reports"]["tester"]
            at = report["started_at"] + 2000
            report["problems"]["B"].update(attempts=1, failed_attempts=1, rejected=1, first_submission_at=at)
            report["submissions"].append({"at": at, "letter": "B", "id": 51, "verdict": "WRONG_ANSWER"})
        self.edit_mashups(fail_b)
        wide = ("--min-rating", "1800", "--max-rating", "2500")
        self.assertIsNone(self.json_cli("digest", *wide)["smart_topics"])
        self.assertNotIn("data structures", self.text_cli("digest", *wide))
        self.assertIn("data structures", [t["topic"] for t in self.json_cli("digest", *wide, "--show-topics")["smart_topics"]])
        by_code = self.json_cli("digest", "--problem", "1975E")
        self.assertEqual((by_code["mashups"], by_code["submissions"]), ([], []))
        self.assertEqual(self.json_cli("digest", "--problem", "1975E", "--show-details")["mashups"][0]["letter"], "B")
        self.assertEqual(self.json_cli("digest", "--problem", "1975D")["mashups"][0]["letter"], "A", "solved: nothing to hide")

    def test_lists_hide_what_a_blind_letter_was(self):
        capture = {"v": 1, "kind": "gitgud-statement", "captured_at": 1, "title": "Chain Queries", "statement_markdown": "x",
                   "target": {"kind": "gym", "contestId": 555001, "index": "B"},
                   "source_url": "https://codeforces.com/gym/555001/problem/B"}
        shown = [self.text_cli("statement", "save", "--file", self.source("capture.json", json.dumps(capture)), fmt="json")]
        letter = ("--mashup", self.m_fin_id, "--problem", "B")
        shown.append(self.text_cli("code", "link", self.source("1975E.cpp"), *letter, fmt="json"))
        snapshot = json.loads(shown[-1])["snapshot"]["id"]
        for argv in (["statement", "list"], ["code", "list"], ["code", "list", *letter], ["code", "show", *letter],
                     ["code", "show", "--snapshot", snapshot], ["digest", *letter, "--include-code", "--include-statement"]):
            shown += [self.text_cli(*argv, fmt=fmt) for fmt in ("json", "markdown")]
        for text in shown:
            self.assertNotIn("1975E", text)
            self.assertNotIn("Chain Queries", text)
        self.assertIn("B.cpp", self.text_cli("code", "list"))
        self.assertIn("1975E.cpp", self.text_cli("code", "list", "--show-details"))
        self.assertIn("Chain Queries", self.text_cli("statement", "list", "--show-details"))
        (self.root / "1975E.cpp").unlink()
        gone = self.json_cli("digest", *letter, "--include-code")["mashup"]["problems"]["B"]["code"]
        self.assertNotIn("1975E", gone["unavailable"])

    def test_evidence_and_hypotheses_follow_the_spoiler_rules(self):
        """The fields that link evidence to a hypothesis, and what is computed from them. The user practiced 1975E on its
        own, too: then only the mashup a record is about, here named just by its evidence, says that it is letter B."""
        self.edit_user(lambda u: u["training"]["submissions"].update({"5": self.submission(5, "WRONG_ANSWER", 50, self.problems[2])}))
        secret = {"kind": "problem", "id": "1975E", "name": "Chain Queries", "rating": 2100, "tags": ["data structures"]}
        first, _ = coach.add_review(gitgud_core.coaching_file(), "tester", {
            "scope": "period", "summary": "Two weeks", "interpretations": [
                {"text": "Avoids 1975E-like problems", "tags": ["selection"], "supporting_refs": [{"kind": "mashup", "id": self.m_fin_id}, secret]}]},
            self.now - 60)
        coach.add_review(gitgud_core.coaching_file(), "tester", {
            "scope": "general", "summary": "Later", "interpretations": [
                {"text": "Opened Chain Queries at once", "hypothesis": first["id"] + "#1", "status": "refuted",
                 "contradicting_refs": [{"kind": "mashup", "id": self.m_fin_id[:8]}, secret], "inconclusive_refs": [secret]}]}, self.now)
        secrets = ("1975E", "Chain Queries", "2100", "data structures")
        for argv in (["coach"], ["coach", "patterns"], ["coach", "history"], ["coach", "show", first["id"] + "#1"], ["digest"],
                     ["digest", "--mashup", self.m_fin_id]):
            for fmt in ("json", "markdown", "terminal"):
                with self.subTest(argv, fmt=fmt):
                    text = self.text_cli(*argv, fmt=fmt)
                    self.assertEqual([s for s in secrets if s in text], [])
        for source in (self.json_cli("coach", "patterns")["patterns"], self.json_cli("digest")["coaching"]["recurring_patterns"]):
            [claim] = source[0]["hypotheses"]
            self.assertEqual((claim["status"], claim["text"]), ("refuted", "Avoids B (mashup 11111111)-like problems"))
            self.assertEqual(claim["contradicting"][0], {"kind": "mashup", "id": self.m_fin_id, "at": self.now - 2 * 86400 + 100},
                             "a short ID is completed and dated from the mashup's own record")
        self.assertEqual(len(self.json_cli("digest", "--mashup", self.m_fin_id)["coaching"]["related_reviews"]), 1)
        self.assertIn("1975E", self.text_cli("coach", "patterns", "--show-details", fmt="json"))

    # --- live rounds, apart from virtual contests ---

    def test_live_rounds_are_a_category_of_their_own(self):
        overview = self.json_cli("digest")
        self.assertEqual([c["score"] for c in overview["virtual_contests"]], [1500])
        self.assertEqual([(c["score"], c["rating_change"], c["unofficial"]) for c in overview["live_contests"]],
                         [(1000, {"old": 2200, "new": 2150}, False)])
        self.assertIsNone(overview["live_vs_virtual"]["difference"], "one of each is no comparison")
        live = self.json_cli("digest", "--live", "1975")
        self.assertEqual((live["scope"]["kind"], live["live_contest"]["official_rank"], live["live_vs_virtual"]["live_rated"]["contests"]), ("live", 77, 1))
        self.assertNotIn("virtual_contest", live)
        self.assertNotIn("rating", live["live_contest"]["problems"][0]["problem"], "unsolved: no spoilers")
        self.assertIn("2200 → 2150 (-50)", self.text_cli("digest", "--live", "1975"))
        self.assertIn("Recent live contests", self.text_cli("digest"))

    def test_a_review_of_the_live_round_is_not_evidence_from_the_virtual_one(self):
        for kind in ("live", "vc"):
            coach.add_review(gitgud_core.coaching_file(), "tester", {
                "scope": {"kind": kind, "contest_id": 1975}, "summary": f"about the {kind}", "facts": ["The user said they felt nervous."],
                "interpretations": [{"text": "x", "tags": ["pressure"], "supporting_refs": [{"kind": kind, "id": 1975}]}]}, self.now - 60)
        pattern = self.json_cli("coach", "patterns")["patterns"][0]
        self.assertEqual((pattern["theme"], pattern["events"]), ("pressure", 2))
        self.assertEqual([r["summary"] for r in self.json_cli("digest", "--live", "1975")["coaching"]["related_reviews"]], ["about the live"])

    # --- evidence without earlier coaching ---

    SCOPES = ([], ["--current"], ["--session", "sess_active_001"], ["--mashup", "latest-finished"],
              ["--mashup", "upsolving", "--problem", "B"], ["--problem", "1817C"], ["--vc", "1975"], ["--live", "1975"])

    def coached(self):
        """A review and an objective that every scope would show, and practice evidence that must stay."""
        for scope in ({"kind": "session", "session_id": self.active_sid}, {"kind": "problem", "problem": "1817C"},
                      {"kind": "mashup", "mashup_id": self.m_fin_id}, {"kind": "vc", "contest_id": 1975},
                      {"kind": "live", "contest_id": 1975}):
            coach.add_review(gitgud_core.coaching_file(), "tester", {
                "scope": scope, "summary": "DIAGNOSIS", "recommendations": ["DIAGNOSIS"],
                "interpretations": [{"text": "DIAGNOSIS", "tags": ["triage"]}]}, self.now - 60)
        coach.add_objective(gitgud_core.coaching_file(), "tester", {"title": "DIAGNOSIS", "intervention": "DIAGNOSIS", "status": "active",
                                                               "agreed_by_user": True}, self.now - 50)
        for argv in (["note", "MY NOTE", "70"], ["hint", "record", "--level", "1", "--text", "RECORDED HINT"],
                     ["mashup", "note", "B", "LETTER NOTE", "--id", self.m_fin_id]):
            code, _, err = self.run_cli([*argv, "--handle", "tester"])
            self.assertEqual(code, 0, err)

    def test_no_coaching_leaves_out_only_the_coaching_in_every_scope(self):
        self.coached()
        for scope in self.SCOPES:
            with self.subTest(scope):
                full, bare = self.json_cli("digest", *scope), self.json_cli("digest", *scope, "--no-coaching")
                self.assertIn("DIAGNOSIS", json.dumps(full["coaching"]))
                self.assertEqual(bare, {**full, "coaching": None}, "all the evidence stays, and nothing else changes")
                self.assertNotIn("DIAGNOSIS", json.dumps(bare))
                for fmt in ("markdown", "terminal"):
                    text = self.text_cli("digest", *scope, "--no-coaching", fmt=fmt)
                    self.assertNotIn("DIAGNOSIS", text)
                    self.assertIn("left out (--no-coaching)", text)
                    self.assertNotIn("left out (--no-coaching)", self.text_cli("digest", *scope, fmt=fmt))
        session = self.json_cli("digest", "--current", "--no-coaching")["session"]
        self.assertEqual((session["notes"][0]["text"], session["hints"][0]["text"]), ("MY NOTE", "RECORDED HINT"))
        self.assertIn("LETTER NOTE", self.text_cli("digest", "--mashup", self.m_fin_id, "--no-coaching"))

    def test_no_coaching_reveals_no_more_than_the_default(self):
        self.leak_review()
        for scope in self.SCOPES:
            for fmt in ("json", "markdown"):
                with self.subTest(scope, fmt=fmt):
                    text = self.text_cli("digest", *scope, "--no-coaching", fmt=fmt)
                    self.assertEqual([s for s in ("1975E", "Chain Queries", "data structures", "2400", "combinatorics") if s in text], [])
        self.assertIsNone(self.json_cli("digest", "--no-coaching")["smart_topics"])

    def test_no_coaching_does_not_even_read_the_coaching_file(self):
        gitgud_core.coaching_file().write_text("{damaged", encoding="utf-8")
        self.json_cli("digest", code=1)
        self.assertIsNone(self.json_cli("digest", "--no-coaching")["coaching"])
        self.assertEqual(gitgud_core.coaching_file().read_text(encoding="utf-8"), "{damaged")

    # --- hints, targets and code ---

    def test_a_hint_by_problem_code_belongs_to_the_session(self):
        hint = self.json_cli("hint", "record", "--problem", "1817C", "--level", "2", "--text", "try n=3")["hint"]
        self.assertEqual(hint["target"]["session_id"], self.active_sid)
        session = self.json_cli("digest", "--current")["session"]
        self.assertEqual((session["assistance"]["count"], session["hint_count"], len(session["hints"])), (1, 1, 1))
        self.assertEqual(self.json_cli("digest")["active_problem"]["hint_count"], 1)
        self.assertEqual(len(self.json_cli("hint", "list", "--session", self.active_sid)["hints"]), 1)
        self.edit_user(lambda u: u["training"]["submissions"].update({"9": self.submission(9, "OK", 0)}))  # not before the hint
        self.assertIn("already recorded", self.json_cli("hint", "confirm-independent", code=2))

    def test_a_hint_after_the_ac_is_not_help_with_the_solve(self):
        self.json_cli("hint", "track")
        early = self.json_cli("hint", "record", "--level", "1", "--text", "recorded before gitgud knew of the AC")["hint"]
        self.assertEqual(early["phase"], "solving")
        self.edit_user(lambda u: u["training"]["submissions"].update({"9": self.submission(9, "OK", 60)}))
        self.assertEqual(self.json_cli("hint", "record", "--level", "3", "--text", "a cleaner proof")["hint"]["phase"], "post_solve")
        assistance = self.json_cli("digest", "--current")["session"]["assistance"]
        self.assertEqual((assistance["count"], assistance["post_solve_count"]), (0, 2))

    def test_only_a_solve_can_be_confirmed_independent(self):
        self.json_cli("hint", "confirm-independent", code=3)  # nothing solved yet
        for target in (["--session", self.active_sid], ["--problem", "1817C"], ["--problem", "1975E"],
                       ["--mashup", self.m_fin_id, "--problem", "B"]):
            with self.subTest(target):
                self.assertIn("no Accepted", self.json_cli("hint", "confirm-independent", *target, code=2))
        self.json_cli("hint", "confirm-independent", "--mashup", self.m_fin_id, "--problem", "A")
        self.edit_user(lambda u: u["training"]["submissions"].update({"9": self.submission(9, "OK", 60)}))
        confirmed = self.json_cli("hint", "confirm-independent")["confirmation"]
        self.assertEqual(confirmed["target"]["session_id"], self.active_sid)

    def test_code_linked_while_practicing_is_found_by_problem_code(self):
        self.json_cli("code", "link", self.source("x.cpp", "int by_session;\n"))
        self.assertIn("by_session", self.json_cli("digest", "--problem", "1817C", "--include-code")["code"]["current"]["text"])
        self.assertIn("by_session", self.json_cli("code", "show", "--problem", "1817C")["current"]["text"])
        self.assertEqual(len(self.json_cli("code", "list", "--problem", "1817C")["links"]), 1)

    def test_closing_a_session_does_not_save_a_later_file_as_its_solution(self):
        for edited_ago, kept in ((10, 0), (700, 1)):
            with self.subTest(edited_ago):
                code = self.source("sol.cpp", f"// edited {edited_ago}s ago\n", edited_ago)
                self.edit_user(lambda u: (u.update(active={**self.problems[0], "picked_at": self.now - 1800, "session_id": self.active_sid}),
                                          u["training"]["sessions"][0].update(status="active"),
                                          u["training"]["sessions"][0].pop("ended_at", None)))
                with patch.object(gitgud_core, "get_json", return_value=[self.submission(9, "OK", 600)]):
                    self.run_cli(["done", "--code-file", code, "--handle", "tester", "--no-progress"])
                self.assertEqual(self.user()["training"]["sessions"][0]["status"], "solved")
                self.assertEqual(len(self.json_cli("code", "list")["snapshots"]), kept)

    # --- text output ---

    def test_text_digests_include_the_code_and_statement_asked_for(self):
        self.json_cli("code", "link", self.source("x.cpp", "int main() {\n\tint marker;\n}\n"))
        self.json_cli("code", "link", self.source("b.cpp", "int letter_b;\n"), "--mashup", self.m_fin_id, "--problem", "B")
        for key, body in (("cf_1817_C", "BODY"), (f"mashup_{self.m_fin_id}_B", "LETTERBODY")):
            artifacts.save_statement(gitgud_core.cache_dir(), key, artifacts.parse_capture({
                "v": 1, "kind": "gitgud-statement", "statement_markdown": body, "input_spec": "INPUTSPEC",
                "samples": [{"input": "SAMPLE", "output": "o"}]}), "file", self.now)
        include = ("--include-code", "--include-statement")
        for argv in (["digest", "--current", *include], ["digest", "--session", self.active_sid, *include],
                     ["digest", "--problem", "1817C", *include]):
            for fmt in ("markdown", "terminal"):
                with self.subTest(argv, fmt=fmt):
                    text = self.text_cli(*argv, fmt=fmt)
                    for part in ("int main() {\n\tint marker;\n}", "BODY", "INPUTSPEC", "SAMPLE", "snap_"):
                        self.assertIn(part, text)
        letter = self.text_cli("digest", "--mashup", self.m_fin_id, "--problem", "B", *include)
        self.assertIn("int letter_b;", letter)
        self.assertIn("LETTERBODY", letter)
        with patch.dict(os.environ, COLUMNS="60"):
            self.assertIn("int main() {\n\tint marker;\n}", self.text_cli("code", "show", fmt="terminal"))

    def test_a_performance_always_comes_with_its_prior_exposure(self):
        self.assertIn("Prior exposure: none", self.text_cli("digest", "--vc", "1975"))
        self.edit_user(lambda u: u["training"]["virtual_reports"]["1975:1"].update(
            prior_exposure=["D"], notes=["Prior submissions exist for D"]))
        text = self.text_cli("digest", "--vc", "1975")
        self.assertIn("Prior exposure: D attempted before", text)
        self.assertIn("Prior submissions exist for D", text)
        self.assertIn("D attempted before", self.text_cli("digest"))

    def test_notes_show_an_attempt_that_only_has_hints(self):
        self.json_cli("hint", "record", "--level", "2", "--text", "try n=3")
        # A target given as JSON can come without the problem: it is added while the session is known.
        by_id = self.source("hint.json", json.dumps({"level": 1, "text": "by ID", "target": {"kind": "session", "session_id": self.active_sid}}))
        self.assertEqual(self.json_cli("hint", "record", "--json-file", by_id)["hint"]["target"]["problem"]["index"], "C")
        hints.record_hint(gitgud_core.hints_file(), "tester", {
            "level": 1, "text": "no problem named", "target": {"kind": "session", "session_id": "gone"}}, self.now)
        for cleared in (False, True):  # the hints outlive the practice cache
            with self.subTest(cleared=cleared):
                if cleared:
                    self.cache_path.unlink()
                text = self.text_cli("notes")
                self.assertIn("try n=3", text)
                self.assertIn("1817C", text)
                self.assertNotIn("no problem named", text)


if __name__ == "__main__":
    unittest.main()
