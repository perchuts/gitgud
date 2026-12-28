import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import gitgud
import gitgud_core
import gitgud_skill as skill
import gitgud_training as training


REPO = Path(__file__).resolve().parent
SKILL_DIR = REPO / "skills" / "gitgud"


class SkillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)

    def test_skill_frontmatter_and_references_exist(self):
        skill_md = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(skill_md.startswith("---\n"))
        fm_end = skill_md.index("\n---\n", 4)
        fm = skill_md[4:fm_end]
        self.assertIn("name: gitgud", fm)
        self.assertIn("description:", fm)
        # Bilingual triggers (EN + PT)
        self.assertIn("mashup", fm.lower())
        self.assertIn("terminei", fm.lower())
        self.assertIn("contraexemplo", fm.lower())
        # All relative reference links in SKILL.md exist on disk
        for rel in re.findall(r"\(references/([^)]+\.md)\)", skill_md):
            self.assertTrue((SKILL_DIR / "references" / rel).is_file(), f"missing reference {rel}")

    def test_what_agents_load_stays_short(self):
        """AGENTS.md is read in every session and SKILL.md in every coaching one. Shorten something instead of raising these."""
        for path, limit in ((REPO / "AGENTS.md", 10_000), (SKILL_DIR / "SKILL.md", 9_000),
                            *((path, 11_000) for path in (SKILL_DIR / "references").glob("*.md"))):
            self.assertLessEqual(len(path.read_bytes()), limit, f"{path.name} is too long")

    def test_all_documented_cli_commands_in_skill_parse_validly(self):
        """Extract `gitgud ...` command examples from SKILL.md and references/*.md and verify
        each parses cleanly via gitgud.parse_args() without errors."""
        files = [SKILL_DIR / "SKILL.md", *sorted((SKILL_DIR / "references").glob("*.md"))]
        checked = 0
        placeholder_map = {
            "CONTEST_ID": "1975", "ID": "obj_1234567890ab", "FILE": "/tmp/sol.cpp",
            "LETTER": "D", "L": "D", "D": "D",
        }
        with patch.object(gitgud_core, "CONFIG_FILE", str(self.home / "empty_config")):
            for path in files:
                text = path.read_text(encoding="utf-8")
                # Match commands in fenced bash blocks or inline backticks starting with `gitgud `
                candidates = []
                for block in re.findall(r"```bash\n(.*?)```", text, re.DOTALL):
                    for line in block.splitlines():
                        line = line.strip()
                        if line.startswith("gitgud ") and not line.endswith("\\"):
                            # Strip heredoc suffix (<<'EOF') if present
                            line = line.split("<<")[0].strip()
                            candidates.append(line)
                for inline in re.findall(r"`(gitgud [^`\n]+)`", text):
                    if "<" not in inline and "..." not in inline and "|" not in inline:
                        candidates.append(inline)
                for cmd in candidates:
                    tokens = shlex.split(cmd)[1:]
                    if not tokens or any(t in ("--help", "-h") or "<" in t or "..." in t for t in tokens):
                        continue
                    # Replace obvious uppercase placeholders with valid sample values
                    normalized = [placeholder_map.get(t, t) for t in tokens]
                    # Commands other than config/skill require --handle when no config file exists
                    if normalized[0] not in ("config", "skill", "receiver") and "--handle" not in normalized:
                        normalized += ["--handle", "tester"]
                    try:
                        gitgud.parse_args(normalized)
                    except SystemExit as exc:
                        self.fail(f"Command in {path.name} failed parse_args: {cmd!r} -> {normalized!r} (exit {exc.code})")
                    checked += 1
        self.assertGreaterEqual(checked, 20)

    def test_skill_install_idempotent_symlink_copy_conflict_and_uninstall(self):
        # Default install uses ONLY minimal non-redundant targets: shared (~/.agents/skills/gitgud) and claude (~/.claude/skills/gitgud)
        res = skill.install(home=self.home)
        self.assertEqual([r["target"] for r in res["results"]], ["shared", "claude"])
        self.assertEqual(res["conflicts"], [])
        for r in res["results"]:
            self.assertEqual(r["action"], "installed")
            self.assertEqual(r["mode"], "symlink")
            self.assertTrue(r["symlink_readable"])
            self.assertTrue((Path(r["path"]) / "SKILL.md").is_file())
        # Should NOT create redundant ~/.gemini/config/skills or ~/.gemini/skills by default
        self.assertFalse((self.home / ".gemini" / "config" / "skills" / "gitgud").exists())

        # Re-running is idempotent
        res2 = skill.install(home=self.home)
        self.assertTrue(all(r["action"] == "up_to_date" for r in res2["results"]))

        # Status reports linked and includes local vs cloud note
        st = skill.status(home=self.home)
        self.assertEqual({t["target"]: t["status"] for t in st["targets"]}, {"shared": "linked", "claude": "linked"})
        self.assertTrue(any("cloud-hosted" in n for n in st["notes"]))

        # Copy mode writes metadata and detects drift when edited
        res_copy = skill.install(targets=["antigravity"], copy=True, home=self.home)
        self.assertEqual(res_copy["results"][0]["mode"], "copy")
        self.assertEqual(res_copy["results"][0]["status"], "copied_current")
        # A copy the user edited is told apart from one that is only older than the repository
        copied_md = self.home / ".gemini" / "config" / "skills" / "gitgud" / "SKILL.md"
        copied_md.write_text(copied_md.read_text(encoding="utf-8") + "\n# drift\n", encoding="utf-8")
        st2 = skill.status(targets=["antigravity"], home=self.home)
        self.assertEqual(st2["targets"][0]["status"], "copied_modified")

        # Conflict detection: unrelated directory in ~/.codex/skills/gitgud must NOT be overwritten
        unrelated = self.home / ".codex" / "skills" / "gitgud"
        unrelated.mkdir(parents=True)
        (unrelated / "custom.txt").write_text("user skill", encoding="utf-8")
        res_conf = skill.install(targets=["codex"], home=self.home)
        self.assertEqual(len(res_conf["conflicts"]), 1)
        self.assertTrue((unrelated / "custom.txt").is_file())

        # Uninstall removes only gitgud-managed targets, leaving unrelated user skill intact!
        un = skill.uninstall(home=self.home)
        self.assertTrue((unrelated / "custom.txt").is_file())
        self.assertFalse((self.home / ".agents" / "skills" / "gitgud").exists())
        self.assertFalse((self.home / ".claude" / "skills" / "gitgud").exists())
        self.assertEqual(len(un["skipped_unmanaged"]), 1)
        # The edited copy stays, too, until the user says that the edits can go
        self.assertEqual(len(un["skipped_modified"]), 1)
        self.assertIn("# drift", copied_md.read_text(encoding="utf-8"))
        skill.uninstall(home=self.home, force=True)
        self.assertFalse(copied_md.parent.exists())
        self.assertTrue((unrelated / "custom.txt").is_file(), "--force never removes an unrelated skill")

    def fake_source(self):
        """A copy of the skill in a repository of its own, so that a mistake can't cost the real one."""
        source = self.home / "gitgud" / "skills" / "gitgud"
        shutil.copytree(SKILL_DIR, source)
        (self.home / "gitgud" / "gitgud.py").write_text("the program", encoding="utf-8")
        return source

    def test_uninstall_with_only_a_folder_leaves_the_other_installations(self):
        skill.install(home=self.home)
        skill.install(custom_dir=self.home / "custom", home=self.home)
        result = skill.uninstall(custom_dir=self.home / "custom", home=self.home)
        self.assertEqual([(r["target"], r["action"]) for r in result["results"]], [("custom", "removed")])
        self.assertTrue((self.home / ".claude" / "skills" / "gitgud" / "SKILL.md").is_file())

    def test_the_canonical_skill_survives_every_way_of_reaching_it(self):
        source = self.fake_source()
        (self.home / ".agents").mkdir()
        (self.home / ".agents" / "skills").symlink_to(source.parent)  # the installed path *is* the source
        places = {"parent link": {"targets": ["shared"]}, "the source": {"custom_dir": source.parent},
                  "around it": {"custom_dir": self.home}, "inside it": {"custom_dir": source / "references"}}
        before = skill.tree_digest(source)
        for name, where in places.items():
            for copy in (False, True):
                with self.subTest(name, copy=copy):
                    skill.install(**where, copy=copy, force=True, source=source, home=self.home)
                    skill.uninstall(**where, force=True, source=source, home=self.home)
                    self.assertEqual(skill.tree_digest(source), before)
                    self.assertTrue((self.home / "gitgud" / "gitgud.py").is_file())
        plain = skill.install(targets=["shared"], source=source, home=self.home)
        self.assertEqual((plain["results"][0]["action"], plain["conflicts"]), ("up_to_date", []))

    def test_a_copy_is_updated_freely_but_local_edits_need_force(self):
        source = self.fake_source()
        where = {"targets": ["claude"], "source": source, "home": self.home}
        installed = self.home / ".claude" / "skills" / "gitgud"
        skill.install(**where, copy=True)
        with open(source / "SKILL.md", "a", encoding="utf-8") as f:
            f.write("\nupstream\n")
        self.assertEqual(skill.status(**where)["targets"][0]["status"], "copied_outdated")
        self.assertEqual(skill.install(**where, copy=True)["results"][0]["action"], "updated")
        self.assertIn("upstream", (installed / "SKILL.md").read_text(encoding="utf-8"))

        (installed / "MY_NOTES.md").write_text("mine", encoding="utf-8")
        for copy in (True, False):  # switching to a link would discard them just the same
            result = skill.install(**where, copy=copy)
            self.assertEqual((result["results"][0]["action"], len(result["conflicts"])), ("conflict", 1))
        self.assertEqual(skill.uninstall(**where)["results"][0]["action"], "skipped_modified")
        self.assertTrue((installed / "MY_NOTES.md").is_file())
        self.assertEqual(skill.install(**where, copy=True, force=True)["results"][0]["action"], "updated")
        self.assertFalse((installed / "MY_NOTES.md").exists())

    def test_cross_process_eleven_step_longitudinal_coaching_workflow(self):
        """End-to-end simulation across independent CLI subprocesses (zero shared memory or
        conversation state):
        1. Create practice session 1
        2. Record timestamped observations
        3. Retrieve focused context programmatically (`digest --current`)
        4. Register a hint (`hint record`)
        5. Finish the session (simulate AC & report)
        6. Save a coaching review & establish an agreed objective (`coach review add`, `coach objective add --agree`)
        7. (All processes terminate; completely separate processes run next)
        8. Record additional practice sessions (sessions 2 and 3, reaching horizon of 2 sessions!)
        9. Start a brand-new independent CLI process
        10. Retrieve the active/due objective and subsequent training evidence (`coach objectives --due`, `coach objective sessions`)
        11. Save an evaluation of that objective (`coach objective evaluate`) and verify persistence.
        """
        env = {
            **os.environ,
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / "xdg_config"),
            "XDG_CACHE_HOME": str(self.home / "xdg_cache"),
            "XDG_DATA_HOME": str(self.home / "xdg_data"),
        }
        cfg = self.home / "xdg_config" / "gitgud" / "config"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text("--handle tester\n", encoding="utf-8")

        def cli(*args, stdin_text=None):
            proc = subprocess.run(
                [sys.executable, str(REPO / "gitgud.py"), *args],
                env=env, input=stdin_text, capture_output=True, text=True, check=False,
            )
            return proc.returncode, proc.stdout, proc.stderr

        # Seed isolated cache with session 1 active on 1817C
        t0 = 1766000000
        prob1 = {"contestId": 1817, "index": "C", "name": "Similar Polynomials", "rating": 2400, "tags": ["math"]}
        prob2 = {"contestId": 1817, "index": "B", "name": "Fish Graph", "rating": 1900, "tags": ["graphs"]}
        prob3 = {"contestId": 1817, "index": "A", "name": "Almost Increasing Subsequence", "rating": 1500, "tags": ["dp"]}
        cache_dir = self.home / "xdg_cache" / "gitgud"
        training.save_json(cache_dir / "catalog_cache.json", {
            "updated_at": t0,
            "contests": [{"id": 1817, "name": "Codeforces Round 869 (Div. 1)", "startTimeSeconds": t0 - 86400}],
            "problemset": {"problems": [prob1, prob2, prob3], "problemStatistics": []},
        })
        user_cache = cache_dir / "solved_cache.json"
        # Step 1: Practice session 1 active
        training.save_json(user_cache, {
            "tester": {
                "last_checked": t0, "submission_format": gitgud_core.SUBMISSION_FORMAT,
                "active": {**prob1, "picked_at": t0, "session_id": "sess_001"},
                "suggestions": [],
                "training": {
                    "submissions": {},
                    "sessions": [{"id": "sess_001", "problem": prob1, "started_at": t0, "status": "active"}],
                    "virtual_reports": {},
                },
            }
        })

        # Step 2: Record observation in independent process
        rc, out, err = cli("note", "try interpolating difference polynomials", "70")
        self.assertEqual(rc, 0, err)

        # Step 3: Retrieve focused context programmatically in new process
        rc, out, err = cli("digest", "--current", "--format", "json")
        self.assertEqual(rc, 0, err)
        d_cur = json.loads(out)
        self.assertEqual(d_cur["session"]["session_id"], "sess_001")
        self.assertEqual(d_cur["session"]["note_count"], 1)

        # Step 4: Register a hint in new process
        rc, out, err = cli("hint", "record", "--level", "1", "--type", "conceptual",
                           "--text", "Compare leading coefficients of degree d-1.",
                           "--idempotency-key", "h-sess1-1", "--format", "json")
        self.assertEqual(rc, 0, err)
        hint_id = json.loads(out)["hint"]["id"]
        self.assertTrue(hint_id.startswith("h_"))

        # Step 5: Finish session 1 (solved) in cache
        c = json.loads(user_cache.read_text(encoding="utf-8"))
        c["tester"]["active"] = None
        c["tester"]["training"]["sessions"][0].update(
            status="solved", ended_at=t0 + 2400, solved_at=t0 + 2400,
            elapsed_seconds=2400, spent_seconds=2300, attempts=1, failed_attempts=0,
        )
        training.save_json(user_cache, c)

        # Step 6: Save coaching review & establish agreed objective (horizon: next 2 sessions)
        rc, out, err = cli("coach", "review", "add", "--json-stdin", "--format", "json",
                           stdin_text=json.dumps({
                               "scope": {"kind": "session", "session_id": "sess_001", "problem": "1817C"},
                               "summary": "Needed L1 nudge to inspect leading coefficients.",
                               "facts": ["1 note before hint; AC after L1 conceptual hint"],
                               "interpretations": [{"text": "Delayed checking degree/invariant bounds", "kind": "hypothesis", "confidence": "low", "tags": ["invariants"]}],
                               "recommendations": ["Write invariant/boundary table within first 10m."],
                               "idempotency_key": "rev-sess1",
                           }))
        self.assertEqual(rc, 0, err)
        rev_id = json.loads(out)["review"]["id"]

        rc, out, err = cli("coach", "objective", "add", "--json-stdin", "--format", "json",
                           stdin_text=json.dumps({
                               "title": "Early invariant check",
                               "intervention": "Within 10 minutes on math/constructive problems, write out degree/parity/extremal invariants.",
                               "origin_review_id": rev_id,
                               "horizon": {"kind": "sessions", "target_count": 2},
                               "status": "active", "agreed_by_user": True,
                               "idempotency_key": "obj-invariants-1",
                           }))
        self.assertEqual(rc, 0, err)
        obj = json.loads(out)["objective"]
        obj_id = obj["id"]
        activated_at = obj["activated_at"]

        # Steps 7 & 8: All earlier processes are gone; record two subsequent finished sessions AFTER activated_at
        c = json.loads(user_cache.read_text(encoding="utf-8"))
        c["tester"]["training"]["sessions"].extend([
            {"id": "sess_002", "problem": prob2, "started_at": activated_at + 100, "ended_at": activated_at + 1200,
             "status": "solved", "elapsed_seconds": 1100, "spent_seconds": 1100, "attempts": 1, "failed_attempts": 0},
            {"id": "sess_003", "problem": prob3, "started_at": activated_at + 2000, "ended_at": activated_at + 2900,
             "status": "solved", "elapsed_seconds": 900, "spent_seconds": 900, "attempts": 1, "failed_attempts": 0},
        ])
        training.save_json(user_cache, c)
        # Confirm sess_002 was independent in a separate CLI call
        rc, out, err = cli("hint", "confirm-independent", "--session", "sess_002", "--format", "json")
        self.assertEqual(rc, 0, err)

        # Steps 9 & 10: Brand-new independent process discovers the due objective & its subsequent sessions!
        rc, out, err = cli("coach", "objectives", "--due", "--format", "json")
        self.assertEqual(rc, 0, err)
        due = json.loads(out)["objectives"]
        self.assertEqual([o["id"] for o in due], [obj_id])
        self.assertTrue(due[0]["progress"]["is_due"])

        rc, out, err = cli("coach", "objective", "sessions", obj_id, "--format", "json")
        self.assertEqual(rc, 0, err)
        ev_sessions = [s["id"] for s in json.loads(out)["progress"]["since_anchor_sessions"]]
        self.assertEqual(ev_sessions, ["sess_002", "sess_003"])

        # Step 11: Save evaluation of the objective in another independent process & verify persistence
        rc, out, err = cli("coach", "objective", "evaluate", obj_id, "--json-stdin", "--format", "json",
                           stdin_text=json.dumps({
                               "verdict": "achieved",
                               "summary": "Both subsequent sessions solved cleanly without hints.",
                               "facts": ["sess_002 confirmed independent (18m)", "sess_003 no recorded assistance (15m)"],
                               "session_refs": ["sess_002", "sess_003"],
                               "new_status": "completed",
                               "conclusion": "Invariant check habit established.",
                               "idempotency_key": "eval-obj-1",
                           }))
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["evaluation"]["verdict"], "achieved")

        rc, out, err = cli("coach", "show", obj_id, "--format", "json")
        self.assertEqual(rc, 0, err)
        final_obj = json.loads(out)["objective"]
        self.assertEqual(final_obj["status"], "completed")
        self.assertEqual(len(final_obj["evaluations"]), 1)
        self.assertEqual(final_obj["conclusion"], "Invariant check habit established.")

    def test_a_later_agent_revises_an_earlier_agents_hypothesis_across_processes(self):
        """Three agents that share nothing but the CLI, each command in a process of its own. The first turns one session
        into a diagnosis. The second looks at the evidence before that diagnosis, finds a counterexample in another
        session and a misreading of the first. The third sees where the hypothesis stands, and why."""
        env = {**os.environ, "HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / "c"),
               "XDG_CACHE_HOME": str(self.home / "k"), "XDG_DATA_HOME": str(self.home / "d")}

        def cli(*args, payload=None, code=0):
            proc = subprocess.run([sys.executable, str(REPO / "gitgud.py"), *args, "--handle", "tester", "--format", "json"], env=env,
                                  input=json.dumps(payload) if payload else None, capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, code, proc.stderr)
            return json.loads(proc.stdout) if code == 0 else proc.stderr

        def save(**payload):
            return cli("coach", "review", "add", "--json-stdin", payload=payload)["review"]["id"]

        t0 = 1766000000
        problems = [{"contestId": 1817, "index": i, "name": f"Problem {i}", "rating": 2000, "tags": ["dp"]} for i in "ABC"]
        training.save_json(self.home / "k" / "gitgud" / "catalog_cache.json", {
            "updated_at": t0, "contests": [{"id": 1817, "name": "Codeforces Round 869 (Div. 1)", "startTimeSeconds": t0 - 86400}],
            "problemset": {"problems": problems, "problemStatistics": []}})
        training.save_json(self.home / "k" / "gitgud" / "solved_cache.json", {"tester": {
            "created_at": t0, "last_checked": t0, "submission_format": gitgud_core.SUBMISSION_FORMAT, "active": None, "suggestions": [],
            "training": {"submissions": {}, "virtual_reports": {}, "sessions": [
                {"id": f"sess_00{n}", "problem": p, "started_at": t0 + n * 10000, "ended_at": t0 + n * 10000 + 3000, "status": "solved",
                 "elapsed_seconds": 3000, "attempts": 1, "failed_attempts": 0} for n, p in enumerate(problems, 1)]}}})
        session = lambda n: {"kind": "session", "id": f"sess_00{n}"}

        # Agent 1: one session, one confident diagnosis, and an objective the user agrees to.
        first = save(scope={"kind": "session", "session_id": "sess_001"}, summary="Coded before proving.", source={"agent": "one"},
                     interpretations=[{"text": "Codes unproved claims", "kind": "weakness", "confidence": "medium", "tags": ["proofs"],
                                       "supporting_refs": [session(1)]}])
        objective = cli("coach", "objective", "add", "--title", "Prove first", "--intervention", "Write the proof", "--horizon-sessions", "2",
                        "--origin-review", first, "--agree")["objective"]["id"]

        # Agent 2: the evidence alone, then what was said about it.
        alone = cli("digest", "--session", "sess_002", "--no-coaching")
        self.assertIsNone(alone["coaching"])
        self.assertEqual(alone["session"]["status"], "solved")
        self.assertNotIn("Codes unproved claims", json.dumps(alone))
        [claim] = cli("coach")["recurring_patterns"][0]["hypotheses"]
        self.assertEqual((claim["id"], claim["status"], [e["id"] for e in claim["supporting"]]), (first + "#1", "open", ["sess_001"]))
        counter = save(scope={"kind": "session", "session_id": "sess_002"}, summary="Proved it before coding.", source={"agent": "two"},
                       interpretations=[{"text": "Proof noted before the first submission", "kind": "strength", "tags": ["proofs"],
                                         "hypothesis": claim["id"], "contradicting_refs": [session(2)]}])
        [claim] = cli("coach", "patterns")["patterns"][0]["hypotheses"]
        self.assertEqual((claim["status"], [e["id"] for e in claim["supporting"]], [e["id"] for e in claim["contradicting"]]),
                         ("open", ["sess_001"], ["sess_002"]), "a counterexample alone closes nothing")
        # The user says that the proof of the first session was on paper: that reading was wrong, not outdated.
        fixed = save(scope={"kind": "session", "session_id": "sess_001"}, summary="The proof was on paper.", source={"agent": "two"}, revises=first,
                     interpretations=[{"text": "Had proved it, too", "hypothesis": claim["id"], "status": "refuted", "contradicting_refs": [session(1)]}])

        # Agent 3: discussed three times, on two events, both against it; and nothing was erased.
        [theme] = cli("coach", "patterns")["patterns"]
        self.assertEqual((theme["reviews"], theme["events"], theme["revised_review_ids"]), (3, 2, [first]))
        [claim] = theme["hypotheses"]
        self.assertEqual((claim["text"], claim["status"], claim["latest"]["review_id"]), ("Codes unproved claims", "refuted", fixed))
        self.assertEqual((claim["supporting"], [e["id"] for e in claim["contradicting"]]), ([], ["sess_002", "sess_001"]))
        self.assertEqual(claim["last_event_at"], t0 + 23000)
        self.assertEqual({r["id"]: r["revised_by"] for r in cli("coach", "history")["reviews"]}, {first: [fixed], counter: [], fixed: []})
        self.assertEqual(cli("coach", "show", first)["review"]["interpretations"][0]["confidence"], "medium")
        saved = cli("coach", "show", objective)["objective"]
        self.assertEqual((saved["status"], saved["evaluations"], saved["origin_review_id"]), ("active", [], first),
                         "what happens to the objective is up to the user")


if __name__ == "__main__":
    unittest.main()
