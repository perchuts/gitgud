import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import gitgud_core
import gitgud_hints as hints
import gitgud_mashup_report as mreport
import gitgud_notes as notes
import gitgud_render as render
import gitgud_training as training
from gitgud_training import ValidationError


class HintTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.hints_path = root / "data" / "hints.json"
        for name, value in (
            ("USER_CACHE", str(root / "cache" / "solved_cache.json")),
            ("CATALOG_CACHE", str(root / "cache" / "catalog_cache.json")),
            ("CONFIG_FILE", str(root / "config" / "config")),
            ("NOTES_FILE", str(root / "data" / "notes.json")),
        ):
            p = patch.object(gitgud_core, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_four_state_assistance_model(self):
        t0 = 1766000000
        # Session 1 predates tracking -> unknown
        s1 = {"id": "s1", "problem": {"contestId": 1900, "index": "A"}, "started_at": t0 - 5000, "ended_at": t0 - 3000, "status": "solved"}
        # Start tracking at t0
        hints.start_tracking(self.hints_path, "tester", t0)
        # Session 2 after tracking, no hints, NOT confirmed -> no_recorded_assistance
        s2 = {"id": "s2", "problem": {"contestId": 1900, "index": "B"}, "started_at": t0 + 100, "ended_at": t0 + 1000, "status": "solved"}
        # Session 3 after tracking, explicitly confirmed independent -> independent
        s3 = {"id": "s3", "problem": {"contestId": 1900, "index": "C"}, "started_at": t0 + 2000, "ended_at": t0 + 3000, "status": "solved"}
        hints.confirm_independent(self.hints_path, "tester", {"kind": "session", "session_id": "s3"}, t0 + 3010)
        # Session 4 has a solving hint -> assisted
        s4 = {"id": "s4", "problem": {"contestId": 1900, "index": "D"}, "started_at": t0 + 4000, "ended_at": t0 + 6000, "status": "solved"}
        hints.record_hint(self.hints_path, "tester", {
            "level": 2, "category": "counterexample", "phase": "solving",
            "text": "Check n=3, a=[1,1,2]", "target": {"kind": "session", "session_id": "s4"},
        }, t0 + 5000)
        # Session 5 has ONLY a post_solve discussion -> NOT assisted (stays no_recorded_assistance)
        s5 = {"id": "s5", "problem": {"contestId": 1900, "index": "E"}, "started_at": t0 + 7000, "ended_at": t0 + 8000, "status": "solved"}
        hints.record_hint(self.hints_path, "tester", {
            "level": 4, "category": "proof", "phase": "post_solve",
            "text": "Alternative cleaner proof via duality", "target": {"kind": "session", "session_id": "s5"},
        }, t0 + 8500)

        store = hints.load_store(self.hints_path)
        stats = hints.assistance_stats([s1, s2, s3, s4, s5], store, "tester")
        self.assertEqual(stats["total_solved"], 5)
        self.assertEqual(stats["unknown"], 1)
        self.assertEqual(stats["no_recorded_assistance"], 2)  # s2 and s5
        self.assertEqual(stats["independent"], 1)  # s3 only!
        self.assertEqual(stats["assisted"], 1)  # s4 only!
        self.assertEqual(stats["by_max_level"], {"2": 1})
        self.assertEqual(stats["by_category"], {"counterexample": 1})
        self.assertEqual(stats["median_seconds_from_first_hint_to_solve"], 1000)

        # Cannot confirm independent on s4 (already has solving hint)
        with self.assertRaises(ValidationError):
            hints.confirm_independent(self.hints_path, "tester", {"kind": "session", "session_id": "s4"}, t0 + 6100)

        # Recording a solving hint on s3 supersedes its independent confirmation
        hints.record_hint(self.hints_path, "tester", {
            "level": 1, "category": "conceptual", "phase": "solving",
            "text": "Actually got a nudge", "target": {"kind": "session", "session_id": "s3"},
        }, t0 + 2500)
        store2 = hints.load_store(self.hints_path)
        stats2 = hints.assistance_stats([s3], store2, "tester")
        self.assertEqual(stats2["assisted"], 1)
        self.assertEqual(stats2["independent"], 0)

    def test_idempotency_and_blind_mashup_sanitization(self):
        now = 1766700000
        h1, dup1 = hints.record_hint(self.hints_path, "tester", {
            "level": 1, "category": "conceptual", "phase": "solving",
            "text": "Fix the max element", "target": {"kind": "mashup", "mashup_id": "abcd1234abcd1234", "letter": "C"},
            "idempotency_key": "retry-1",
        }, now)
        self.assertFalse(dup1)
        h2, dup2 = hints.record_hint(self.hints_path, "tester", {
            "level": 1, "category": "conceptual", "phase": "solving",
            "text": "Fix the max element", "target": {"kind": "mashup", "mashup_id": "abcd1234abcd1234", "letter": "C"},
            "idempotency_key": "retry-1",
        }, now + 50)
        self.assertTrue(dup2)
        self.assertEqual(h1["id"], h2["id"])
        # Blind mashup hint never stores or leaks original problem identity
        pub = hints.public_hint(h1, show_details=False, blind=True)
        self.assertNotIn("problem", pub["target"])
        self.assertEqual(pub["target"]["letter"], "C")

    def test_notes_timeline_and_calibration_isolation_and_smart_unchanged(self):
        t0 = 1766700000
        prob = {"contestId": 1950, "index": "D", "name": "Test Prob", "rating": 2200, "tags": ["dp", "greedy"]}
        session = {"id": "sess1", "problem": prob, "started_at": t0, "ended_at": t0 + 3600,
                   "status": "solved", "attempts": 1, "failed_attempts": 0,
                   "first_submission_at": t0 + 3600, "solved_at": t0 + 3600, "elapsed_seconds": 3600, "spent_seconds": 3500}
        entry = {"problem": prob, "started_at": t0,
                 "notes": [{"text": "try greedy", "confidence": 80, "at": t0 + 600, "elapsed_seconds": 600, "correct": False}]}
        h, _ = hints.record_hint(self.hints_path, "tester", {
            "level": 2, "category": "conceptual", "phase": "solving",
            "text": "Think about prefix DP", "target": {"kind": "session", "session_id": "sess1"},
        }, t0 + 1800)
        desc = notes.describe("sess1", entry, session, [{"creationTimeSeconds": t0 + 3600, "verdict": "OK"}], t0 + 4000, [h])
        types = [row["type"] for row in desc["timeline"]]
        self.assertEqual(types, ["note", "hint", "submission"])
        # Confidence calibration must ONLY count user's notes, never hints
        cal = notes.calibration([desc])
        total_graded = sum(row[1] for row in cal)
        self.assertEqual(total_graded, 1)

        # --smart topic_profile stays untouched by hints
        data = {"submissions": {}, "sessions": [session], "virtual_reports": {}}
        tracker = training.Tracker(data, [prob], {}, lambda p: ("key", training.key(p)), t0 + 5000)
        profile = tracker.topic_profile(2000, 2500, 180)
        self.assertAlmostEqual(profile["dp"]["priority"], training.NEUTRAL_PRIORITY)

    def test_mashup_report_interleaves_contest_and_upsolve_hints(self):
        start = 1766700000
        record = {
            "manifest": {"v": 1, "id": "a1b2c3d4e5f60708", "name": "gitgud a1b2c3d4e5f60708", "durationMinutes": 60,
                         "problems": [{"letter": "A", "contestId": 1900, "index": "A"}]},
            "contest_id": 555001, "handles": ["tester"], "originals": {}, "reports": {},
        }
        report = {
            "started_at": start, "duration_seconds": 3600, "finished": True, "synced_at": start + 4000,
            "mode": "VIRTUAL", "handle": "tester", "score": 0, "penalty": 0, "pending": False,
            "problems": {"A": {"attempts": 1, "failed_attempts": 1, "first_submission_at": start + 1200,
                               "solved_at": None, "pending": False, "solved": False, "incomplete": False, "rejected": 1}},
            "submissions": [{"at": start + 1200, "letter": "A", "id": 1, "verdict": "WRONG_ANSWER"}],
            "participants": [{"handle": "tester", "mode": "VIRTUAL", "score": 0, "rank": 1, "penalty": 0}],
            "later_submissions": [],
        }
        h_contest = {"id": "h_1", "created_at": start + 1800, "level": 1, "category": "conceptual",
                     "phase": "solving", "text": "Contest nudge", "target": {"kind": "mashup", "mashup_id": "a1b2c3d4e5f60708", "letter": "A"}}
        h_upsolve = {"id": "h_2", "created_at": start + 4200, "level": 3, "category": "proof",
                     "phase": "upsolve", "text": "Upsolve lemma", "target": {"kind": "mashup", "mashup_id": "a1b2c3d4e5f60708", "letter": "A"}}
        doc = mreport.document(record, report, [], {"letters": {}, "events": []}, hints=[h_contest, h_upsolve])
        md = render.markdown(doc)
        self.assertIn("Contest nudge", md)
        self.assertIn("Upsolve lemma", md)
        self.assertIn("After the contest", md)

    def test_optional_postmortem_independent_confirmation(self):
        session = {"id": "s1", "problem": {"contestId": 1900, "index": "A", "name": "Foo"}, "status": "solved"}
        # Default confirm_independent=False asks NO extra question (preserves old flow)
        with redirect_stdout(io.StringIO()), patch("builtins.input", side_effect=[""]):
            ans = notes.ask_postmortem(session, None, hints=(), confirm_independent=False)
        self.assertNotIn("confirm_independent", ans)
        # When confirm_independent=True, user can answer y to confirm or Enter to skip
        with redirect_stdout(io.StringIO()), patch("builtins.input", side_effect=["", "y"]):
            ans2 = notes.ask_postmortem(session, None, hints=(), confirm_independent=True)
        self.assertTrue(ans2.get("confirm_independent"))
        with redirect_stdout(io.StringIO()), patch("builtins.input", side_effect=["", ""]):
            ans3 = notes.ask_postmortem(session, None, hints=(), confirm_independent=True)
        self.assertNotIn("confirm_independent", ans3)

    def test_every_view_of_a_session_sees_the_same_hints(self):
        session = {"id": "s1", "problem": {"contestId": 1900, "index": "A"}, "started_at": 1000, "ended_at": 3000,
                   "status": "solved", "solved_at": 3000}
        identify = training.key
        for at, target in ((1500, {"kind": "problem", "problem": session["problem"]}),
                           (3500, {"kind": "problem", "problem": session["problem"]}),
                           (2000, {"kind": "problem", "problem": {"contestId": 1900, "index": "B"}})):
            hints.record_hint(self.hints_path, "tester", {"level": 2, "text": f"at {at}", "target": target}, at)
        saved = hints.mine(hints.load_store(self.hints_path), "tester")["hints"]
        given = hints.of_session(saved, session, identify)
        self.assertEqual([h["text"] for h in given], ["at 1500"])
        self.assertEqual(hints.session_assistance(session, saved, 0, {}, identify)["count"], len(given))
        with self.assertRaises(ValidationError):
            hints.confirm_independent(self.hints_path, "tester", {"kind": "session", "session_id": "s1"}, 4000, session, identify)

    def test_only_an_inferred_phase_is_corrected_by_a_later_known_ac(self):
        session = {"id": "s1", "problem": {"contestId": 1900, "index": "A"}, "started_at": 1000, "ended_at": 2000,
                   "status": "solved", "solved_at": 2000}
        target = {"kind": "session", "session_id": "s1"}
        inferred, _ = hints.record_hint(self.hints_path, "tester", {
            "level": 3, "text": "a cleaner proof", "phase": "solving", "phase_inferred": True, "target": target}, 2100)
        self.assertEqual(hints.session_assistance(session, [inferred], 0)["count"], 0)
        stated, _ = hints.record_hint(self.hints_path, "tester", {
            "level": 3, "text": "I had been told this before", "phase": "solving", "target": target}, 2200)
        self.assertEqual(hints.session_assistance(session, [inferred, stated], 0)["count"], 1)
        self.assertNotIn("phase_inferred", hints.public_hint(inferred))


if __name__ == "__main__":
    unittest.main()
