"""Receive statements from the userscript, without a server that is always running.

A web page can't write to the disk silently, so userscripts/gitgud-statement.user.js sends the statement
of the page the user opened to 127.0.0.1. systemd holds that address (socket activation, one process per
connection): this file runs only while a statement arrives, reads one request from its standard input,
answers on its standard output and ends. `gitgud receiver install` sets that up once, for the user only.

What keeps it safe, and has to stay so:
- It listens on the loopback address only, and nothing is done without the secret key that the user pasted
  into the script. A website can make requests to this address, too, but it doesn't have the key, and
  gets no CORS headers, so it can't even send the header that would carry it.
- It can do one thing: store statements that pass the same validation as any import. The answer says how many,
  never what is stored. It has no access to handles, notes, results or Codeforces credentials.
- An agent reads what is stored, so whoever has the key could plant text for it: the key is only ever
  printed by `install`, for the user, and its file is private.

Setting up works on plain paths, and `run` (systemctl) and `probe` (check) are always passed in, so tests never touch
the user's services.
"""

import hmac
import http.client
import json
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import gitgud_artifacts as artifacts
from gitgud_render import Span, fields, items, para, title
from gitgud_training import GitgudError, NotFoundError, ValidationError, save_json

HOST = "127.0.0.1"
PORTS = range(20000, 32000)      # below those the system gives to outgoing connections
PATH = "/statements"
KEY_HEADER = "x-gitgud-key"
SETTINGS_FILE = "receiver.json"
UNIT = "gitgud-receiver"
MARK = "# Written by `gitgud receiver install`; `gitgud receiver uninstall` removes it."
MAX_LINE, MAX_HEADERS = 8192, 60
REQUEST_SECONDS = 10             # a connection that doesn't finish its request by then is dropped
MAX_CONNECTIONS = 16             # systemd drops what is over it: many problems opened in tabs at once (the script retries)


# --- One request -------------------------------------------------------------------

def read_request(stream):
    """(method, path, headers, body) of one HTTP request, or None if it isn't one that could be ours."""
    def line():
        text = stream.readline(MAX_LINE + 1)
        return text.decode("latin-1").rstrip("\r\n") if text.endswith(b"\n") else None

    start = line()
    parts = (start or "").split(" ")
    if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
        return None
    headers = {}
    for _ in range(MAX_HEADERS):
        text = line()
        if text is None:
            return None
        if not text:
            break
        name, _, value = text.partition(":")
        headers[name.strip().lower()] = value.strip()
    else:
        return None
    length = headers.get("content-length", "0")
    if not re.fullmatch(r"\d{1,9}", length) or int(length) > artifacts.MAX_PAGE_BYTES or "transfer-encoding" in headers:
        return None
    # Read also what will be refused: closing with unread data would drop the answer that says why.
    return parts[0], parts[1], headers, stream.read(int(length))


def answer(request, settings, cache_dir, now):
    """(status, payload) for one request. The key comes before anything the request says is looked at."""
    if request is None:
        return 400, {"error": "bad request"}
    method, path, headers, body = request
    if headers.get("host") not in (f"{HOST}:{settings['port']}", f"localhost:{settings['port']}"):
        return 403, {"error": "forbidden"}  # a website's own name that resolves to this address
    if not hmac.compare_digest(headers.get(KEY_HEADER, "").encode(), settings["key"].encode()):
        return 403, {"error": "forbidden"}
    if (method, path) != ("POST", PATH):
        return 404, {"error": "not found"}
    try:
        result = artifacts.save_captures(cache_dir, artifacts.captures_in(body), "receiver", now)
    except ValidationError as error:
        return 400, {"error": str(error)}
    return 200, {name: len(found) for name, found in result.items()}


def serve(cache_dir, settings_path, stdin, stdout, now):
    """What systemd starts for each connection: its socket is both streams."""
    status, payload = answer(read_request(stdin), load_settings(settings_path, required=True), cache_dir, now)
    body = json.dumps(payload).encode()
    reason = http.client.responses[status]
    stdout.write(f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n"
                 "X-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\n".encode() + body)
    stdout.flush()


