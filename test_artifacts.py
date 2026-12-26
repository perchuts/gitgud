import json
import os
import tempfile
import unittest
from pathlib import Path

import gitgud_artifacts as artifacts
from gitgud_training import ValidationError


class ArtifactTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cache_dir = self.root / "cache"
        self.data_dir = self.root / "data"
        self.work_dir = self.root / "cp"
        self.inbox_dir = self.root / "downloads"
        self.work_dir.mkdir(parents=True)
        self.inbox_dir.mkdir(parents=True)

    def sample_capture(self, kind="problem", cid=1817, index="C", title="Secret Original Title"):
        return {
            "v": 1, "kind": "gitgud-statement", "captured_at": 1766700000,
            "source_url": f"https://codeforces.com/{'gym' if kind == 'gym' else 'contest'}/{cid}/problem/{index}",
            "target": {"kind": kind, "contestId": cid, "index": index},
            "title": title, "time_limit": "2 seconds", "memory_limit": "256 megabytes",
            "statement_markdown": "Given $n$, compute the answer.",
            "input_spec": "One integer $n$.", "output_spec": "One integer.",
            "samples": [{"input": "3", "output": "6"}], "notes_section": "",
            "warnings": ["1 image(s) not captured"],
            "flags": {"has_images": True, "image_urls": ["https://codeforces.com/img.png"],
                      "is_interactive": False, "incomplete": False},
        }

    def test_statement_inbox_ingest_and_blind_mashup_isolation(self):
        # Capture regular CF problem 1817C AND a gym letter 555001 D
        (self.inbox_dir / "gitgud-statement-problem-1817-C.json").write_text(
            json.dumps(self.sample_capture("problem", 1817, "C", "Original Title 1817C")), encoding="utf-8")
        (self.inbox_dir / "gitgud-statement-gym-555001-D.json").write_text(
            json.dumps(self.sample_capture("gym", 555001, "D", "Gym Letter D")), encoding="utf-8")
        res = artifacts.ingest_inbox(self.cache_dir, self.inbox_dir, 1766700100)
        self.assertEqual(sorted(res["saved"]), ["cf_1817_C", "gym_555001_D"])
        # Re-ingesting is idempotent
        res2 = artifacts.ingest_inbox(self.cache_dir, self.inbox_dir, 1766700200)
        self.assertEqual(res2["saved"], [])
        self.assertEqual(sorted(res2["unchanged"]), ["cf_1817_C", "gym_555001_D"])

        # Blind mashup lookup without gym_id or original MUST NOT fall back to cf_1817_C
        none_stmt = artifacts.statement_for_mashup(self.cache_dir, "m1234567890abcde", "D", gym_id=None, original=None)
        self.assertIsNone(none_stmt)
        # With gym_id it loads gym_555001_D and blind public_statement strips title & source_url
        gym_stmt = artifacts.statement_for_mashup(self.cache_dir, "m1234567890abcde", "D", gym_id=555001, original=None)
        self.assertIsNotNone(gym_stmt)
        pub = artifacts.public_statement(gym_stmt, blind=True, show_details=False)
        self.assertNotIn("title", pub)
        self.assertNotIn("source_url", pub)
        self.assertTrue(pub["flags"]["has_images"])

    def test_code_snapshots_honest_provenance_and_sol_cpp_reuse(self):
        sol = self.work_dir / "sol.cpp"
        sol.write_text("// Problem A solution\nint main() { return 0; }\n", encoding="utf-8")
        target_a = {"kind": "session", "session_id": "sessA", "problem": {"contestId": 1817, "index": "A"}}
        target_b = {"kind": "session", "session_id": "sessB", "problem": {"contestId": 1817, "index": "B"}}

        artifacts.link_code(self.data_dir, "tester", target_a, sol, 1000)
        snap_unassoc, dup = artifacts.snapshot_code(self.data_dir, "tester", target_a, sol, 1005, label="discussion")
        self.assertFalse(dup)
        self.assertEqual(snap_unassoc["submission_association"], "unassociated")
        self.assertFalse(snap_unassoc["submission_content_verified"])

        # Explicitly supplying --submission-id STILL marks submission_content_verified=False!
        snap_claimed, _ = artifacts.snapshot_code(self.data_dir, "tester", target_a, sol, 1010,
                                                  label="rejected", submission_id=299001122)
        self.assertEqual(snap_claimed["submission_association"], "user_claimed_unverified")
        self.assertFalse(snap_claimed["submission_content_verified"])

        # Reuse sol.cpp for Problem B and modify it AFTER Problem A ended at t=1100
        sol.write_text("// Problem B solution!\nint main() { return 42; }\n", encoding="utf-8")
        os.utime(sol, (1200, 1200))
        artifacts.link_code(self.data_dir, "tester", target_b, sol, 1200)

        # Inspecting Problem A (closed at 1100) flags shared file reuse and omits overwritten live text!
        ctx_a = artifacts.code_context(self.data_dir, "tester", target_a, code_file=str(sol),
                                       default_ok=False, closed_at=1100)
        self.assertTrue(ctx_a["current"]["is_shared_file"])
        self.assertTrue(ctx_a["current"]["may_belong_to_another_problem"])
        self.assertIsNone(ctx_a["current"]["text"])
        self.assertTrue(len(ctx_a["current"]["warnings"]) >= 2)
        # But Problem A's frozen snapshot is preserved intact!
        self.assertIn("Problem A solution", ctx_a["snapshots"][0]["text"])

    def test_security_rejects_credentials_binaries_and_gitgud_internals(self):
        env_file = self.work_dir / ".env"
        env_file.write_text("SECRET=123\n", encoding="utf-8")
        with self.assertRaises(ValidationError):
            artifacts.read_source(env_file)

        bin_file = self.work_dir / "a.out"
        bin_file.write_bytes(b"\x7fELF\x00\x01\x02")
        with self.assertRaises(ValidationError):
            artifacts.read_source(bin_file)

        big_file = self.work_dir / "huge.cpp"
        big_file.write_bytes(b"a" * (artifacts.MAX_CODE_BYTES + 1))
        with self.assertRaises(ValidationError):
            artifacts.read_source(big_file)

        internal = self.data_dir / "notes.json"
        internal.parent.mkdir(parents=True, exist_ok=True)
        internal.write_text("{}", encoding="utf-8")
        with self.assertRaises(ValidationError):
            artifacts.read_source(internal, protected=(self.data_dir,))

    def test_blind_mashup_code_hides_original_filename(self):
        f = self.work_dir / "1817C_solution.cpp"
        f.write_text("int main(){}\n", encoding="utf-8")
        target = {"kind": "mashup", "mashup_id": "a1b2c3d4e5f60708", "letter": "B"}
        artifacts.link_code(self.data_dir, "tester", target, f, 1000)
        artifacts.snapshot_code(self.data_dir, "tester", target, f, 1005, label="current")
        ctx = artifacts.code_context(self.data_dir, "tester", target, blind=True, show_details=False)
        self.assertEqual(ctx["current"]["file"], "B.cpp")
        self.assertNotIn("path", ctx["current"])
        self.assertNotIn("1817C", json.dumps(ctx))

    def test_a_capture_never_replaces_a_better_one(self):
        def capture(text, at=1000, incomplete=False):
            raw = self.sample_capture()
            raw.update(statement_markdown=text, captured_at=at)
            raw["flags"]["incomplete"] = incomplete
            return artifacts.parse_capture(raw)

        def cached():
            return artifacts.statement_for_problem(self.cache_dir, 1817, "C")["statement_markdown"]

        artifacts.save_statement(self.cache_dir, "cf_1817_C", capture("GOOD"), "file", 1)
        with self.assertRaises(ValidationError):
            artifacts.save_statement(self.cache_dir, "cf_1817_C", capture(" \n"), "file", 2)
        _, status, reason = artifacts.save_statement(self.cache_dir, "cf_1817_C", capture("HALF", 2000, True), "file", 3)
        self.assertEqual((status, cached()), ("skipped", "GOOD"))
        self.assertIn("complete", reason)
        # The browser's "(1)" copy is the newer one but sorts first, and an old download can stay around.
        for name, text, at in (("gitgud-statement-problem-1817-C (1).json", "NEW", 3000),
                               ("gitgud-statement-problem-1817-C.json", "OLD", 500)):
            (self.inbox_dir / name).write_text(json.dumps({**self.sample_capture(), "statement_markdown": text, "captured_at": at}))
        result = artifacts.ingest_inbox(self.cache_dir, self.inbox_dir, 4)
        self.assertEqual((result["saved"], cached()), (["cf_1817_C"], "NEW"))
        self.assertEqual([s["key"] for s in result["skipped"]], ["cf_1817_C"])
        # One the user names explicitly is taken even if it is older.
        artifacts.save_statement(self.cache_dir, "cf_1817_C", capture("CHOSEN", 100), "file", 5)
        self.assertEqual(cached(), "CHOSEN")

    def test_automatic_snapshots_never_take_another_problems_code(self):
        sol = self.work_dir / "sol.cpp"
        a, b = ({"kind": "session", "session_id": sid} for sid in "AB")

        def write(text, at):
            sol.write_text(text, encoding="utf-8")
            os.utime(sol, (at, at))

        def texts(target):
            found = artifacts.code_context(self.data_dir, "tester", target)["snapshots"]
            return [s["text"] for s in found]

        write("A1", 1000)
        artifacts.link_code(self.data_dir, "tester", a, sol, 1000)
        artifacts.maybe_auto_snapshot(self.data_dir, "tester", a, "hint", "solving", 1010)
        write("B1", 2000)
        artifacts.link_code(self.data_dir, "tester", b, sol, 2000)
        artifacts.maybe_auto_snapshot(self.data_dir, "tester", a, "hint", "solving", 2010)
        artifacts.maybe_auto_snapshot(self.data_dir, "tester", b, "hint", "solving", 2020)
        self.assertEqual((texts(a), texts(b)), (["A1"], ["B1"]))
        self.assertIsNone(artifacts.code_context(self.data_dir, "tester", a)["current"]["text"])
        # Linking it to A again says that it is A's now, even though A ended before.
        write("A2", 3000)
        artifacts.link_code(self.data_dir, "tester", a, sol, 3000)
        artifacts.maybe_auto_snapshot(self.data_dir, "tester", a, "hint", "upsolve", 3010, closed_at=1500)
        self.assertEqual(texts(a), ["A1", "A2"])
        self.assertEqual(artifacts.code_context(self.data_dir, "tester", a, closed_at=1500)["current"]["text"], "A2")

    def test_the_default_file_is_only_saved_for_the_problem_it_was_edited_for(self):
        sol = self.work_dir / "sol.cpp"
        target = {"kind": "session", "session_id": "S"}

        def snapshots(edited_at, opened_at=1000, closed_at=2000):
            sol.write_text(f"edited {edited_at}", encoding="utf-8")
            os.utime(sol, (edited_at, edited_at))
            artifacts.maybe_auto_snapshot(self.data_dir, "tester", target, "done", "solving", 2500, code_file=str(sol),
                                          opened_at=opened_at, closed_at=closed_at)
            return [s["text"] for s in artifacts.code_context(self.data_dir, "tester", target)["snapshots"]]

        self.assertEqual(snapshots(2400), [], "edited after the AC: maybe for the next problem")
        self.assertEqual(snapshots(900), [], "not touched since the problem was opened")
        self.assertEqual(snapshots(1900), ["edited 1900"])

    def test_an_unreadable_file_of_a_blind_letter_is_not_named(self):
        f = self.work_dir / "1975E_chain.cpp"
        f.write_text("int main(){}", encoding="utf-8")
        target = {"kind": "mashup", "mashup_id": "a1b2c3d4e5f60708", "letter": "B"}
        artifacts.link_code(self.data_dir, "tester", target, f, 1000)
        f.unlink()
        blind = artifacts.code_context(self.data_dir, "tester", target, blind=True)
        self.assertNotIn("1975E", json.dumps(blind))
        self.assertIn("can't be read", blind["unavailable"])
        self.assertIn("1975E", artifacts.code_context(self.data_dir, "tester", target)["unavailable"])


if __name__ == "__main__":
    unittest.main()
