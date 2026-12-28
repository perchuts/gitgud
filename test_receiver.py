import io
import json
import socket
import stat
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import gitgud
import gitgud_core
import gitgud_artifacts as artifacts
import gitgud_receiver as receiver
from gitgud_training import GitgudError, NotFoundError, ValidationError, save_json

KEY = "ab" * 32
SETTINGS = {"port": 24680, "key": KEY}


def capture(index="A", kind="gym", contest=104000, text="Given $n$, print $2n$.", at=1000, **fields):
    return {"v": 1, "kind": "gitgud-statement", "captured_at": at, "target": {"kind": kind, "contestId": contest, "index": index},
            "title": f"Problem {index}", "statement_markdown": text, "samples": [{"input": "1", "output": "2"}], **fields}


def page(*captures):
    return {"v": 1, "kind": "gitgud-statements", "captures": list(captures)}


class ReceiverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cache, self.config, self.units = self.root / "cache", self.root / "config" / "gitgud", self.root / "config" / "systemd" / "user"
        self.calls = []

    def request(self, payload, method="POST", path="/statements", body=None, **headers):
        body = json.dumps(payload).encode() if body is None else body
        sent = {"Host": "127.0.0.1:24680", "X-Gitgud-Key": KEY, "Content-Length": len(body), **{k.replace("_", "-"): v for k, v in headers.items()}}
        lines = [f"{method} {path} HTTP/1.1", *(f"{k}: {v}" for k, v in sent.items() if v is not None)]
        return "\r\n".join(lines).encode() + b"\r\n\r\n" + body

    def answer(self, raw):
        return receiver.answer(receiver.read_request(io.BytesIO(raw)), SETTINGS, self.cache, 2000)

    def saved(self):
        return sorted(s["key"] for s in artifacts.list_statements(self.cache))

    # --- requests ---

    def test_a_problem_or_a_whole_page_is_saved_under_each_problem(self):
        self.assertEqual(self.answer(self.request(capture("C", "problem", 1817)))[1]["saved"], 1)
        bad = {**capture("D"), "target": {"kind": "gym", "contestId": 104000, "index": "../x"}}
        status, counts = self.answer(self.request(page(capture("A"), capture("B1"), bad, capture("E", text=" "))))
        self.assertEqual((status, counts), (200, {"saved": 2, "unchanged": 0, "skipped": 0, "invalid": 2}))
        self.assertEqual(self.saved(), ["cf_1817_C", "gym_104000_A", "gym_104000_B1"])
        self.assertEqual(artifacts.statement_for_mashup(self.cache, "a" * 16, "A", gym_id=104000)["capture_method"], "receiver")

    def test_nothing_is_done_without_the_key(self):
        for name, headers in {"no key": {"X_Gitgud_Key": None}, "wrong key": {"X_Gitgud_Key": "cd" * 32}, "part of it": {"X_Gitgud_Key": KEY[:-1]},
                              "another name for this address": {"Host": "evil.example:24680"}, "no host": {"Host": None}}.items():
            with self.subTest(name):
                status, payload = self.answer(self.request(capture(), **headers))
                self.assertEqual((status, payload), (403, {"error": "forbidden"}))
        # What a browser asks first when a website wants to send the header: refused, so it never sends it.
        self.assertEqual(self.answer(self.request({}, method="OPTIONS", X_Gitgud_Key=None))[0], 403)
        self.assertEqual(self.saved(), [])

    def test_only_storing_statements_is_possible(self):
        for method, path in (("GET", "/statements"), ("POST", "/"), ("POST", "/notes"), ("DELETE", "/statements")):
            self.assertEqual(self.answer(self.request(capture(), method=method, path=path))[0], 404)
        for body in (b"", b"[", b"[]", b"{}", b"\xff\xfe", json.dumps({**page(), "captures": [capture()] * 61}).encode(),
                     json.dumps({"v": 2, "kind": "gitgud-statements", "captures": []}).encode()):
            with self.subTest(body[:20]):
                status, payload = self.answer(self.request(None, body=body))
                self.assertTrue(status == 400 or payload["invalid"] == 1, payload)
        self.assertEqual(self.saved(), [])

    def test_a_malformed_or_endless_request_is_refused(self):
        for raw in (b"", b"hello\r\n\r\n", b"POST /statements HTTP/1.1\r\n", b"POST /" + b"x" * 9000 + b" HTTP/1.1\r\n\r\n",
                    b"POST /statements HTTP/1.1\r\n" + b"A: b\r\n" * 100 + b"\r\n", self.request({}, Content_Length="-1"),
                    self.request({}, Content_Length=artifacts.MAX_PAGE_BYTES + 1), self.request({}, Transfer_Encoding="chunked")):
            with self.subTest(raw[:40]):
                self.assertEqual(self.answer(raw)[0], 400)

    # --- as systemd runs it ---

    def deliver(self, payload, **headers):
        """One connection: a process of its own whose standard input and output are the socket."""
        ours, theirs = socket.socketpair()
        with ours:
            process = subprocess.Popen([sys.executable, "-E", "-s", receiver.__file__, str(self.cache), str(self.config / "receiver.json")],
                                       stdin=theirs, stdout=theirs, stderr=subprocess.PIPE)
            theirs.close()
            ours.sendall(self.request(payload, **headers))
            answer = b"".join(iter(lambda: ours.recv(65536), b""))
            errors = process.communicate(timeout=30)[1]
        self.assertEqual((process.returncode, errors), (0, b""))
        return answer

    def test_the_page_with_all_problems_and_their_own_pages_open_at_once(self):
        save_json(self.config / "receiver.json", SETTINGS)
        letters = [capture(i) for i in "ABCDE"]
        with ThreadPoolExecutor(6) as pool:
            answers = list(pool.map(self.deliver, [page(*letters), *letters, page(*letters), *letters]))
        self.assertTrue(all(a.startswith(b"HTTP/1.1 200 OK\r\n") for a in answers))
        self.assertTrue(all(b"Access-Control" not in a for a in answers))
        counts = [json.loads(a.split(b"\r\n\r\n", 1)[1]) for a in answers]
        self.assertEqual((sum(c["saved"] for c in counts), sum(c["unchanged"] for c in counts)), (5, 15), "each is saved once")
        self.assertEqual(self.saved(), [f"gym_104000_{i}" for i in "ABCDE"])
        self.assertTrue(self.deliver(capture(), X_Gitgud_Key="no").startswith(b"HTTP/1.1 403 "))

    # --- setting it up ---

    def run_systemctl(self, *args):
        self.calls.append(args)
        return ""

    def install(self, problem=None, **options):
        return receiver.install(self.config, self.units, self.cache, run=self.run_systemctl, probe=lambda settings: problem, **options)

    def test_install_listens_on_this_computer_only_and_keeps_its_key_private(self):
        data = self.install(python="/opt/my python/100%/bin/python3")
        path = self.config / "receiver.json"
        settings = json.loads(path.read_text())
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(data["code"], f"{settings['port']}.{settings['key']}")
        listen, service = ((self.units / name).read_text() for name in ("gitgud-receiver.socket", "gitgud-receiver@.service"))
        self.assertIn(f"\nListenStream=127.0.0.1:{settings['port']}\nAccept=yes\n", listen)
        self.assertIn('ExecStart="/opt/my python/100%%/bin/python3" "-E" "-s" ', service)
        self.assertNotIn(settings["key"], listen + service)
        self.assertEqual([c[0] for c in self.calls], ["show-environment", "daemon-reload", "enable", "restart"])
        # Again (the repository moved, or the script lost its code): the script stays connected.
        self.assertEqual(self.install()["code"], data["code"])
        renewed = self.install(new_key=True)["code"]
        self.assertEqual((renewed.split(".")[0], renewed == data["code"]), (data["code"].split(".")[0], False))

    def test_status_says_what_is_wrong_but_never_the_key(self):
        def status(problem=None):
            return receiver.status(self.config, self.units, probe=lambda settings: problem)

        self.assertEqual((status()["installed"], status()["works"]), (False, False))
        key = self.install()["code"].split(".")[1]
        self.assertTrue(status()["works"])
        self.assertEqual((status("refused")["works"], status("refused")["reason"]), (False, "refused"))
        self.assertNotIn(key, json.dumps(status()))
        (self.units / "gitgud-receiver.socket").unlink()
        self.assertIn("missing gitgud-receiver.socket", status()["reason"])

    def test_uninstall_removes_only_what_install_wrote(self):
        self.install()
        artifacts.save_captures(self.cache, [capture()], "receiver", 1)
        removed = receiver.uninstall(self.config, self.units, run=self.run_systemctl)["removed"]
        self.assertEqual((len(removed), list(self.units.iterdir()), (self.config / "receiver.json").exists()), (3, [], False))
        self.assertIn(("disable", "--now", "gitgud-receiver.socket"), self.calls)
        self.assertEqual(self.saved(), ["gym_104000_A"])
        self.assertEqual(receiver.uninstall(self.config, self.units, run=self.run_systemctl)["removed"], [])

        foreign = self.units / "gitgud-receiver.socket"
        foreign.write_text("[Socket]\nListenStream=1\n")
        for change in (self.install, lambda: receiver.uninstall(self.config, self.units, run=self.run_systemctl)):
            with self.assertRaises(ValidationError):
                change()
        self.assertEqual(foreign.read_text(), "[Socket]\nListenStream=1\n")
        self.assertFalse((self.config / "receiver.json").exists())

    def test_a_setup_that_does_not_work_says_so(self):
        with self.assertRaisesRegex(GitgudError, "doesn't answer .refused"):
            self.install(problem="refused")

        def no_systemd(*args):
            raise NotFoundError("needs systemd")
        with self.assertRaises(NotFoundError):
            receiver.install(self.root / "other", self.root / "none", self.cache, run=no_systemd, probe=lambda s: None)
        self.assertFalse((self.root / "other").exists(), "nothing is written when it can't work")

    # --- the commands ---

    def cli(self, *argv, stdin=""):
        out, err, code = io.StringIO(), io.StringIO(), 0
        with patch.object(gitgud_core, "CONFIG_FILE", str(self.config / "config")), patch.object(gitgud_core, "USER_CACHE", str(self.cache / "solved_cache.json")), \
                patch.object(gitgud_core, "CATALOG_CACHE", str(self.cache / "catalog_cache.json")), patch.object(gitgud_core, "NOTES_FILE", str(self.root / "data" / "notes.json")), \
                patch.object(receiver, "systemctl", self.run_systemctl), patch.object(receiver, "check", lambda settings: None), \
                patch("sys.stdin", io.StringIO(stdin)), redirect_stdout(out), redirect_stderr(err):
            try:
                gitgud.main(list(argv))
            except SystemExit as error:
                code = error.code if isinstance(error.code, int) else 1
        return code, out.getvalue() + err.getvalue()

    def test_the_command_needs_no_handle_and_only_install_shows_the_code(self):
        self.assertIn("not installed", self.cli("receiver")[1])
        code, shown = self.cli("receiver", "install")
        key = json.loads((self.config / "receiver.json").read_text())["key"]
        self.assertEqual((code, key in shown, (self.units / "gitgud-receiver.socket").is_file()), (0, True, True))
        code, shown = self.cli("receiver", "status", "--format", "json")
        self.assertEqual((json.loads(shown)["works"], key in shown), (True, False))
        self.assertIn("was removed", self.cli("receiver", "uninstall")[1])

    def test_a_copied_or_downloaded_page_with_all_problems_is_saved_by_hand_too(self):
        text = json.dumps(page(capture("A"), capture("B")))
        code, shown = self.cli("statement", "save", "--stdin", "--handle", "tester", "--format", "json", stdin=text)
        self.assertEqual((code, json.loads(shown)["saved"]), (0, ["gym_104000_A", "gym_104000_B"]))
        self.assertEqual(self.cli("statement", "save", "--stdin", "--problem", "1817C", "--handle", "tester", stdin=text)[0], 2)
        file = self.root / "gitgud-statement-gym-104000-all.json"
        file.write_text(text)
        for source in (file, self.root):
            code, shown = self.cli("statement", "import", str(source), "--handle", "tester", "--format", "json")
            self.assertEqual((code, len(json.loads(shown)["unchanged"])), (0, 2), shown)


if __name__ == "__main__":
    unittest.main()
