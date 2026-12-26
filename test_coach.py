import concurrent.futures
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import gitgud
import gitgud_coach as coach
from gitgud_training import GitgudError, NotFoundError, ValidationError


class CoachTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.coach_path = root / "data" / "coaching.json"
        for name, value in (
            ("USER_CACHE", str(root / "cache" / "solved_cache.json")),
            ("CATALOG_CACHE", str(root / "cache" / "catalog_cache.json")),
            ("CONFIG_FILE", str(root / "config" / "config")),
            ("NOTES_FILE", str(root / "data" / "notes.json")),
        ):
            p = patch.object(gitgud, name, value)
            p.start()
            self.addCleanup(p.stop)

    def run_cli(self, argv, stdin_text=None):
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with redirect_stdout(out), redirect_stderr(err):
            if stdin_text is not None:
                with patch("sys.stdin", io.StringIO(stdin_text)):
                    try:
                        gitgud.main(argv)
                    except SystemExit as exc:
                        code = exc.code if isinstance(exc.code, int) else 1
            else:
                try:
                    gitgud.main(argv)
                except SystemExit as exc:
                    code = exc.code if isinstance(exc.code, int) else 1
        return code, out.getvalue(), err.getvalue()

    def test_review_facts_vs_interpretations_and_idempotency(self):
        now = 1766700000
        payload = {
            "scope": {"kind": "mashup", "mashup_id": "abcd1234abcd1234", "label": "trio #1"},
            "summary": "Two greedy WAs on B before testing small n.",
            "refs": [{"kind": "mashup", "id": "abcd1234abcd1234", "label": "2/3 solved"}],
            "facts": [{"text": "B took 23m from first WA to AC", "evidence": "timeline"}],
            "interpretations": [{"text": "Skipped brute force on greedy", "kind": "pattern",
                                 "confidence": "medium", "tags": ["greedy-check"]}],
            "recommendations": ["Test n<=5 before submitting greedy"],
            "source": {"agent": "claude", "model": "opus"},
            "idempotency_key": "rev-key-1",
        }
        rev, dup = coach.add_review(self.coach_path, "Tester", payload, now)
        self.assertFalse(dup)
        self.assertTrue(rev["id"].startswith("rev_"))
        self.assertEqual(rev["facts"][0]["text"], "B took 23m from first WA to AC")
        self.assertEqual(rev["interpretations"][0]["confidence"], "medium")
        # Retrying with same idempotency_key is a safe no-op
        rev2, dup2 = coach.add_review(self.coach_path, "tester", payload, now + 1000)
        self.assertTrue(dup2)
        self.assertEqual(rev2["id"], rev["id"])
        store = coach.load_store(self.coach_path)
        self.assertEqual(len(coach.mine(store, "tester")["reviews"]), 1)

    def test_objective_requires_explicit_user_agreement_to_activate(self):
        now = 1766700000
        # Trying to create directly as active without agreed_by_user fails
        with self.assertRaises(ValidationError):
            coach.add_objective(self.coach_path, "tester", {
                "title": "Check small cases", "intervention": "Test n<=5", "status": "active"
            }, now)
        # Default creates as proposed
        obj, dup = coach.add_objective(self.coach_path, "tester", {
            "title": "Check small cases", "intervention": "Test n<=5",
            "horizon": {"kind": "mashups", "target_count": 3},
        }, now)
        self.assertFalse(dup)
        self.assertEqual(obj["status"], "proposed")
        self.assertFalse(obj["agreed_by_user"])
        # Can't evaluate a proposed objective
        with self.assertRaises(ValidationError):
            coach.evaluate_objective(self.coach_path, "tester", obj["id"], {
                "verdict": "improving", "summary": "premature"
            }, now + 10)
        # Can't activate without agreed_by_user=True
        with self.assertRaises(ValidationError):
            coach.update_objective(self.coach_path, "tester", obj["id"], {"status": "active"}, now + 20)
        # Activating with explicit user agreement succeeds and appends history
        active = coach.update_objective(self.coach_path, "tester", obj["id"],
                                        {"status": "active", "agreed_by_user": True, "reason": "agreed"}, now + 30)
        self.assertEqual(active["status"], "active")
        self.assertTrue(active["agreed_by_user"])
        self.assertEqual(active["activated_at"], now + 30)
        self.assertEqual(len(active["status_history"]), 2)

    def test_horizon_due_logic_mashups_sessions_and_days(self):
        now = 1766700000
        obj, _ = coach.add_objective(self.coach_path, "tester", {
            "title": "Small n check", "intervention": "Test n<=5",
            "horizon": {"kind": "mashups", "target_count": 2},
            "status": "active", "agreed_by_user": True,
        }, now)
        mashups = [
            {"id": "m0", "at": now - 100, "status": "finished"},
            {"id": "m1", "at": now + 100, "status": "finished"},
        ]
        prog1 = coach.objective_progress(obj, [], mashups, now + 200)
        self.assertFalse(prog1["is_due"])
        self.assertEqual(prog1["target"], {"count": 1, "of": 2})

        mashups.append({"id": "m2", "at": now + 500, "status": "finished"})
        prog2 = coach.objective_progress(obj, [], mashups, now + 600)
        self.assertTrue(prog2["is_due"])
        self.assertEqual([m["id"] for m in prog2["since_anchor_mashups"]], ["m1", "m2"])

        # After evaluating at now+700, no longer due
        coach.evaluate_objective(self.coach_path, "tester", obj["id"], {
            "verdict": "improving", "summary": "Good progress", "mashup_refs": ["m1", "m2"]
        }, now + 700)
        store = coach.load_store(self.coach_path)
        updated = coach.find_objective(coach.mine(store, "tester"), obj["id"])
        prog3 = coach.objective_progress(updated, [], mashups, now + 800)
        self.assertFalse(prog3["is_due"])

    def test_corrupted_file_raises_never_overwritten(self):
        self.coach_path.parent.mkdir(parents=True, exist_ok=True)
        self.coach_path.write_text("{corrupt json", encoding="utf-8")
        with self.assertRaises(GitgudError):
            coach.load_store(self.coach_path)
        with self.assertRaises(GitgudError):
            coach.add_review(self.coach_path, "tester", {"scope": "general", "summary": "x"}, 100)
        self.assertEqual(self.coach_path.read_text(encoding="utf-8"), "{corrupt json")

    def test_concurrent_writes_preserve_all_records(self):
        def writer(i):
            coach.add_review(self.coach_path, "tester", {
                "scope": "general", "summary": f"Review {i}", "idempotency_key": f"k-{i}"
            }, 1700000000 + i)

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(writer, range(20)))
        store = coach.load_store(self.coach_path)
        self.assertEqual(len(coach.mine(store, "tester")["reviews"]), 20)

    def test_cli_json_stdin_and_exit_codes(self):
        code, out, err = self.run_cli(["coach", "review", "add", "--handle", "tester", "--json-stdin", "--format", "json"],
                                      stdin_text=json.dumps({
                                          "scope": {"kind": "problem", "problem": "1817C"},
                                          "summary": "Missed invariant",
                                          "facts": ["Gave up after 60m"],
                                          "interpretations": [{"text": "Overcomplicated DP", "tags": ["overengineering"]}],
                                      }))
        self.assertEqual(code, 0, err)
        rev_id = json.loads(out)["review"]["id"]

        # Show unknown ID returns exit code 3 (NotFoundError)
        code, out, err = self.run_cli(["coach", "show", "rev_doesnotexist", "--handle", "tester", "--format", "json"])
        self.assertEqual(code, 3)

        # Activating objective without --agree returns exit code 2 (ValidationError)
        code, out, err = self.run_cli(["coach", "objective", "add", "--handle", "tester",
                                       "--title", "Simpler models", "--intervention", "Try naive first",
                                       "--status", "active", "--format", "json"])
        self.assertEqual(code, 2)

        # Surviving cache deletion: coach show rev_id still works with zero caches
        code, out, err = self.run_cli(["coach", "show", rev_id, "--handle", "tester", "--format", "json"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["review"]["summary"], "Missed invariant")

        # Recurring patterns query
        code, out, err = self.run_cli(["coach", "patterns", "--handle", "tester", "--format", "json"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["patterns"][0]["theme"], "overengineering")

    def objective(self, now, **payload):
        return coach.add_objective(self.coach_path, "tester", {"title": "x", "intervention": "y", **payload}, now)[0]

    def test_a_corrected_review_is_not_a_retry(self):
        base = {"summary": "s", "scope": "general", "facts": ["f"]}
        first, _ = coach.add_review(self.coach_path, "tester", {**base, "interpretations": ["wrong"], "idempotency_key": "k1"}, 1000)
        fixed, dup = coach.add_review(self.coach_path, "tester", {**base, "interpretations": ["corrected"],
                                                                  "revises": first["id"], "idempotency_key": "k2"}, 1100)
        self.assertFalse(dup)
        self.assertEqual(fixed["interpretations"][0]["text"], "corrected")
        # Without keys only the very same content is a retry; any other field makes it a new review.
        plain, _ = coach.add_review(self.coach_path, "tester", {**base, "recommendations": ["r"]}, 1200)
        self.assertEqual(coach.add_review(self.coach_path, "tester", {**base, "recommendations": ["r"]}, 1210), (plain, True))
        self.assertFalse(coach.add_review(self.coach_path, "tester", {**base, "recommendations": ["other"]}, 1220)[1])

    def test_reopening_a_closed_objective_needs_a_new_agreement_and_starts_over(self):
        obj = self.objective(1000, status="active", agreed_by_user=True, horizon={"kind": "sessions", "target_count": 1})
        coach.update_objective(self.coach_path, "tester", obj["id"], {"status": "abandoned"}, 2000)
        for change in (lambda: coach.update_objective(self.coach_path, "tester", obj["id"], {"status": "active"}, 9000),
                       lambda: coach.evaluate_objective(self.coach_path, "tester", obj["id"], {
                           "verdict": "mixed", "summary": "s", "new_status": "active"}, 9000)):
            with self.assertRaises(ValidationError):
                change()
        again = coach.update_objective(self.coach_path, "tester", obj["id"], {"status": "active", "agreed_by_user": True}, 9000)
        self.assertEqual((again["status"], again["activated_at"]), ("active", 9000))
        self.assertNotIn("closed_at", again)
        progress = coach.objective_progress(again, [{"id": "s", "at": 1500, "status": "solved", "problem": "1A"}], [], 9001)
        self.assertEqual((progress["is_due"], progress["since_anchor_sessions"]), (False, []))

    def test_practice_before_the_agreement_never_counts_toward_the_horizon(self):
        obj = self.objective(1000, horizon={"kind": "sessions", "target_count": 3})
        coach.update_objective(self.coach_path, "tester", obj["id"], {"horizon": {"kind": "sessions", "target_count": 1}}, 1100)
        active = coach.update_objective(self.coach_path, "tester", obj["id"], {"status": "active", "agreed_by_user": True}, 5000)
        session = {"id": "s", "at": 2000, "status": "solved", "problem": "1A"}
        self.assertFalse(coach.objective_progress(active, [session], [], 5001)["is_due"])
        # A file written before this was fixed has an anchor older than the agreement.
        self.assertEqual(coach.objective_progress({**active, "horizon_anchor_at": 1100}, [session], [], 5001)["anchor_at"], 5000)
        # While it is active, a new horizon does restart the count.
        later = coach.update_objective(self.coach_path, "tester", obj["id"], {"horizon": {"kind": "sessions", "target_count": 1}}, 7000)
        self.assertEqual(coach.objective_progress(later, [{**session, "at": 6000}], [], 7001)["since_anchor_sessions"], [])

    def test_missing_practice_history_makes_a_due_date_unknown_not_false(self):
        obj = self.objective(1000, status="active", agreed_by_user=True, horizon={"kind": "sessions", "target_count": 2})
        session = {"id": "s", "at": 6000, "status": "solved", "problem": "1A"}
        progress = coach.objective_progress(obj, [session], [], 9000, log_since=5000)
        self.assertIsNone(progress["is_due"])
        self.assertTrue(progress["evidence_incomplete"])
        self.assertIn("unknown", progress["due_reason"])
        reached = coach.objective_progress(obj, [session, {**session, "id": "t", "at": 7000}], [], 9000, log_since=5000)
        self.assertTrue(reached["is_due"], "what is left can still prove that it is due")
        self.assertFalse(coach.objective_progress(obj, [session], [], 9000, log_since=900)["is_due"])
        mashups = self.objective(1000, title="m", status="active", agreed_by_user=True, horizon={"kind": "mashups", "target_count": 1})
        self.assertFalse(coach.objective_progress(mashups, [], [], 9000, log_since=5000)["is_due"], "mashups are durable")
        store = coach.load_store(self.coach_path)
        due = coach.list_objectives(store, "tester", [session], [], 9000, due_only=True, log_since=5000)
        self.assertEqual([o["id"] for o in due], [obj["id"]])
        self.assertEqual(coach.coaching_summary(store, "tester", [session], [], 9000, 5000)["due_unknown_objective_ids"], [obj["id"]])

    def test_clearing_the_practice_cache_is_reported_by_the_cli(self):
        self.objective(1000, status="active", agreed_by_user=True, horizon={"kind": "sessions", "target_count": 1})
        code, out, err = self.run_cli(["coach", "objectives", "--due", "--handle", "tester", "--format", "json"])
        self.assertEqual(code, 0, err)
        self.assertIsNone(json.loads(out)["objectives"][0]["progress"]["is_due"])
        _, text, _ = self.run_cli(["coach", "objectives", "--due", "--handle", "tester", "--format", "markdown"])
        self.assertIn("can't be counted", text)


if __name__ == "__main__":
    unittest.main()