# --- Setting it up -----------------------------------------------------------------

def load_settings(path, required=False):
    """{"port", "key"}, or None when it was never set up."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if type(data["port"]) is int and re.fullmatch(r"[0-9a-f]{64}", data["key"]):
            return data
        raise ValueError("unexpected contents")
    except FileNotFoundError:
        if not required:
            return None
        raise NotFoundError("the statement receiver isn't set up; run `gitgud receiver install`") from None
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise GitgudError(f"can't read {path} ({error}); `gitgud receiver uninstall` removes it") from error


def free_port():
    for _ in range(50):
        port = secrets.choice(PORTS)
        with socket.socket() as probe:
            try:
                probe.bind((HOST, port))
            except OSError:
                continue
            return port
    raise GitgudError("found no free local port")


def systemctl(*args):
    """Run `systemctl --user`, raising what it said when it fails."""
    if not shutil.which("systemctl"):
        raise NotFoundError("the statement receiver needs systemd (Linux). Without it, Alt+G in the browser copies a statement")
    result = subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise GitgudError(f"systemctl --user {' '.join(args)} failed: {(result.stderr or result.stdout).strip() or result.returncode}")
    return result.stdout


def quoted(argument):
    """One argument of ExecStart: systemd expands % and $ also inside quotes."""
    text = str(argument)
    if "\n" in text:
        raise ValidationError(f"can't use the path {text!r} in a service")
    for special, escaped in (("\\", "\\\\"), ('"', '\\"'), ("%", "%%"), ("$", "$$")):
        text = text.replace(special, escaped)
    return f'"{text}"'


def unit_files(settings, settings_path, cache_dir, python):
    command = " ".join(map(quoted, (python, "-E", "-s", Path(__file__).resolve(), cache_dir, settings_path)))
    return {f"{UNIT}.socket": f"""{MARK}
[Unit]
Description=gitgud statement receiver (this computer only)

[Socket]
ListenStream={HOST}:{settings['port']}
Accept=yes
MaxConnections={MAX_CONNECTIONS}

[Install]
WantedBy=sockets.target
""", f"{UNIT}@.service": f"""{MARK}
[Unit]
Description=gitgud: save one statement
CollectMode=inactive-or-failed

[Service]
ExecStart={command}
StandardInput=socket
StandardOutput=socket
StandardError=journal
RuntimeMaxSec={2 * REQUEST_SECONDS}
MemoryMax=256M
NoNewPrivileges=yes
RestrictAddressFamilies=AF_UNIX
"""}


def ours(path):
    """Whether a unit file is one that install wrote. One that isn't there is no obstacle, either."""
    try:
        return path.read_text(encoding="utf-8").startswith(MARK)
    except FileNotFoundError:
        return True
    except (OSError, UnicodeDecodeError):
        return False


def check(settings):
    """None if the receiver answers with this key, else why not. It sends a page without statements."""
    connection = http.client.HTTPConnection(HOST, settings["port"], timeout=REQUEST_SECONDS)
    try:
        connection.request("POST", PATH, json.dumps({"v": artifacts.STATEMENT_FORMAT, "kind": artifacts.PAGE_KIND, "captures": []}),
                           {"Content-Type": "application/json", KEY_HEADER: settings["key"]})
        response = connection.getresponse()
        response.read()
        return None if response.status == 200 else f"it answered {response.status}"
    except (OSError, http.client.HTTPException) as error:
        return str(error) or type(error).__name__
    finally:
        connection.close()


