import concurrent.futures
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import gitgud
import gitgud_core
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
            p = patch.object(gitgud_core, name, value)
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

    # --- themes, hypotheses and their evidence ---

    M1, M2, M3 = "aaaa1111aaaa1111", "bbbb2222bbbb2222", "cccc3333cccc3333"

    def review(self, now, *interpretations, mashup=None, **payload):
        scope = {"kind": "mashup", "mashup_id": mashup} if mashup else {"kind": "general"}
        return coach.add_review(self.coach_path, "tester", {"scope": scope, "summary": f"at {now}",
                                                            "interpretations": list(interpretations), **payload}, now)[0]["id"]

    def patterns(self, events=None, limit=0):
        return {p["theme"]: p for p in coach.recurring_patterns(coach.load_store(self.coach_path), "tester", limit, events)}

    @staticmethod
    def ids(found):
        return [e["id"] for e in found]

    @staticmethod
    def on(mashup):
        return [{"kind": "mashup", "id": mashup}]

    def test_reviews_of_the_same_training_event_are_one_event(self):
        triage = {"text": "Poor triage", "tags": ["triage"]}
        for n in range(3):
            self.review(1000 + n, triage, mashup=self.M1)
        theme = self.patterns()["triage"]
        self.assertEqual((theme["reviews"], theme["events"]), (3, 1))
        # A letter, a submission of it or a shortened ID are still that contest.
        mashups = coach.Events(mashups=[{"id": self.M1, "at": 500}])
        self.review(1010, {**triage, "supporting_refs": [{"kind": "problem", "id": "B"}, {"kind": "submission", "id": 77},
                                                         {"kind": "mashup", "id": self.M1, "letter": "C"}]}, mashup=self.M1[:8])
        theme = self.patterns(mashups)["triage"]
        self.assertEqual((theme["reviews"], theme["events"], theme["last_event_at"]), (4, 1, 500))
        # A problem and the practice session on it, too; another contest isn't.
        sessions = coach.Events(sessions=[{"id": "sess01", "at": 700, "status": "solved", "problem": "1817C"}])
        self.review(1020, {"text": "Slow proof", "tags": ["proofs"]}, scope={"kind": "problem", "problem": "1817C"})
        self.review(1021, {"text": "Slow proof", "tags": ["proofs"]}, scope={"kind": "session", "session_id": "sess01"})
        self.assertEqual(self.patterns(sessions)["proofs"]["events"], 1)
        self.review(1022, {"text": "Slow proof", "tags": ["proofs"]}, mashup=self.M2)
        self.assertEqual(self.patterns(sessions)["proofs"]["events"], 2)

    def test_a_revised_diagnosis_stops_counting_but_stays_on_record(self):
        first = self.review(1000, {"text": "Poor triage", "kind": "weakness", "tags": ["triage"]}, mashup=self.M1)
        before = coach.load_store(self.coach_path)["handles"]["tester"]["reviews"][0]
        second = self.review(1000, {"text": "Triage was fine", "kind": "strength", "tags": ["triage"]},  # in the same second
                             mashup=self.M1, revises=first)
        theme = self.patterns()["triage"]
        self.assertEqual((theme["reviews"], theme["events"], theme["revised_review_ids"]), (2, 1, [first]))
        self.assertEqual(theme["latest_text"], "Triage was fine")
        self.assertEqual([(h["text"], h["status"]) for h in theme["hypotheses"]], [("Triage was fine", "open"), ("Poor triage", "revised")])
        store = coach.load_store(self.coach_path)
        self.assertEqual(store["handles"]["tester"]["reviews"][0], before, "the older record isn't touched")
        self.assertEqual([(r["id"], r["revised_by"]) for r in coach.list_reviews(store, "tester")], [(second, []), (first, [second])])
        self.assertEqual(coach.coaching_summary(store, "tester", [], [], 2000)["recent_reviews"][1]["revised_by"], [second])
        self.assertEqual(coach.find_item(store, "tester", first + "#1"), ("review", {**before, "revised_by": [second]}))
        for argv in (["coach"], ["coach", "history"], ["coach", "show", first]):
            _, text, _ = self.run_cli([*argv, "--handle", "tester", "--format", "markdown"])
            self.assertRegex(text, rf"(?i)revised by:? {second}")
        # What only a revised review rested on counts no more, and a theme left without any other has no event.
        wide = self.review(3000, {"text": "Slow starts", "tags": ["pace"], "supporting_refs": self.on(self.M1) + self.on(self.M2)})
        self.assertEqual(self.patterns()["pace"]["events"], 2)
        self.review(3001, mashup=self.M1, revises=wide)
        pace = self.patterns()["pace"]
        self.assertEqual((pace["reviews"], pace["events"], pace["hypotheses"][0]["status"]), (1, 0, "revised"))
        self.assertEqual(self.ids(pace["hypotheses"][0]["supporting"]), [self.M1, self.M2], "what it claimed can still be read")

    def test_contradicting_evidence_from_other_sessions_stays_apart_from_support(self):
        claim = self.review(5000, {"text": "Stays too long on stuck problems", "kind": "weakness", "confidence": "medium",
                                   "tags": ["triage"], "supporting_refs": self.on(self.M1)}, mashup=self.M1) + "#1"
        self.review(6000, {"text": "Never stuck here", "hypothesis": claim, "inconclusive_refs": self.on(self.M2)}, mashup=self.M2)
        events = coach.Events(mashups=[{"id": self.M1, "at": 100}, {"id": self.M2, "at": 200}, {"id": self.M3, "at": 300}])
        theme = self.patterns(events)["triage"]
        self.assertEqual((theme["events"], theme["hypothesis_count"]), (2, 1), "a follow-up needs no tag to be found")
        self.assertEqual(theme["hypotheses"][0]["status"], "open")
        last = self.review(7000, {"text": "Left B after 15m, twice", "hypothesis": claim, "status": "outdated", "confidence": "low",
                                  "contradicting_refs": self.on(self.M3)}, mashup=self.M3)
        [found] = self.patterns(events)["triage"]["hypotheses"]
        self.assertEqual((found["id"], found["text"], found["confidence"]), (claim, "Stays too long on stuck problems", "medium"))
        self.assertEqual([self.ids(found[name]) for name in ("supporting", "contradicting", "inconclusive", "unclassified")],
                         [[self.M1], [self.M3], [self.M2], []])
        self.assertEqual((found["status"], found["latest"]["review_id"], found["latest"]["text"]), ("outdated", last, "Left B after 15m, twice"))
        self.assertEqual((found["last_event_at"], found["last_seen"]), (300, 7000), "when it was observed isn't when it was written about")
        # It can come back, also by naming the follow-up; and revising a follow-up takes its verdict away.
        again = self.review(8000, {"text": "40m on C", "hypothesis": last + "#1", "status": "open",
                                   "supporting_refs": self.on("dddd4444dddd4444")}, mashup="dddd4444dddd4444")
        [found] = self.patterns(events)["triage"]["hypotheses"]
        self.assertEqual((found["status"], self.ids(found["supporting"])), ("open", [self.M1, "dddd4444dddd4444"]))
        self.review(9000, revises=again, mashup="dddd4444dddd4444")
        [found] = self.patterns(events)["triage"]["hypotheses"]
        self.assertEqual((found["status"], self.ids(found["supporting"])), ("outdated", [self.M1]))

    def test_hypotheses_that_share_a_theme_are_never_merged_by_their_words(self):
        self.review(1000, {"text": "Stays too long on stuck problems", "tags": ["triage"], "supporting_refs": self.on(self.M1)},
                    {"text": "Abandons promising ideas too early", "tags": ["triage"], "supporting_refs": self.on(self.M1)}, mashup=self.M1)
        self.review(2000, {"text": "Stays too long on stuck problems", "tags": ["triage"], "supporting_refs": self.on(self.M2)}, mashup=self.M2)
        theme = self.patterns()["triage"]
        self.assertEqual((theme["reviews"], theme["events"], theme["hypothesis_count"]), (2, 2, 3))
        self.assertEqual([self.ids(h["supporting"]) for h in theme["hypotheses"]], [[self.M2], [self.M1], [self.M1]])

    def test_records_from_before_these_fields_stay_readable_and_unclassified(self):
        old = {"id": "rev_old", "created_at": 1000, "summary": "s", "scope": {"kind": "mashup", "mashup_id": self.M1}, "refs": [],
               "facts": [], "recommendations": [], "objective_ids": [], "analysis_markdown": None, "revises": None, "source": {},
               "idempotency_key": None, "interpretations": [
                   {"text": "Poor triage", "kind": "weakness", "confidence": "high", "tags": ["triage"], "supporting_refs": []},
                   {"text": "Untagged", "kind": "note", "confidence": "low", "tags": [], "supporting_refs": self.on(self.M2)}]}
        self.coach_path.parent.mkdir(parents=True)
        self.coach_path.write_text(json.dumps({"version": 1, "handles": {"tester": {"reviews": [old], "objectives": []}}}), encoding="utf-8")
        before = self.coach_path.read_bytes()
        found = self.patterns()
        [triage] = found["triage"]["hypotheses"]
        self.assertEqual((triage["id"], triage["status"], triage["latest"]), ("rev_old#1", "open", None))
        self.assertEqual((triage["supporting"], self.ids(triage["unclassified"])), ([], [self.M1]), "being about it isn't support")
        self.assertEqual(self.ids(found["untagged"]["hypotheses"][0]["supporting"]), [self.M2], "what it did say is kept")
        for argv in (["coach"], ["coach", "history"], ["coach", "patterns"], ["coach", "show", "rev_old"]):
            for fmt in ("json", "markdown", "terminal"):
                code, _, err = self.run_cli([*argv, "--handle", "tester", "--format", fmt])
                self.assertEqual(code, 0, err)
        self.assertEqual(self.coach_path.read_bytes(), before, "reading never rewrites it")
        # And a new review can still say what later evidence means for it.
        self.review(2000, {"text": "Fine", "hypothesis": "rev_old#1", "status": "refuted", "contradicting_refs": self.on(self.M2)})
        self.assertEqual(self.patterns()["triage"]["hypotheses"][0]["status"], "refuted")

    def test_missing_evidence_is_said_to_be_missing(self):
        self.review(1000, {"text": "Rushes proofs", "tags": ["proofs"]})
        self.review(1001, {"text": "Rushes tests", "tags": ["tests"], "supporting_refs": self.on(self.M1)})
        found = self.patterns()
        [claim] = found["proofs"]["hypotheses"]
        self.assertEqual((found["proofs"]["events"], claim["last_event_at"]), (0, None))
        self.assertEqual([claim[name] for name in ("supporting", "contradicting", "inconclusive", "unclassified")], [[], [], [], []])
        self.assertEqual(found["tests"]["hypotheses"][0]["supporting"], [{"kind": "mashup", "id": self.M1, "at": None}], "undated, not dropped")
        _, text, _ = self.run_cli(["coach", "patterns", "--handle", "tester", "--format", "markdown"])
        self.assertIn("evidence: no evidence cited", text)
        self.assertIn("evidence: 1 for ·", text)

    def test_themes_are_ranked_by_events_and_open_hypotheses_not_by_mentions(self):
        for n in range(5):
            self.review(3000 + n, {"text": f"Triage, take {n}", "tags": ["triage"]}, mashup=self.M1)
        closed = self.review(1000, {"text": "Skips proofs", "tags": ["proofs"]}, mashup=self.M1)
        for n, mashup in enumerate((self.M1, self.M2)):
            self.review(1001 + n, {"text": "Skips small cases", "tags": ["testing"]}, mashup=mashup)
        for n, mashup in enumerate((self.M1, self.M2, self.M3)):
            self.review(5000 + n, {"text": "Proved it", "hypothesis": closed + "#1", "status": "refuted",
                                   "contradicting_refs": self.on(mashup)}, mashup=mashup)
        self.assertEqual(list(self.patterns()), ["testing", "triage", "proofs"])
        self.assertEqual(self.patterns()["proofs"]["events"], 3)
        summary = {p["theme"]: p for p in coach.coaching_summary(coach.load_store(self.coach_path), "tester", [], [], 9000)["recurring_patterns"]}
        self.assertEqual((len(summary["triage"]["hypotheses"]), summary["triage"]["hypothesis_count"]), (coach.SUMMARY_HYPOTHESES, 5))
        _, text, _ = self.run_cli(["coach", "--handle", "tester", "--format", "markdown"])
        self.assertIn("2 more: see `gitgud coach patterns`", text)

    def test_a_link_has_to_name_a_saved_interpretation(self):
        first = self.review(1000, {"text": "a"}, mashup=self.M1)
        before = self.coach_path.read_bytes()
        for wrong in ("rev_nope#1", first, first + "#2", first + "#0"):
            with self.subTest(wrong), self.assertRaises(NotFoundError):
                self.review(2000, {"text": "b", "hypothesis": wrong})
        for item in ({"text": "b", "status": "refuted"}, {"text": "b", "status": "wrong", "hypothesis": first + "#1"},
                     {"text": "b", "hypothesis": first + "#1", "contradicting_refs": ["m1"]}, {"text": "b", "hypothesis": 1}):
            with self.subTest(item), self.assertRaises(ValidationError):
                self.review(2000, item)
        self.assertEqual(self.coach_path.read_bytes(), before)
        payload = {"scope": "general", "summary": "s", "interpretations": [{"text": "b", "hypothesis": "rev_nope#1"}]}
        code, _, err = self.run_cli(["coach", "review", "add", "--json-stdin", "--handle", "tester"], json.dumps(payload))
        self.assertEqual((code, "rev_nope#1" in err), (3, True))

    def test_what_an_objective_achieved_is_not_evidence_for_the_diagnosis(self):
        first = self.review(1000, {"text": "Skips small cases", "tags": ["testing"]}, mashup=self.M1)
        obj = self.objective(1100, status="active", agreed_by_user=True, origin_review_id=first, horizon={"kind": "mashups", "target_count": 1})
        before = self.patterns()
        coach.evaluate_objective(self.coach_path, "tester", obj["id"], {"verdict": "improving", "summary": "s", "mashup_refs": [self.M2]}, 1300)
        self.assertEqual(self.patterns(), before)
        # And linking evidence leaves the objective as it was: its horizon, evaluations and status are separate.
        store = coach.load_store(self.coach_path)
        objectives = coach.list_objectives(store, "tester", [], [{"id": self.M2, "at": 1200}], 1400)
        self.review(1500, {"text": "Tested", "hypothesis": first + "#1", "status": "outdated", "contradicting_refs": self.on(self.M2)}, mashup=self.M2)
        self.assertEqual(coach.list_objectives(coach.load_store(self.coach_path), "tester", [], [{"id": self.M2, "at": 1200}], 1400), objectives)

    def test_reviews_are_found_by_the_events_their_evidence_names(self):
        self.review(1000, {"text": "a", "supporting_refs": self.on(self.M1)}, scope="period")
        self.review(1001, {"text": "b"}, scope={"kind": "vc", "contest_id": 1975})
        self.review(1002, {"text": "Rushed in 1975"})
        store = coach.load_store(self.coach_path)
        self.assertEqual([r["summary"] for r in coach.list_reviews(store, "tester", mashup_id=self.M1)], ["at 1000"])
        self.assertEqual([r["summary"] for r in coach.list_reviews(store, "tester", vc_id=1975)], ["at 1002", "at 1001"])
        self.assertEqual(coach.list_reviews(store, "tester", vc_id=1976), [])


if __name__ == "__main__":
    unittest.main()
