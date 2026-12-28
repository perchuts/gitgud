import asyncio
import errno
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout  # the builtin one only since Python 3.11
from contextlib import suppress
from pathlib import Path
from unittest.mock import patch

import requests

import gitgud
import gitgud_core
import gitgud_mcp
import gitgud_training as training
import test_digest
import test_receiver

SERVER = Path(gitgud_mcp.__file__).resolve()
HAS_SDK = importlib.util.find_spec("mcp") is not None


class McpCase(unittest.TestCase):
    """A whole home of its own: the server runs as a process, where patching paths can't reach."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.config = self.home / "c" / "gitgud" / "config"
        self.data, self.cache = self.home / "d" / "gitgud", self.home / "k" / "gitgud"
        for folder in (self.config.parent, self.data, self.cache, self.home / "elsewhere"):
            folder.mkdir(parents=True)
        self.config.write_text("--handle Tester\n", encoding="utf-8")
        # A proxy that refuses connections: a request that escapes the mocks fails here, it never leaves the machine.
        self.env = {"HOME": str(self.home), "PATH": os.environ["PATH"], "XDG_CONFIG_HOME": str(self.home / "c"),
                    "XDG_DATA_HOME": str(self.home / "d"), "XDG_CACHE_HOME": str(self.home / "k"),
                    "HTTPS_PROXY": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9", "NO_PROXY": ""}
        for name, value in (("CONFIG_FILE", str(self.config)), ("NOTES_FILE", str(self.data / "notes.json")),
                            ("USER_CACHE", str(self.cache / "solved_cache.json"))):
            patcher = patch.object(gitgud_core, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_server(self, *args, **kwargs):
        return subprocess.run([sys.executable, str(SERVER), *args], env=self.env, cwd=self.home / "elsewhere",
                              capture_output=True, text=True, timeout=60, **kwargs)

    def copy_source(self):
        """A copy of gitgud's modules, for tests that change them."""
        source = self.home / "source"
        source.mkdir()
        for path in SERVER.parent.glob("gitgud*.py"):
            shutil.copy(path, source)
        return source

    def raw(self, request, read=2, server=(str(SERVER),), timeout=30):
        """(answers read, what came after them, stderr) of a client that sends one request after the plain handshake
        clients use today, reads `read` answers and leaves.

        A pipe can block at every step, and only the end of the process unblocks it. So the whole exchange runs in a thread, and
        when `timeout` is over, the server is killed with whatever it started, and the failure says how far it got."""
        messages = [{"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                                                 "clientInfo": {"name": "test", "version": "1"}}},
                    {"method": "notifications/initialized"}, request]
        log, answers = self.home / "server.log", []  # stderr in a file can't fill a pipe, and is there after a kill

        def exchange():
            process.stdin.write(b"".join(json.dumps({"jsonrpc": "2.0", **m}).encode() + b"\n" for m in messages))
            for _ in range(read):
                answers.append(process.stdout.readline().decode())
            process.stdin.close()
            rest = process.stdout.read().decode()
            process.wait()
            return rest

        # Unbuffered, so that closing the pipe of a killed server has nothing left to write.
        with open(log, "wb") as stderr, subprocess.Popen(
                [sys.executable, *server], env=self.env, cwd=self.home / "elsewhere", bufsize=0, start_new_session=True,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr) as process, ThreadPoolExecutor(1) as pool:
            try:
                rest = pool.submit(exchange).result(timeout)
            except (FutureTimeout, BrokenPipeError) as error:
                state = "still running" if process.poll() is None else f"ended with {process.returncode}"
                self.fail(f"{type(error).__name__} (the limit is {timeout} s): the server is {state} after {len(answers)} of {read} "
                          f"answers\nanswers: {answers}\nstderr: {log.read_text(encoding='utf-8', errors='replace')}")
            finally:
                if process.poll() is None:
                    with suppress(ProcessLookupError):  # it can still end by itself just now
                        os.killpg(process.pid, signal.SIGKILL)
        errors = log.read_text(encoding="utf-8")
        self.assertEqual(process.returncode, 0, errors)
        return [json.loads(answer) for answer in answers], rest, errors


# Answers as many requests as it is told to, and then neither reads, answers nor ends, even when its input does. It ends
# after a while so that a client without a deadline fails its test instead of hanging.
STALLED_SERVER = """
import sys, time
for n in range(int(sys.argv[1])):
    sys.stdin.readline()
    print('{"id": %d}' % n, flush=True)
print("stalled on purpose", file=sys.stderr, flush=True)
time.sleep(30)
"""


class ExchangeTests(McpCase):
    def test_a_server_that_stalls_is_killed_at_the_deadline_and_the_failure_says_where(self):
        script, real, started = self.home / "stalled.py", subprocess.Popen, []
        script.write_text(STALLED_SERVER, encoding="utf-8")

        def start(*args, **kwargs):
            started.append(real(*args, **kwargs))
            return started[-1]
        # More than a pipe holds, so that writing it stalls; then reading an answer; then the end after the last one.
        for answered, request in ((0, {"id": 2, "padding": "x" * 1_000_000}), (1, {"id": 2}), (2, {"id": 2})):
            with self.subTest(answered=answered), patch.object(subprocess, "Popen", side_effect=start):
                since = time.monotonic()
                with self.assertRaises(AssertionError) as failure:
                    self.raw(request, server=("-IS", str(script), str(answered)), timeout=2)
                self.assertLess(time.monotonic() - since, 15)
                for shown in ("2 s", "still running", f"{answered} of 2 answers", "stalled on purpose", '{"id": 0}' if answered else "[]"):
                    self.assertIn(shown, str(failure.exception))
                self.assertEqual(started[-1].returncode, -signal.SIGKILL)  # known only once it is reaped
        self.assertEqual(len(started), 3)

    def test_a_server_that_crashes_shows_why(self):
        script = self.home / "crashed.py"
        script.write_text("raise SystemExit('no such module')", encoding="utf-8")
        with self.assertRaisesRegex(AssertionError, "no such module"):
            self.raw({"id": 2}, server=(str(script),))


class ReportTests(McpCase):
    def test_ping_names_the_handle_and_folders_the_cli_uses(self):
        report = gitgud_mcp.ping_report()
        self.assertEqual(report["handle"], "Tester")
        self.assertEqual((report["build"], report["disk_build"], report["restart_required"]), (gitgud_mcp.BUILD, gitgud_mcp.BUILD, False))
        found = self.data.stat()
        self.assertEqual(report["data"], {"path": str(self.data), "exists": True, "folder_id": f"{found.st_dev}:{found.st_ino}"})
        self.assertEqual((report["config"]["path"], report["cache"]["path"]), (str(self.config), str(self.cache)))
        self.assertNotIn("handle_problem", report)

    def test_a_source_change_is_detected_and_pings_still_answer(self):
        source = self.copy_source()
        with patch.object(gitgud_mcp, "HERE", source):
            gitgud_mcp.check_build()
            (source / "gitgud_coach.py").write_text("# newer", encoding="utf-8")
            report = gitgud_mcp.ping_report()
            self.assertEqual((report["build"], report["disk_build"], report["restart_required"], report["handle"]),
                             (gitgud_mcp.BUILD, gitgud_mcp.source_build(), True, "Tester"))
            self.assertNotEqual(report["build"], report["disk_build"])
            with self.assertRaisesRegex(gitgud_mcp.ToolFailure, "restart the client") as refused:
                gitgud_mcp.check_build()
            self.assertEqual(refused.exception.kind, "restart_required")
            shutil.copy(SERVER.parent / "gitgud_coach.py", source)  # undone: this process is the current version again
            self.assertFalse(gitgud_mcp.ping_report()["restart_required"])

    def test_ping_follows_the_profile_and_works_without_a_usable_handle(self):
        self.config.write_text("--profile duo\n[duo]\n--handle Other\n", encoding="utf-8")
        self.assertEqual(gitgud_mcp.ping_report()["handle"], "Other")
        for broken in ("--min-rating 2200\n", "--handle Tester --no-such-option s3cret\n", '--handle "Tester\n'):
            self.config.write_text(broken, encoding="utf-8")
            with patch("sys.stderr") as stderr:
                report = gitgud_mcp.ping_report()
            self.assertIsNone(report["handle"])
            self.assertIn("gitgud show", report["handle_problem"])
            self.assertNotIn("s3cret", json.dumps(report))
            stderr.write.assert_not_called()
        self.config.unlink()
        self.assertEqual(gitgud_mcp.ping_report()["config"]["error"], "ENOENT")

    def test_write_probe_uses_the_real_helpers_and_leaves_nothing(self):
        (self.data / "coaching.json").write_text("not even JSON", encoding="utf-8")
        locked, real_lock = [], training.file_lock
        with patch.object(training, "file_lock", side_effect=lambda path: locked.append(Path(path)) or real_lock(path)):
            report = gitgud_mcp.write_report()
        for name, root in (("data", self.data), ("cache", self.cache)):
            self.assertEqual(report[name], {"path": str(root), "ok": True, "passed": [
                "create_folder", "lock", "write", "replace", "readback", "cleanup"]})
        self.assertTrue(locked and all(path.name == "probe.json" and path.parent.name.startswith(gitgud_mcp.PROBE_PREFIX)
                                       for path in locked))
        self.assertEqual([p.name for p in self.data.iterdir()], ["coaching.json"])
        self.assertEqual((self.data / "coaching.json").read_text(encoding="utf-8"), "not even JSON")
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_a_failed_write_names_the_step_and_errno_and_still_cleans_up(self):
        denied = OSError(errno.EROFS, "Read-only file system")
        for name, step in (("save_json", "write"), ("update_json_file", "replace"), ("file_lock", "lock")):
            with patch.object(training, name, side_effect=denied):
                report = gitgud_mcp.probe_folder(self.data)
            self.assertEqual((report["ok"], report["failed_step"], report["errno"], report["reason"]),
                             (False, step, "EROFS", "Read-only file system"))
            self.assertNotIn("left_behind", report)
            self.assertEqual(list(self.data.iterdir()), [])
        with patch.object(gitgud_mcp.shutil, "rmtree"):
            report = gitgud_mcp.probe_folder(self.data)
        self.assertTrue(Path(report["left_behind"]).is_dir())

    def test_each_folder_is_tested_apart_and_a_missing_one_is_not_created(self):
        self.cache.rmdir()
        report = gitgud_mcp.write_report()
        self.assertTrue(report["data"]["ok"])
        self.assertEqual((report["cache"]["failed_step"], report["cache"]["errno"]), ("create_folder", "ENOENT"))
        self.assertFalse(self.cache.exists())

    @unittest.skipIf(os.geteuid() == 0, "root ignores permissions")
    def test_a_folder_that_refuses_writes_fails_the_probe(self):
        self.data.chmod(0o500)
        self.addCleanup(self.data.chmod, 0o700)
        report = gitgud_mcp.write_report()
        self.assertEqual((report["data"]["failed_step"], report["data"]["errno"]), ("create_folder", "EACCES"))
        self.assertTrue(report["cache"]["ok"])

    def test_network_probe_makes_one_request_and_never_quotes_the_url(self):
        with patch.object(gitgud_core, "get_json", return_value=[{"handle": "Tester", "email": "x"}]) as call:
            self.assertEqual(gitgud_mcp.network_report(), {"ok": True})
        call.assert_called_once_with("user.info", {"handles": "Tester"})
        url = "https://codeforces.com/api/user.info?handles=Tester"
        for error, failure in ((requests.ConnectionError(url), "ConnectionError"), (requests.Timeout(url), "Timeout"),
                               (RuntimeError(url), "Codeforces answered with an error")):
            with patch.object(gitgud_core, "get_json", side_effect=error):
                self.assertEqual(gitgud_mcp.network_report(), {"ok": False, "failure": failure})
        self.config.unlink()
        with patch.object(gitgud_core, "get_json") as call:
            self.assertFalse(gitgud_mcp.network_report()["ok"])
        call.assert_not_called()

    def test_info_works_from_any_folder_without_the_sdk(self):
        shown = self.run_server("--info")
        self.assertEqual(json.loads(shown.stdout), gitgud_mcp.ping_report())
        with patch.dict(sys.modules, {"mcp": None, "mcp.server": None}), self.assertRaises(SystemExit) as stopped:
            gitgud_mcp.main([])
        self.assertIn("requirements-mcp.txt", str(stopped.exception))


# Runs gitgud with Codeforces answered from a file: {"METHOD": result} or {"METHOD": {"error": text}}.
FAKE_CLI = """
import json, sys
sys.path.insert(0, {repo!r})
import gitgud
import gitgud_core
def respond(method, params=None, verbose=False):
    answer = json.load(open({answers!r}))[method if params.get("contestId") != 555001 else "gym " + method]
    if isinstance(answer, dict) and "error" in answer:
        raise RuntimeError(answer["error"])
    return answer
gitgud_core.get_json = respond
gitgud.main()
"""
SPOILERS = ("1975E", "Chain Queries", "data structures", "2100", "1975D", "Paint the Tree", "1817C", "Similar Polynomials")


def timeless(answer):
    """A digest without what changes from one second to the next."""
    return json.loads(json.dumps({**answer, "freshness": None}), object_hook=lambda o: {k: v for k, v in o.items() if k != "elapsed_open_seconds"})


class ReviewCase(McpCase):
    """The practice of test_digest: a finished mashup with B still open, whose problems are 1975D and 1975E, a newer
    one that wasn't started, and an active problem. The config asks for every spoiler, which MCP must not follow."""

    def setUp(self):
        super().setUp()
        seed = test_digest.DigestTests()
        seed.setUp()
        try:
            shutil.copytree(seed.root / "cache", self.cache, dirs_exist_ok=True)
            shutil.copytree(seed.root / "data", self.data, dirs_exist_ok=True)
        finally:
            seed.doCleanups()
        self.now, self.done, self.newer = seed.now, seed.m_fin_id, seed.m_gen_id
        self.config.write_text("--handle Tester\n--show-details --show-topics\n", encoding="utf-8")
        patcher = patch.dict(os.environ, self.env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def use(self, name, **arguments):
        return gitgud_mcp.TOOLS[name][0](**arguments)

    def fails(self, kind, name, **arguments):
        with self.assertRaises(gitgud_mcp.ToolFailure) as failure:
            self.use(name, **arguments)
        self.assertEqual(failure.exception.kind, kind, failure.exception)
        return str(failure.exception)

    def cli(self, *args, payload=None):
        """The normal CLI in a process of its own."""
        done = subprocess.run([sys.executable, gitgud.__file__, *args, "--format", "json"], env=self.env, capture_output=True,
                              text=True, input=json.dumps(payload) if payload else "")
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def review(self, key="review-1", **fields):
        return {"scope": {"kind": "mashup", "mashup_id": self.done}, "summary": f"Summary of {key}", "idempotency_key": key, **fields}

    def objective(self, key="objective-1", **fields):
        return {"title": f"Title of {key}", "intervention": "Test every greedy on n <= 5", "idempotency_key": key, **fields}

    def hint(self, key="hint-1", **fields):
        return {"level": 2, "category": "proof", "text": f"Text of {key}", "idempotency_key": key, **fields}

    def saved(self, kind="reviews"):
        return json.loads((self.data / "coaching.json").read_text(encoding="utf-8"))["handles"]["tester"][kind]

    def hints(self):
        return json.loads((self.data / "hints.json").read_text(encoding="utf-8"))["handles"]["tester"]

    def files(self):
        return {str(p): p.read_bytes() for root in (self.data, self.cache) for p in root.rglob("*") if p.is_file()}

    def answer_from(self, **answers):
        """Let refreshes reach a Codeforces of fixtures."""
        path, script = self.home / "answers.json", self.home / "fake_cli.py"
        path.write_text(json.dumps({"user.status": [], "contest.list": [], **answers}), encoding="utf-8")
        script.write_text(FAKE_CLI.format(repo=str(SERVER.parent), answers=str(path)), encoding="utf-8")
        os.environ.update(GITGUD_CF_KEY="key-for-mock-api", GITGUD_CF_SECRET="not-a-real-secret")
        for patcher in (patch.object(gitgud_mcp, "CLI", (sys.executable, str(script))), patch.object(gitgud_core, "API_REQUEST_INTERVAL_SECONDS", 0)):
            patcher.start()
            self.addCleanup(patcher.stop)
        catalog = json.loads((self.cache / "catalog_cache.json").read_text(encoding="utf-8"))
        training.save_json(self.cache / "catalog_cache.json", {**catalog, "updated_at": int(time.time())})


class ReviewTests(ReviewCase):
    def test_the_digest_is_the_clis_without_coaching_or_spoilers(self):
        (self.data / "coaching.json").write_text("corrupt", encoding="utf-8")  # not even read
        self.config.write_text("--handle Tester\n", encoding="utf-8")
        by_cli = self.cli("digest", "--mashup", "latest-finished", "--no-coaching")
        self.config.write_text("--handle Tester\n--show-details --show-topics\n", encoding="utf-8")
        before = self.files()
        by_mcp = self.use("gitgud_digest")
        self.assertEqual(self.files(), before)
        self.assertEqual({**by_mcp, "freshness": None}, {**by_cli, "freshness": None})
        self.assertEqual((by_mcp["mashup"]["local_id"], by_mcp["coaching"]), (self.done, None))
        self.assertEqual(by_mcp["mashups"]["pointers"], {"latest_generated": self.newer, "latest_started": self.done,
                                                         "latest_finished": self.done, "currently_upsolving": [self.done]})
        self.assertTrue(by_mcp["freshness"]["stale_warnings"])
        self.assertIn("no problem 'Q'", self.fails("not_available_locally", "gitgud_digest", letter="Q"))
        self.assertIn("coaching.json", self.fails("storage", "gitgud_digest", include_coaching=True))

    def test_nothing_names_an_open_letters_original_problem(self):
        code = self.home / "1975E.cpp"
        code.write_text("int main() {}\n", encoding="utf-8")
        self.cli("code", "link", str(code), "--mashup", self.done, "--problem", "B")
        self.cli("code", "snapshot", "--mashup", self.done, "--problem", "B")
        training.save_json(self.cache / "statements" / f"mashup_{self.done}_B.json", {
            "version": 1, "key": f"mashup_{self.done}_B", "title": "Chain Queries", "statement_markdown": "Given a tree.",
            "source_url": "https://codeforces.com/contest/1975/problem/E", "samples": [], "captured_at": self.now})
        added = self.use("gitgud_coach_review_add", **self.review(
            summary="Skipped 1975E, Chain Queries.", facts=[{"text": "No attempt on CF1975E"}],
            refs=[{"kind": "problem", "id": "1975E", "label": "Chain Queries"}]))
        hinted = self.use("gitgud_hint_record", **self.hint(text="1975E, Chain Queries: root the path", mashup_id=self.done, letter="B"))
        about = {"relevant_refs": [{"kind": "mashup", "id": self.done}]}
        proposed = self.use("gitgud_objective_propose", **self.objective(title="Chain Queries again", evidence=["1975E stayed open"], **about))
        objective = proposed["objective"]["id"]
        self.cli("coach", "objective", "update", objective, "--status", "active", "--agree")
        evaluated = self.use("gitgud_objective_evaluate", objective_id=objective, verdict="mixed", summary="Still avoids 1975E",
                             facts=[{"text": "Chain Queries: no attempt"}], mashup_refs=[self.done], idempotency_key="e")
        shown = [hinted, proposed, evaluated, self.use("gitgud_coach_history", objective_id=objective), added, self.use("gitgud_digest", include_statement=True, include_code=True, include_coaching=True),
                 self.use("gitgud_digest", mashup=self.newer), self.use("gitgud_refresh"), self.use("gitgud_coach_summary"),
                 self.use("gitgud_coach_history", mashup_id=self.done), self.use("gitgud_coach_history", review_id=added["review"]["id"]),
                 self.fails("not_available_locally", "gitgud_digest", letter="Z")]
        for answer in shown:
            # Random IDs, hashes and times can contain a rating by chance.
            words = re.sub(r"_[0-9a-f]{12}\b|\b[0-9a-f]{64}\b|\b[0-9]{10}\b", "", json.dumps(answer))
            for spoiler in SPOILERS:
                self.assertNotIn(spoiler, words)
        letter = shown[5]["mashup"]["problems"]["B"]
        self.assertEqual(letter["statement"]["statement_markdown"], "Given a tree.")
        self.assertEqual((letter["code"]["current"]["file"], letter["code"]["current"]["text"]), ("B.cpp", "int main() {}\n"))
        self.assertIs(letter["code"]["snapshots"][0]["submission_content_verified"], False)

    def test_missing_statements_and_stale_code_are_reported(self):
        code = self.home / "sol.cpp"
        code.write_text("// something newer\n", encoding="utf-8")
        self.cli("code", "link", str(code), "--mashup", self.done, "--problem", "A")
        found = self.use("gitgud_digest", letter="A", include_statement=True, include_code=True)
        self.assertIsNone(found["mashup"]["problems"]["A"]["statement"])
        self.assertIn("statement:A", [u["component"] for u in found["freshness"]["unavailable"]])
        current = found["mashup"]["problems"]["A"]["code"]["current"]
        self.assertIs(current["submission_content_verified"], False)
        self.assertTrue(any("modified after this attempt" in w for w in current["warnings"]))

    def test_only_a_refresh_imports_from_the_statement_inbox(self):
        inbox = self.home / "inbox"
        inbox.mkdir()
        (inbox / "gitgud-statement-x.json").write_text(json.dumps(test_receiver.capture("B", "gym", 555001)), encoding="utf-8")
        self.config.write_text(f"--handle Tester --statement-inbox {inbox}\n", encoding="utf-8")
        before = self.files()
        self.assertIsNone(self.use("gitgud_digest", include_statement=True)["mashup"]["problems"]["B"]["statement"])
        self.assertEqual(self.files(), before)
        self.use("gitgud_refresh")
        self.assertIn("print $2n$", self.use("gitgud_digest", include_statement=True)["mashup"]["problems"]["B"]["statement"]["statement_markdown"])

    # --- refresh ---

    def native(self):
        """What the Gym says about the finished mashup: A accepted in the contest, B only after it."""
        start = self.now - 2 * 86400 + 100
        party = {"participantType": "VIRTUAL", "members": [{"handle": "tester"}], "startTimeSeconds": start}
        problems = [{"contestId": 555001, "index": letter, "name": name, "type": "PROGRAMMING"}
                    for letter, name in (("A", "Paint the Tree"), ("B", "Chain Queries"))]
        contest = {"id": 555001, "name": f"gitgud {self.done}", "durationSeconds": 6300, "phase": "FINISHED", "type": "ICPC",
                   "startTimeSeconds": start - 1000}
        result = [{"points": 1, "rejectedAttemptCount": 0, "bestSubmissionTimeSeconds": 1200, "type": "FINAL"},
                  {"points": 0, "rejectedAttemptCount": 0, "type": "FINAL"}]
        accepted = [{"id": n, "contestId": 555001, "problem": p, "author": {**party, "participantType": mode}, "verdict": "OK",
                     "creationTimeSeconds": start + at, "relativeTimeSeconds": at}
                    for n, p, mode, at in ((61, problems[1], "PRACTICE", 9000), (60, problems[0], "VIRTUAL", 1200))]
        return {"gym contest.standings": {"contest": contest, "problems": problems, "rows": [
                    {"party": party, "rank": 1, "points": 1, "penalty": 20, "problemResults": result}]},
                "gym contest.status": accepted, "contest.standings": {"error": "no"}, "contest.ratingChanges": {"error": "no"}}

    def test_refresh_syncs_without_touching_the_practice_or_the_timed_result(self):
        solved = {"id": 999, "contestId": 1817, "creationTimeSeconds": self.now - 10, "verdict": "OK", "passedTestCount": 20,
                  "problem": {"contestId": 1817, "index": "C", "name": "Similar Polynomials", "type": "PROGRAMMING"},
                  "author": {"participantType": "PRACTICE", "members": [{"handle": "tester"}]}}
        self.answer_from(**{**self.native(), "user.status": [solved]})
        found = self.use("gitgud_refresh")
        self.assertEqual((found["refreshed"], found["contest_synced"], found["freshness"]["mode"]), (True, True, "refreshed"))
        self.assertEqual((found["mashup"]["local_id"], found["mashup"]["contest_id"]), (self.done, 555001))
        self.assertEqual((found["mashup"]["solved_count"], found["mashup"]["score"], found["mashup"]["upsolved_letters"]), (1, 1, ["B"]))
        self.assertNotIn("problems", found["mashup"])
        # The newer mashup was tried first, since it might have been the latest finished one.
        self.assertEqual([u["component"] for u in found["freshness"]["unavailable"] if u["component"].startswith("mashup_sync")],
                         [f"mashup_sync:{self.newer}"])
        problems = self.use("gitgud_digest", mashup=found["mashup"]["local_id"])["mashup"]["problems"]
        self.assertEqual([problems[letter]["solved_in_contest"] for letter in "AB"], [True, False])
        user = json.loads((self.cache / "solved_cache.json").read_text(encoding="utf-8"))["tester"]
        self.assertIn("999", user["training"]["submissions"])
        self.assertEqual((user["active"]["index"], user["training"]["sessions"][0]["status"], user["suggestions"]), ("C", "active", []))

    def test_a_mashup_that_cannot_sync_is_said_even_if_the_rest_did(self):
        self.answer_from(**{**self.native(), "gym contest.standings": {"error": "https://x/api/y?apiKey=k&apiSig=s"}})
        found = self.use("gitgud_refresh", mashup=self.done, benchmark=False)
        self.assertEqual((found["refreshed"], found["contest_synced"]), (True, False))
        self.assertIn("showing the results saved", found["freshness"]["unavailable"][0]["reason"])
        self.assertNotIn("apiSig", json.dumps(found))

    def test_a_failed_refresh_gives_the_reason_and_the_age_of_what_is_saved(self):
        before = self.files()
        found = self.use("gitgud_refresh")
        self.assertEqual((found["refreshed"], found["contest_synced"], found["mashup"]["local_id"]), (False, False, self.done))
        self.assertIn("codeforces.com", found["reason"])
        self.assertNotIn("handle=", found["reason"])
        self.assertEqual(found["freshness"]["mode"], "cached")
        self.assertEqual(found["freshness"]["mashup_synced_at"], self.now - 2 * 86400 + 7000)
        self.assertEqual(self.files(), before)
        self.assertIn("no mashup", self.fails("codeforces", "gitgud_refresh", mashup="gym:77"))

    def test_refreshes_keep_the_interval_between_requests(self):
        with patch.object(gitgud_mcp, "_last_network_use", None), patch.object(gitgud_mcp.time, "sleep") as sleep:
            with gitgud_mcp.paced():
                sleep.assert_not_called()
            with gitgud_mcp.paced():
                pass
        self.assertAlmostEqual(sleep.call_args.args[0], gitgud_core.API_REQUEST_INTERVAL_SECONDS, delta=.5)

    # --- other practice than mashups ---

    def test_every_scope_is_the_clis_from_saved_data(self):
        self.cli("coach", "review", "add", "--json-stdin", payload=self.review(scope={"kind": "general"}, summary="DIAGNOSIS"))
        before = self.files()
        for arguments, options in (({"current": True}, ["--current"]), ({"problem": "1817C"}, ["--problem", "1817C"]),
                                   ({"session_id": "sess_active_001"}, ["--session", "sess_active_001"]), ({"vc": "1975"}, ["--vc", "1975"]),
                                   ({"live": "latest"}, ["--live", "1975"]), ({"days": 0}, ["--days", "0"]), ({"days": 30}, ["--days", "30"])):
            with self.subTest(arguments):
                found = self.use("gitgud_digest", **arguments)
                same = self.cli("digest", *options, "--no-coaching", "--no-show-details", "--no-show-topics")
                self.assertEqual(timeless(found), timeless(same))
                self.assertIsNone(found["coaching"])
                for spoiler in ("2400", "combinatorics", "1234", "data structures", "DIAGNOSIS"):
                    self.assertNotIn(spoiler, json.dumps(found))
        self.assertEqual(self.files(), before)
        self.assertIn("DIAGNOSIS", json.dumps(self.use("gitgud_digest", days=30, include_coaching=True)))
        for wrong in ({"vc": "1975", "live": "1975"}, {"current": True, "days": 0}, {"problem": "1817C", "letter": "B"}):
            self.fails("invalid_input", "gitgud_digest", **wrong)
        self.fails("not_available_locally", "gitgud_digest", vc="9999")
        self.fails("not_available_locally", "gitgud_digest", session_id="nothing_like_it")

    def virtual(self):
        start = self.now - 3 * 86400
        contest = {"id": 1975, "name": "Codeforces Round 947 (Div. 1 + Div. 2)", "type": "CF", "phase": "FINISHED",
                   "startTimeSeconds": self.now - 20 * 86400, "durationSeconds": 7200}
        problem = {"contestId": 1975, "index": "D", "name": "Paint the Tree", "type": "PROGRAMMING", "points": 1500}
        return {"user.rating": [], "contest.standings": {"contest": contest, "problems": [problem], "rows": []}, "contest.ratingChanges": [],
                "user.status": [{"id": 70, "contestId": 1975, "problem": problem, "verdict": "OK", "creationTimeSeconds": start + 900,
                                 "relativeTimeSeconds": 900, "author": {"participantType": "VIRTUAL", "members": [{"handle": "tester"}],
                                                                        "startTimeSeconds": start}}]}

    def test_a_virtual_contest_is_refreshed_and_its_review_found(self):
        self.answer_from(**self.virtual())
        found = self.use("gitgud_refresh", vc="latest")
        self.assertEqual((found["refreshed"], found["contest_synced"], found["virtual_contest"]["contest_id"]), (True, True, 1975))
        self.assertEqual(found["virtual_contest"]["started_at"], self.now - 3 * 86400)
        self.assertNotIn("problems", found["virtual_contest"])
        self.use("gitgud_coach_review_add", **self.review(scope={"kind": "vc", "contest_id": "1975"}, summary="About the VC", interpretations=[
            {"text": "x", "tags": ["pace"], "supporting_refs": [{"kind": "vc", "id": "1975"}]}]))
        related = self.use("gitgud_digest", vc="1975", include_coaching=True)["coaching"]["related_reviews"]
        self.assertEqual([r["summary"] for r in related], ["About the VC"])
        self.assertEqual(self.use("gitgud_digest", live="1975", include_coaching=True)["coaching"]["related_reviews"], [])
        self.assertEqual(self.use("gitgud_coach_summary")["recurring_patterns"][0]["events"], 1)
        self.assertEqual(self.use("gitgud_coach_history")["reviews"][0]["summary"], "About the VC")

    def test_the_notes_on_a_contest_come_with_its_digest(self):
        start = self.now - 3 * 86400
        context = {"id": "a" * 32, "kind": "virtual", "contest_id": 1975, "started_at": start - 120, "finished_at": None, "notes": [
            {"at": start - 60, "index": "D", "text": "Read it first", "confidence": None},
            {"at": start + 300, "index": "D", "text": "root it, then *greedy* | 1975D", "confidence": 85, "correct": True},
            {"at": start + 2000, "index": "E", "text": "no idea", "confidence": 0},
            {"at": start + 7300, "index": "E", "text": "it was HLD", "confidence": None}]}
        round_start = self.now - 100 * 86400
        live = {**context, "id": "b" * 32, "kind": "live", "contest_id": 1817, "started_at": round_start - 60,
                "notes": [{"at": round_start + 60, "index": "A", "text": "never submitted", "confidence": 5}]}
        played = self.now - 2 * 86400 + 100
        training.save_json(self.data / "notes.json", {"tester": {"contests": [context, live], "mashups": {self.done: [
            {"at": played + 60, "letter": "B", "text": "hld?", "confidence": 60, "correct": False}]}}})
        self.answer_from(**self.virtual())
        synced = self.use("gitgud_refresh", vc="1975")
        self.assertTrue(synced["contest_synced"])
        self.assertEqual(synced["virtual_contest"]["note_timing"], {"source": "official", "started_at": start})
        self.assertNotIn("greedy", json.dumps(synced), "a refresh leaves the evidence to the digest")
        before = self.files()
        found = self.use("gitgud_digest", vc="1975")
        self.assertEqual(timeless(found), timeless(self.cli("digest", "--vc", "1975", "--no-coaching", "--no-show-details", "--no-show-topics")))
        contest = found["virtual_contest"]
        self.assertEqual([(e["elapsed_seconds"], e["index"], e.get("text", e.get("verdict")), e.get("confidence"), e.get("correct")) for e in contest["contest_timeline"]],
                         [(-60, "D", "Read it first", None, None), (300, "D", "root it, then *greedy* | 1975D", 85, True),
                          (900, "D", "AC", None, None), (2000, "E", "no idea", 0, None)])
        self.assertEqual([(e["since_end_seconds"], e["text"]) for e in contest["upsolve_timeline"]], [(100, "it was HLD")])
        self.assertEqual({where: [(b["graded"], b["ungraded"]) for b in buckets] for where, buckets in self.use("gitgud_digest", days=3650)["contest_calibration"].items()},
                         {"virtual": [(0, 1), (0, 0), (1, 0), (0, 0)], "live": [(0, 1), (0, 0), (0, 0), (0, 0)], "mashup": [(0, 0), (1, 0), (0, 0), (0, 0)]})
        self.assertEqual(self.use("gitgud_digest", mashup=self.done, letter="B")["mashup"]["contest_timeline"],
                         [{"at": played + 60, "elapsed_seconds": 60, "letter": "B", "type": "note", "number": 1, "text": "hld?", "confidence": 60, "correct": False}])
        for spoiler in ("1975E", "Chain Queries", "data structures", "2100", "1900", "1234", self.done):
            self.assertNotIn(spoiler, json.dumps(contest))
        unsynced = self.use("gitgud_refresh", live="1817")
        self.assertEqual((unsynced["refreshed"], unsynced["contest_synced"]), (True, False))
        saved = self.use("gitgud_digest", live="1817")
        self.assertEqual([(e["elapsed_seconds"], e["text"], e["confidence"]) for e in saved["live_contest"]["contest_timeline"]], [(60, "never submitted", 5)])
        self.assertIsNone(saved["live_contest"]["score"])
        self.assertEqual({k: v for k, v in self.files().items() if "/data/" in k}, {k: v for k, v in before.items() if "/data/" in k})

    def test_a_contest_that_did_not_sync_says_so(self):
        self.answer_from(**{**self.virtual(), "contest.standings": {"error": "https://x/api/y?apiKey=k&apiSig=s"}})
        found = self.use("gitgud_refresh", vc="1975")
        self.assertEqual((found["refreshed"], found["contest_synced"]), (True, False))
        self.assertIn("showing the saved report", found["freshness"]["unavailable"][0]["reason"])
        self.assertNotIn("apiSig", json.dumps(found))
        self.assertIn("No solo live contests", self.fails("not_available_locally", "gitgud_refresh", live="1817"))
        self.fails("invalid_input", "gitgud_refresh", vc="1975", practice=True)

    def test_a_practice_refresh_only_syncs_submissions(self):
        self.answer_from(**self.virtual())
        reports = json.loads((self.cache / "solved_cache.json").read_text(encoding="utf-8"))["tester"]["training"]["virtual_reports"]
        found = self.use("gitgud_refresh", practice=True)
        self.assertEqual((found["refreshed"], found["active_problem"]["session_id"], found["mashups"]["latest_finished"]),
                         (True, "sess_active_001", self.done))
        training_ = json.loads((self.cache / "solved_cache.json").read_text(encoding="utf-8"))["tester"]["training"]
        self.assertIn("70", training_["submissions"])
        self.assertEqual((training_["virtual_reports"], training_["sessions"][0]["status"]), (reports, "active"))

    # --- hints ---

    def test_a_hint_counts_once_and_the_same_as_the_clis(self):
        sent = self.hint(session_id="sess_active_001", source={"agent": "chatgpt"})
        first, again = (self.use("gitgud_hint_record", **sent) for _ in range(2))
        self.assertEqual((first["duplicate"], again["duplicate"], again["hint"]["id"]), (False, True, first["hint"]["id"]))
        (saved,) = self.hints()["hints"]
        self.assertEqual((saved["level"], saved["category"], saved["phase"], saved["phase_inferred"], saved["source"], saved["target"]["session_id"]),
                         (2, "proof", "solving", True, {"agent": "chatgpt"}, "sess_active_001"))
        listed = self.cli("hint", "list")
        self.assertEqual([h["id"] for h in listed["hints"]], [first["hint"]["id"]])
        # By its code, the problem is the same session; and the timeline shows the help either way.
        self.use("gitgud_hint_record", **self.hint("hint-2", problem="1817c", phase="post_solve"))
        self.assertEqual([(h["target"]["session_id"], h["phase"], h["phase_inferred"]) for h in self.hints()["hints"][1:]],
                         [("sess_active_001", "post_solve", False)])
        self.assertIn("Text of hint-2", json.dumps(self.use("gitgud_digest", current=True)))

    def test_a_hint_on_a_letter_is_an_upsolves_after_the_contest(self):
        self.use("gitgud_hint_record", **self.hint(mashup_id=self.done, letter="b"))
        (saved,) = self.hints()["hints"]
        self.assertEqual((saved["target"], saved["phase"]), ({"kind": "mashup", "mashup_id": self.done, "letter": "B"}, "upsolve"))
        self.assertIn("Text of hint-1", json.dumps(self.use("gitgud_digest", letter="B")))

    def test_a_hint_needs_a_target_that_exists(self):
        for wrong in ({}, {"letter": "B"}, {"mashup_id": self.done}, {"problem": "1817C", "letter": "B"},
                      {"problem": "1817C", "session_id": "sess_active_001"}):
            self.fails("invalid_input", "gitgud_hint_record", **self.hint(**wrong))
        for missing in ({"mashup_id": self.done, "letter": "Q"}, {"mashup_id": "3" * 16, "letter": "A"}, {"session_id": "nothing_like_it"}):
            self.fails("not_available_locally", "gitgud_hint_record", **self.hint(**missing))
        self.assertFalse((self.data / "hints.json").exists())
        (self.data / "hints.json").write_text("corrupt", encoding="utf-8")
        self.assertIn("hint records", self.fails("storage", "gitgud_hint_record", **self.hint(problem="1817C")))
        self.assertEqual((self.data / "hints.json").read_text(encoding="utf-8"), "corrupt")

    # --- objectives ---

    def test_an_objective_lives_across_clients_and_only_the_user_activates_it(self):
        sent = self.objective(success_criteria="No WA", baseline="3 WAs", horizon={"kind": "mashups", "target_count": 2})
        first, again = (self.use("gitgud_objective_propose", **sent) for _ in range(2))
        self.assertEqual((first["duplicate"], again["duplicate"], first["objective"]["status"]), (False, True, "proposed"))
        objective = first["objective"]["id"]
        self.assertEqual([o["id"] for o in self.use("gitgud_coach_summary")["proposed_objectives"]], [objective])
        evaluation = {"objective_id": objective, "verdict": "no_change", "summary": "Same as before", "idempotency_key": "e-1"}
        self.assertIn("user has to agree", self.fails("invalid_input", "gitgud_objective_evaluate", **evaluation))
        self.cli("coach", "objective", "update", objective, "--status", "active", "--agree")
        saved, retry = (self.use("gitgud_objective_evaluate", **evaluation, session_refs=["sess_active_001"]) for _ in range(2))
        self.assertEqual((saved["duplicate"], retry["duplicate"], retry["evaluation"]), (False, True, saved["evaluation"]))
        shown = self.use("gitgud_coach_history", objective_id=objective)["objective"]
        self.assertEqual((shown["status"], len(shown["evaluations"]), shown["progress"]["target"]), ("active", 1, {"count": 0, "of": 2}))
        self.cli("coach", "objective", "update", objective, "--status", "abandoned", "--conclusion", "Try another way")
        self.assertNotIn("closed_objectives", self.use("gitgud_coach_summary"))
        (closed,) = self.use("gitgud_coach_summary", closed_objectives=True)["closed_objectives"]
        self.assertEqual((closed["id"], closed["status"], closed["conclusion"]), (objective, "abandoned", "Try another way"))
        self.assertEqual([h["to"] for h in self.saved("objectives")[0]["status_history"]], ["proposed", "active", "abandoned"])
        self.fails("not_available_locally", "gitgud_objective_evaluate", **{**evaluation, "objective_id": "obj_000000000000"})

    def test_an_mcp_evaluation_never_changes_the_status_or_the_conclusion(self):
        objective = self.use("gitgud_objective_propose", **self.objective())["objective"]["id"]
        self.cli("coach", "objective", "update", objective, "--status", "active", "--agree")

        def lifecycle():
            (saved,) = self.saved("objectives")
            return {k: v for k, v in saved.items() if k not in ("evaluations", "updated_at")}

        def achieved(key):
            before, known = lifecycle(), len(self.saved("objectives")[0]["evaluations"])
            self.use("gitgud_objective_evaluate", objective_id=objective, verdict="achieved", summary="Two clean mashups",
                     follow_up="Close it as completed", idempotency_key=key)
            self.assertEqual(lifecycle(), before)
            self.assertEqual(len(self.saved("objectives")[0]["evaluations"]), known + 1)
            newest = self.saved("objectives")[0]["evaluations"][-1]
            self.assertEqual((newest["verdict"], newest["follow_up"]), ("achieved", "Close it as completed"))

        achieved("while-active")
        self.assertEqual((lifecycle()["status"], lifecycle()["conclusion"]), ("active", None))
        # The CLI still closes one with its evaluation, and a later one over MCP leaves that alone.
        self.cli("coach", "objective", "evaluate", objective, "--json-stdin", payload={
            "verdict": "achieved", "summary": "Done", "new_status": "completed", "conclusion": "It is a habit now"})
        achieved("while-completed")
        self.assertEqual((lifecycle()["status"], lifecycle()["conclusion"]), ("completed", "It is a habit now"))

    def test_the_server_refuses_lifecycle_fields_even_past_the_schema(self):
        objective = self.use("gitgud_objective_propose", **self.objective())["objective"]["id"]
        self.cli("coach", "objective", "update", objective, "--status", "active", "--agree")
        before = self.files()
        for field, value in (("new_status", "completed"), ("new_status", "active"), ("new_status", None), ("status", "abandoned"),
                             ("conclusion", "Over"), ("conclusion", None), ("agreed_by_user", True)):
            with self.subTest(field, value=value):
                self.assertIn("follow_up", self.fails("invalid_input", "gitgud_objective_evaluate", objective_id=objective, verdict="achieved",
                                                      summary="x", idempotency_key="e", **{field: value}))
                self.fails("invalid_input", "gitgud_objective_propose", **self.objective("objective-2", **{field: value}))
        self.assertEqual(self.files(), before)

    # --- saving ---

    def test_a_saved_review_is_found_exactly_once_by_a_new_cli_process(self):
        sent = self.review(
            facts=[{"text": "A at 20:00, first try", "evidence": "timeline"}],
            interpretations=[{"text": "Starts well", "kind": "strength", "confidence": "low", "tags": ["opening"],
                              "supporting_refs": [{"kind": "mashup", "id": self.done}]}],
            recommendations=["Keep it"], source={"agent": "chatgpt", "model": "m"}, analysis_markdown="Wait: \\(n\\le 5\\) — ok")
        first, again = (self.use("gitgud_coach_review_add", **sent) for _ in range(2))
        self.assertEqual((first["duplicate"], again["duplicate"]), (False, True))
        self.assertEqual(first["review"], again["review"])
        (found,) = self.cli("coach", "history", "--mashup", self.done)["reviews"]
        self.assertEqual({k: v for k, v in found.items() if k != "revised_by"}, self.saved()[0])
        self.assertEqual((found["id"], found["source"], found["analysis_markdown"], found["facts"], found["recommendations"]),
                         (first["review"]["id"], sent["source"], sent["analysis_markdown"], sent["facts"], ["Keep it"]))
        fixed = self.use("gitgud_coach_review_add", **self.review("review-2", revises=found["id"], interpretations=[
            {"text": "Not only the start", "hypothesis": f"{found['id']}#1", "status": "outdated"}]))
        newest, older = self.use("gitgud_coach_history", mashup_id=self.done)["reviews"]
        self.assertEqual((newest["id"], older["revised_by"]), (fixed["review"]["id"], [fixed["review"]["id"]]))
        self.assertEqual(self.use("gitgud_coach_history", mashup_id=self.done, limit=1)["more"], True)
        self.assertEqual(self.use("gitgud_coach_history", review_id=found["id"])["review"]["id"], found["id"])
        self.assertIn("rev_000000000000", self.fails("not_available_locally", "gitgud_coach_review_add",
                                                     **self.review("review-3", revises="rev_000000000000")))
        self.assertEqual(len(self.saved()), 2)

    def test_a_review_is_never_filed_under_the_gym_id(self):
        gym = {"kind": "mashup", "id": "555001"}
        for wrong in ({"scope": {"kind": "mashup"}}, {"refs": [gym]}, {"interpretations": [{"text": "x", "contradicting_refs": [gym]}]}):
            self.assertRegex(self.fails("invalid_input", "gitgud_coach_review_add", **self.review(**wrong)), "local ID|scope.mashup_id")
        self.fails("invalid_input", "gitgud_objective_propose", **self.objective(relevant_refs=[gym]))
        for kind in ("session", "problem", "vc", "live"):
            self.assertIn("is missing", self.fails("invalid_input", "gitgud_coach_review_add", **self.review(scope={"kind": kind})))
        self.assertFalse((self.data / "coaching.json").exists())
        self.fails("invalid_input", "gitgud_coach_history", mashup_id=self.done, review_id="rev_000000000000")

    @unittest.skipIf(os.geteuid() == 0, "root ignores permissions")
    def test_storage_that_cannot_be_used_is_an_error_and_never_replaced(self):
        self.data.chmod(0o500)
        self.addCleanup(self.data.chmod, 0o700)
        self.assertIn("Permission denied", self.fails("storage", "gitgud_coach_review_add", **self.review()))
        self.data.chmod(0o700)
        (self.data / "coaching.json").write_text("corrupt", encoding="utf-8")
        for name, arguments in (("gitgud_coach_review_add", self.review()), ("gitgud_coach_summary", {}),
                                ("gitgud_coach_history", {"mashup_id": self.done}), ("gitgud_objective_propose", self.objective())):
            self.assertIn("can't read your coaching data", self.fails("storage", name, **arguments))
        self.assertEqual((self.data / "coaching.json").read_text(encoding="utf-8"), "corrupt")

    def test_writers_in_both_front_ends_lose_nothing(self):
        def write(n):
            if n % 2:
                return self.use("gitgud_coach_review_add", **self.review(f"key-{n // 4}-mcp"))
            return self.cli("coach", "review", "add", "--json-stdin", payload=self.review(f"key-{n // 4}-cli"))
        with ThreadPoolExecutor(8) as pool:
            answers = list(pool.map(write, range(16)))
        self.assertEqual(sorted(r["idempotency_key"] for r in self.saved()), sorted(f"key-{n}-{by}" for n in range(4) for by in ("cli", "mcp")))
        self.assertEqual(sum(not a["duplicate"] for a in answers), 8)

    def test_a_timeout_says_that_the_review_may_be_saved(self):
        slow = (sys.executable, "-c", "import time; time.sleep(30)")
        with patch.object(gitgud_mcp, "CLI", slow), patch.object(gitgud_mcp.run_gitgud, "__kwdefaults__", {"payload": None, "timeout": .2}):
            self.assertIn("may or may not be saved", self.fails("timeout", "gitgud_coach_review_add", **self.review()))
            self.assertIn("gitgud_digest", self.fails("timeout", "gitgud_hint_record", **self.hint(problem="1817C")))
            self.assertNotIn("saved", self.fails("timeout", "gitgud_coach_summary"))

    def test_a_broken_config_or_a_crash_is_reported_without_its_text(self):
        self.config.write_text("--handle Tester --no-such-option s3cret\n", encoding="utf-8")
        self.assertNotIn("s3cret", self.fails("setup", "gitgud_digest"))
        with patch.object(gitgud_mcp, "CLI", (sys.executable, "-c", "raise KeyError('s3cret')")):
            self.assertNotIn("s3cret", self.fails("internal", "gitgud_digest"))


class SchemaTests(unittest.TestCase):
    def test_schemas_are_small_closed_and_written_out(self):
        def objects(schema):
            if isinstance(schema, dict):
                yield from [schema] if schema.get("type") == "object" else []
                for value in schema.values():
                    yield from objects(value)
        for name, (_, description, schema, _) in {**gitgud_mcp.TOOLS, **gitgud_mcp.DIAGNOSTICS}.items():
            with self.subTest(name):
                self.assertLess(len(json.dumps(schema)), 5000)
                self.assertLess(len(description), 500)
                self.assertNotIn("$ref", json.dumps(schema))
                self.assertTrue(all(found["additionalProperties"] is False for found in objects(schema)))
        self.assertEqual({name for name, tool in gitgud_mcp.TOOLS.items() if not tool[3]["read_only_hint"]},
                         {"gitgud_refresh", "gitgud_coach_review_add", "gitgud_hint_record", "gitgud_objective_propose", "gitgud_objective_evaluate"})

    def test_no_schema_lets_an_agent_agree_for_the_user(self):
        """An agent's word isn't the user's agreement, so there is nothing to pass it in."""
        schemas = json.dumps([tool[2] for tool in gitgud_mcp.TOOLS.values()])
        for word in ("agree", '"active"', "independent", "confirm"):
            self.assertNotIn(word, schemas)
        for schema in (gitgud_mcp.OBJECTIVE, gitgud_mcp.EVALUATION):
            self.assertFalse({"status", "new_status", "conclusion"} & set(schema["properties"]))
        self.assertIn("achieved", gitgud_mcp.EVALUATION["properties"]["verdict"]["enum"])

    def test_the_skill_names_only_tools_that_exist(self):
        named = {found for path in (SERVER.parent / "skills" / "gitgud").rglob("*.md")
                 for found in re.findall(r"`(gitgud_\w+)`", path.read_text(encoding="utf-8"))}
        self.assertEqual(named, set(gitgud_mcp.TOOLS))

    def test_error_text_loses_queries_and_length(self):
        self.assertEqual(gitgud_mcp.scrub("no: https://x/api/user.status?apiKey=k&apiSig=s (Caused by y?)"),
                         "no: https://x/api/user.status (Caused by y?)")
        self.assertEqual(len(gitgud_mcp.scrub("x" * 5000)), gitgud_mcp.MAX_ERROR_CHARS)


@unittest.skipUnless(HAS_SDK, "needs requirements-mcp.txt")
class StdioTests(ReviewCase):
    def talk(self, *args, calls=(), server=SERVER):
        """(tools by name, results of the calls: a name or (name, arguments)) over a real stdio connection, started
        from an unrelated folder. A function among the calls runs between them."""
        from mcp import Client, StdioServerParameters

        async def session():
            process = StdioServerParameters(command=sys.executable, args=[str(server), *args], env=self.env,
                                            cwd=self.home / "elsewhere")
            async with Client(process) as client:
                tools = {tool.name: tool for tool in (await client.list_tools()).tools}
                return tools, [c() if callable(c) else await client.call_tool(*(c if isinstance(c, tuple) else (c, {}))) for c in calls]
        return asyncio.run(asyncio.wait_for(session(), 60))

    def test_probes_are_not_offered_by_default(self):
        tools, (ping,) = self.talk(calls=["gitgud_ping"])
        self.assertEqual(list(tools), list(gitgud_mcp.TOOLS))
        self.assertTrue(tools["gitgud_ping"].annotations.read_only_hint)
        self.assertFalse(ping.is_error)
        self.assertEqual(json.loads(ping.content[0].text), json.loads(self.run_server("--info").stdout))

    def test_a_whole_review_over_stdio_survives_a_lost_response_and_a_restart(self):
        _, answers = self.talk(calls=["gitgud_refresh", ("gitgud_digest", {"mashup": self.done, "letter": "b"}), "gitgud_coach_summary",
                                      ("gitgud_coach_history", {"mashup_id": self.done})])
        self.assertEqual([a.is_error for a in answers], [False] * 4)
        self.assertEqual(json.loads(answers[3].content[0].text)["reviews"], [])
        # The client goes away right after asking to save: nobody reads the answer.
        self.raw({"id": 2, "method": "tools/call", "params": {"name": "gitgud_coach_review_add", "arguments": self.review()}}, read=1)
        _, (history, retry) = self.talk(calls=[("gitgud_coach_history", {"mashup_id": self.done}), ("gitgud_coach_review_add", self.review())])
        (saved,) = json.loads(history.content[0].text)["reviews"]
        self.assertEqual({"id": saved["id"], "duplicate": True},
                         {"id": json.loads(retry.content[0].text)["review"]["id"], "duplicate": json.loads(retry.content[0].text)["duplicate"]})
        self.assertEqual([r["id"] for r in self.cli("coach", "history", "--mashup", self.done)["reviews"]], [saved["id"]])

    def test_a_server_older_than_the_source_only_reads_until_a_restart(self):
        source, before = self.copy_source(), self.files()

        def update():
            with open(source / "gitgud_coach.py", "a", encoding="utf-8") as module:
                module.write("# a newer version\n")
        evaluation = {"objective_id": "obj_000000000000", "verdict": "mixed", "summary": "x", "idempotency_key": "e"}
        writes = {"gitgud_refresh": {}, "gitgud_coach_review_add": self.review(), "gitgud_hint_record": self.hint(problem="1817C"),
                  "gitgud_objective_propose": self.objective(), "gitgud_objective_evaluate": evaluation}
        self.assertEqual(set(writes), {name for name, tool in gitgud_mcp.TOOLS.items() if not tool[3]["read_only_hint"]})
        # A field that only the newer version might know is a reason to restart, too, not a mistake of the caller.
        refused = [*writes.items(), ("gitgud_coach_review_add", {**self.review(), "new_field": 1})]
        reads = ["gitgud_digest", "gitgud_coach_summary", "gitgud_coach_history", "gitgud_test_write", "gitgud_test_network"]
        _, answers = self.talk("--diagnostics", calls=["gitgud_ping", update, "gitgud_ping", *reads, *refused], server=source / SERVER.name)
        current, stale = (json.loads(answers[n].content[0].text) for n in (0, 2))
        self.assertEqual((current["build"], current["disk_build"], current["restart_required"]), (gitgud_mcp.BUILD, gitgud_mcp.BUILD, False))
        self.assertEqual((stale["build"], stale["restart_required"]), (gitgud_mcp.BUILD, True))
        self.assertNotEqual(stale["disk_build"], stale["build"])
        self.assertEqual([a.is_error for a in answers[3:]], [False] * len(reads) + [True] * len(refused))
        for (name, _), answer in zip(refused, answers[3 + len(reads):]):
            with self.subTest(name):
                failure = json.loads(answer.content[0].text)
                self.assertEqual(failure["error"], "restart_required")
                self.assertIn("restart the client", failure["message"])
        self.assertEqual(self.files(), before)
        _, answers = self.talk(calls=["gitgud_ping", "gitgud_refresh", ("gitgud_coach_review_add", self.review())], server=source / SERVER.name)
        self.assertEqual([a.is_error for a in answers], [False] * 3)
        fresh, _, added = (json.loads(a.content[0].text) for a in answers)
        self.assertEqual((fresh["build"], fresh["restart_required"], added["duplicate"]), (stale["disk_build"], False, False))
        self.assertEqual([r["id"] for r in self.saved()], [added["review"]["id"]])

    def test_an_outdated_server_runs_no_command_to_write(self):
        with patch.object(gitgud_mcp, "source_build", return_value="newer"), patch.object(gitgud_mcp, "run_gitgud", return_value={}) as run:
            for name, (_, _, _, effects) in gitgud_mcp.TOOLS.items():
                if not effects["read_only_hint"]:
                    answer, failed = gitgud_mcp.call(gitgud_mcp.TOOLS, name, {})
                    self.assertEqual((name, failed, answer["error"]), (name, True, "restart_required"))
            run.assert_not_called()
            self.assertEqual(gitgud_mcp.call(gitgud_mcp.TOOLS, "gitgud_digest", {}), ({}, False))
            run.assert_called_once()

    def test_arguments_outside_the_schema_never_reach_gitgud(self):
        review = self.review()
        wrong = [("gitgud_digest", {"show_details": True}), ("gitgud_digest", {"mashup": "--show-details"}),
                 ("gitgud_digest", {"mashup": "latest-finished\n"}), ("gitgud_digest", {"letter": "1975E"}),
                 ("gitgud_refresh", {"handle": "other"}), ("gitgud_coach_history", {"mashup_id": "555001"}),
                 ("gitgud_coach_review_add", {**review, "scope": {"kind": "mashup", "mashup_id": self.done + "\n"}}),
                 ("gitgud_coach_history", {"mashup_id": self.done, "limit": 0}), ("gitgud_coach_history", {"review_id": "obj_000000000000"}),
                 ("gitgud_coach_review_add", {k: v for k, v in review.items() if k != "idempotency_key"}),
                 ("gitgud_coach_review_add", {**review, "agreed_by_user": True}),
                 ("gitgud_coach_review_add", {**review, "scope": {**review["scope"], "rating": 2100}}),
                 ("gitgud_coach_review_add", {**review, "interpretations": [{"text": "x", "confidence": "certain"}]}),
                 ("gitgud_digest", {"vc": "--show-details"}), ("gitgud_digest", {"problem": "https://codeforces.com/contest/1817/problem/C"}),
                 ("gitgud_digest", {"session_id": "../../etc"}), ("gitgud_refresh", {"live": 1975}),
                 ("gitgud_hint_record", self.hint(problem="1817C", level=6)), ("gitgud_hint_record", self.hint(problem="1817C", elapsed_seconds=5)),
                 ("gitgud_hint_record", {k: v for k, v in self.hint(problem="1817C").items() if k != "level"}),
                 ("gitgud_objective_propose", self.objective(status="active", agreed_by_user=True)),
                 ("gitgud_objective_propose", self.objective(agreed_by_user=True)),
                 *(("gitgud_objective_evaluate", {"objective_id": "obj_000000000000", "verdict": "achieved", "summary": "x",
                                                  "idempotency_key": "e", **extra})
                   for extra in ({"new_status": "active"}, {"new_status": "completed"}, {"conclusion": "Over"})), "gitgud_shell"]
        _, answers = self.talk(calls=wrong)
        for sent, answer in zip(wrong, answers):
            with self.subTest(sent):
                self.assertTrue(answer.is_error)
                self.assertEqual(json.loads(answer.content[0].text)["error"], "invalid_input")
        self.assertFalse((self.data / "coaching.json").exists() or (self.data / "hints.json").exists())

    def test_diagnostics_adds_the_probes_with_their_effects_marked(self):
        before = self.files()
        tools, (written, reached) = self.talk("--diagnostics", calls=["gitgud_test_write", "gitgud_test_network"])
        self.assertEqual(set(tools), {*gitgud_mcp.TOOLS, "gitgud_test_write", "gitgud_test_network"})
        self.assertFalse(tools["gitgud_test_write"].annotations.read_only_hint)
        self.assertTrue(tools["gitgud_test_network"].annotations.open_world_hint)
        self.assertTrue(all(root["ok"] for root in json.loads(written.content[0].text).values()))
        self.assertEqual(json.loads(reached.content[0].text), {"ok": False, "failure": "ProxyError"})
        self.assertEqual(self.files(), before)

    def test_stdout_carries_only_the_protocol(self):
        """With a broken config, which makes argparse complain."""
        self.config.write_text("--no-such-option s3cret\n", encoding="utf-8")
        (first, second), rest, errors = self.raw({"id": 2, "method": "tools/call", "params": {"name": "gitgud_ping", "arguments": {}}})
        self.assertEqual(first["result"]["protocolVersion"], "2025-06-18")
        self.assertIsNone(json.loads(second["result"]["content"][0]["text"])["handle"])
        self.assertEqual(rest, "")
        self.assertNotIn("s3cret", errors)


if __name__ == "__main__":
    unittest.main()