def install(config_dir, unit_dir, cache_dir, run, probe, new_key=False, python=sys.executable):
    """Set the receiver up, or again (the repository moved, the script lost its code). The key stays the same
    unless `new_key`, so a script that is already connected stays connected."""
    path, unit_dir = Path(config_dir) / SETTINGS_FILE, Path(unit_dir)
    run("show-environment")  # fail before writing anything when there is no user systemd to talk to
    settings = load_settings(path) or {"port": free_port(), "key": None}
    if new_key or not settings["key"]:
        settings["key"] = secrets.token_hex(32)
    files = unit_files(settings, path, cache_dir, python)
    for name in files:
        if not ours(unit_dir / name):
            raise ValidationError(f"{unit_dir / name} wasn't written by gitgud, so it stays as it is; move it away first")
    save_json(path, settings)  # atomic and private (0600)
    unit_dir.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (unit_dir / name).write_text(text, encoding="utf-8")
    run("daemon-reload")
    run("enable", f"{UNIT}.socket")
    run("restart", f"{UNIT}.socket")
    problem = probe(settings)
    if problem:
        raise GitgudError(f"the receiver is set up but doesn't answer ({problem}); see `journalctl --user -u '{UNIT}*'`, "
                          "or remove it with `gitgud receiver uninstall`")
    return {"address": f"{HOST}:{settings['port']}", "code": f"{settings['port']}.{settings['key']}"}


def status(config_dir, unit_dir, probe):
    """Never says the key: this is what an agent may run."""
    settings = load_settings(Path(config_dir) / SETTINGS_FILE)
    if settings is None:
        return {"installed": False, "works": False, "address": None, "reason": None}
    missing = [name for name in (f"{UNIT}.socket", f"{UNIT}@.service") if not (Path(unit_dir) / name).is_file()]
    reason = f"missing {', '.join(missing)}" if missing else probe(settings)
    return {"installed": True, "works": reason is None, "address": f"{HOST}:{settings['port']}", "reason": reason}


def uninstall(config_dir, unit_dir, run):
    """Stop listening and delete the service files and the key. Saved statements stay."""
    path, unit_dir = Path(config_dir) / SETTINGS_FILE, Path(unit_dir)
    files = [f for f in (unit_dir / f"{UNIT}.socket", unit_dir / f"{UNIT}@.service") if f.is_file()]
    foreign = [str(f) for f in files if not ours(f)]
    if foreign:
        raise ValidationError(f"{', '.join(foreign)} wasn't written by gitgud, so nothing was removed")
    if files:
        run("disable", "--now", f"{UNIT}.socket")
        for file in files:
            file.unlink()
        run("daemon-reload")
    removed = [str(f) for f in files] + ([str(path)] if path.is_file() else [])
    path.unlink(missing_ok=True)
    return {"removed": removed}


# --- Documents -----------------------------------------------------------------------

def install_document(data):
    return [title("Statement receiver ready"),
            para(f"It listens on {data['address']}, only for this computer, and runs only while a statement arrives."),
            para("Connect the userscript once:"),
            items(["Install or update userscripts/gitgud-statement.user.js in Tampermonkey (version 1.2.0 or newer).",
                   "Open any Codeforces problem, then the Tampermonkey menu: \"Connect to gitgud on this computer\".",
                   ["Paste this code: ", Span(data["code"], "code")]]),
            para("Keep the code to yourself: whoever has it could save fake statements here. "
                 "`gitgud receiver install --new-key` replaces it.", style="dim")]


def status_document(data):
    state = (Span("not installed (run `gitgud receiver install`)", "warn") if not data["installed"]
             else Span("works", "good") if data["works"] else Span(f"doesn't answer: {data['reason']}", "bad"))
    return [title("Statement receiver"), fields([("State", state), *([("Address", data["address"])] if data["address"] else [])])]


def uninstall_document(data):
    if not data["removed"]:
        return [para("The statement receiver wasn't installed.")]
    return [para("The statement receiver was removed. Statements already saved stay."), items(data["removed"])]


if __name__ == "__main__":
    signal.signal(signal.SIGALRM, lambda *_: sys.exit(1))
    signal.alarm(REQUEST_SECONDS)
    serve(sys.argv[1], sys.argv[2], sys.stdin.buffer, sys.stdout.buffer, int(time.time()))
