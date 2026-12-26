"""Problem statements and solution files, kept locally so an agent never has to be handed them.

Statements are captured from the page the user is viewing (userscripts/gitgud-statement.user.js
sends it to gitgud_receiver.py, copies it to the clipboard or downloads a JSON file) and cached in `statements/`: gitgud never guesses
a statement from a problem's ID or title, and says plainly when it has none. A blind mashup's
statement is looked up under its Gym or mashup letter only, never under the original problem, so
reading it can't reveal what the problem was before the user has solved it.

Solution files are linked by the user (`gitgud code link`), found by exact name in a configured
directory, or (for the active problem) taken from a configured default file. Snapshots copy the file
into content-addressed storage at moments that matter, so that later edits can't change what was
discussed. A snapshot only claims to belong to a submission when the user gives its ID
(`submission_association`: "explicit", else "unverified"). Only small, text, non-secret files are
read, and nothing outside the linked file or the configured directory is ever opened.
"""

import json
import os
import re
import tempfile
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from gitgud_hints import parse_target, target_key
from gitgud_render import code, fields, heading, items, para, table, title
from gitgud_training import (GitgudError, NotFoundError, ValidationError, date_label, file_lock, save_json,
                             update_json_file)

STATEMENT_FORMAT = 1
CODE_FORMAT = 1
MAX_CAPTURE_BYTES = 512 * 1024
PAGE_KIND = "gitgud-statements"      # the captures of a page that shows every problem of a contest
MAX_PAGE_BYTES = 4 * 1024 * 1024
MAX_PAGE_CAPTURES = 60
MAX_CODE_BYTES = 256 * 1024
CODE_LABELS = re.compile(r"[a-z0-9_-]{1,30}")
SOURCE_EXTENSIONS = (".cpp", ".cc", ".cxx", ".c", ".py", ".rs", ".java", ".go", ".kt", ".cs", ".js", ".ts", ".hs", ".ml")
SECRET_NAME = re.compile(r"(^\.env|secret|token|passw|credential|id_rsa|id_ed25519|\.pem$|\.key$|\.p12$|^codeforces\.json$)",
                         re.IGNORECASE)
SECRET_DIRS = {".ssh", ".gnupg", ".aws"}
WARNING_LIMIT = 20


# --- Statements -------------------------------------------------------------------

def problem_key(contest_id, index):
    return f"cf_{contest_id}_{index}"


def gym_key(contest_id, letter):
    return f"gym_{contest_id}_{letter.upper()}"


def mashup_key(mashup_id, letter):
    return f"mashup_{mashup_id}_{letter.upper()}"


def statement_path(cache_dir, key):
    if not re.fullmatch(r"[A-Za-z0-9_]+", key):
        raise ValidationError(f"invalid statement key {key!r}")
    return Path(cache_dir) / "statements" / f"{key}.json"


def text_of(value, name, limit=200000):
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > limit:
        raise ValidationError(f"{name!r} of the capture must be text (at most {limit} characters)")
    return value


def parse_capture(raw):
    """A validated statement capture from the userscript: text or an already parsed object."""
    if isinstance(raw, (str, bytes)):
        if len(raw) > MAX_CAPTURE_BYTES:
            raise ValidationError("the statement capture is too large")
        try:
            raw = json.loads(raw)
        except ValueError as error:
            raise ValidationError(f"the statement capture isn't JSON ({error})") from error
    if not isinstance(raw, dict) or raw.get("v") != STATEMENT_FORMAT or raw.get("kind") != "gitgud-statement":
        raise ValidationError("not a gitgud statement capture (expected kind gitgud-statement, v 1)")
    target = raw.get("target")
    if target is not None and not (isinstance(target, dict) and target.get("kind") in ("problem", "gym")
                                   and type(target.get("contestId")) is int and isinstance(target.get("index"), str)
                                   and re.fullmatch(r"[A-Z][0-9]*", target["index"])):
        raise ValidationError("the capture's target is malformed")
    samples = raw.get("samples", [])
    if not isinstance(samples, list) or not all(isinstance(s, dict) and isinstance(s.get("input", ""), str)
                                                and isinstance(s.get("output", ""), str) for s in samples):
        raise ValidationError("the capture's samples are malformed")
    warnings = raw.get("warnings", [])
    if not isinstance(warnings, list) or not all(isinstance(w, str) for w in warnings):
        raise ValidationError("the capture's warnings are malformed")
    flags = raw.get("flags") if isinstance(raw.get("flags"), dict) else {}
    url = raw.get("source_url")
    captured = raw.get("captured_at")
    return {"target": target, "title": text_of(raw.get("title"), "title", 500),
            "time_limit": text_of(raw.get("time_limit"), "time_limit", 100),
            "memory_limit": text_of(raw.get("memory_limit"), "memory_limit", 100),
            "statement_markdown": text_of(raw.get("statement_markdown"), "statement_markdown"),
            "input_spec": text_of(raw.get("input_spec"), "input_spec"), "output_spec": text_of(raw.get("output_spec"), "output_spec"),
            "notes_section": text_of(raw.get("notes_section"), "notes_section"),
            "samples": [{"input": s.get("input", ""), "output": s.get("output", "")} for s in samples][:50],
            "warnings": warnings[:WARNING_LIMIT],
            "flags": {"has_images": flags.get("has_images") is True,
                      "image_urls": [u for u in flags.get("image_urls", []) if isinstance(u, str)][:50],
                      "is_interactive": flags.get("is_interactive") is True, "incomplete": flags.get("incomplete") is True},
            "source_url": url if isinstance(url, str) and url.startswith("https://codeforces.com/") else None,
            "captured_at": captured if type(captured) is int else None}


def captures_in(raw):
    """The captures (not validated yet) in what the userscript made: one, or those of a page with all problems."""
    if isinstance(raw, (str, bytes)):
        if len(raw) > MAX_PAGE_BYTES:
            raise ValidationError("the statement capture is too large")
        try:
            raw = json.loads(raw)
        except ValueError as error:
            raise ValidationError(f"the statement capture isn't JSON ({error})") from error
    if not isinstance(raw, dict) or raw.get("kind") != PAGE_KIND:
        return [raw]
    captures = raw.get("captures")
    if raw.get("v") != STATEMENT_FORMAT or not isinstance(captures, list) or len(captures) > MAX_PAGE_CAPTURES:
        raise ValidationError(f"not a gitgud page of statements (expected v {STATEMENT_FORMAT}, at most {MAX_PAGE_CAPTURES} captures)")
    return captures


def capture_key(capture):
    target = capture["target"]
    if target is None:
        raise ValidationError("the capture has no target; say where it belongs with --problem or --mashup ID --letter L")
    return (problem_key if target["kind"] == "problem" else gym_key)(target["contestId"], target["index"])


def save_statement(cache_dir, key, capture, method, now, keep_newer=False):
    """Store a capture under `key`. Returns (record, status, reason): "saved"; "unchanged" when the cache
    already holds the same text, so importing the same download twice does nothing; or "skipped" with the
    reason, when the saved statement is better: it is complete and this one isn't, or (`keep_newer`, for
    downloads imported in bulk) it was captured later. An empty capture is refused."""
    if not capture["statement_markdown"].strip():
        raise ValidationError("the statement is empty, so nothing was saved")
    path = statement_path(cache_dir, key)
    with file_lock(path):
        old = load_statement(cache_dir, key)
        if old and all(old.get(f) == capture[f] for f in ("statement_markdown", "input_spec", "output_spec", "samples")):
            return old, "unchanged", None
        captured_at = capture["captured_at"] or now
        if old and capture["flags"]["incomplete"] and not old["flags"]["incomplete"]:
            return old, "skipped", "the saved statement is complete and this capture isn't"
        if old and keep_newer and captured_at < old["captured_at"]:
            return old, "skipped", "a newer capture is already saved"
        record = {"version": STATEMENT_FORMAT, "key": key, "target_kind": key.split("_")[0], "saved_at": now,
                  "capture_method": method, **{k: v for k, v in capture.items() if k != "target"},
                  "captured_at": captured_at}
        save_json(path, record)
        return record, "saved", None


def load_statement(cache_dir, key):
    """The cached statement, or None (missing or unreadable: the cache is disposable)."""
    try:
        with open(statement_path(cache_dir, key), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("version") == STATEMENT_FORMAT else None


def list_statements(cache_dir, hidden=lambda key: False):
    """What is cached, without the titles of the keys that are `hidden` (blind mashup letters)."""
    found = []
    for path in sorted((Path(cache_dir) / "statements").glob("*.json")):
        record = load_statement(cache_dir, path.stem)
        if record:
            found.append({"key": record["key"], "target_kind": record["target_kind"],
                          "title": None if hidden(record["key"]) else record["title"],
                          "captured_at": record["captured_at"], "warnings": len(record["warnings"]),
                          "incomplete": record["flags"]["incomplete"]})
    return found


def save_captures(cache_dir, captures, method, now, captured_at=None, source=None):
    """Store several captures, each where its own target says. A bad one is reported and never keeps the others from
    being saved. Returns {"saved": [keys], "unchanged": [keys], "skipped": [{"key", "reason"}],
    "invalid": [{"file", "reason"}]}, with `source` (a file name) or the position as "file"."""
    result = {"saved": [], "unchanged": [], "skipped": [], "invalid": []}
    for position, raw in enumerate(captures, 1):
        try:
            capture = parse_capture(raw)
            key = capture_key(capture)
            capture["captured_at"] = capture["captured_at"] or captured_at
            _, status, reason = save_statement(cache_dir, key, capture, method, now, keep_newer=True)
            result[status].append({"key": key, "reason": reason} if reason else key)
        except (OSError, GitgudError) as error:
            result["invalid"].append({"file": source or f"statement {position}", "reason": str(error)})
    return result


def ingest_inbox(cache_dir, inbox, now):
    """Import the `gitgud-statement*.json` files the userscript downloaded into `inbox`. Files stay
    where they are (an import twice is a no-op); a bad file is reported, never fatal. The browser names
    a second download of a page "... (1).json", which sorts first: what counts is when each was captured.
    Returns {"saved": [keys], "unchanged": [keys], "skipped": [{"key", "reason"}],
    "invalid": [{"file", "reason"}]}."""
    result = {"saved": [], "unchanged": [], "skipped": [], "invalid": []}
    directory = Path(inbox).expanduser()
    if not directory.is_dir():
        raise NotFoundError(f"the statement inbox {directory} doesn't exist")
    for path in sorted(directory.glob("gitgud-statement*.json")):
        try:
            if path.stat().st_size > MAX_PAGE_BYTES:
                raise ValidationError("too large")
            found = save_captures(cache_dir, captures_in(path.read_text(encoding="utf-8")), "file", now,
                                  int(path.stat().st_mtime), path.name)
            for name in result:
                result[name] += found[name]
        except (OSError, GitgudError, UnicodeDecodeError) as error:
            result["invalid"].append({"file": path.name, "reason": str(error)})
    return result


def statement_for_problem(cache_dir, contest_id, index):
    return load_statement(cache_dir, problem_key(contest_id, index))


def statement_for_mashup(cache_dir, mashup_id, letter, gym_id=None, original=None):
    """A mashup letter's statement: saved for the letter, or captured in its Gym. The original
    problem's own statement is used only when `original` is given (the user asked for details)."""
    keys = [mashup_key(mashup_id, letter)] + ([gym_key(gym_id, letter)] if gym_id else [])
    if original:
        keys.append(problem_key(original["contestId"], original["index"]))
    return next((s for s in map(lambda k: load_statement(cache_dir, k), keys) if s), None)


def public_statement(record, blind=False, show_details=False):
    """A statement for output. A blind letter's title would name the original problem: left out
    unless details were asked for."""
    result = {k: v for k, v in record.items() if k not in ("version",)}
    if blind and not show_details:
        result.pop("title", None)
        result.pop("source_url", None)
    return result


def statement_document(record):
    return [title(f"Statement {record['key']}" + (f" \u00b7 {record['title']}" if record.get("title") else "")),
            *statement_blocks(record)]


def statement_blocks(record, level=3):
    """Everything captured of a statement, for `gitgud statement show` and inside a digest."""
    doc = [fields([("Limits", f"{record['time_limit']} \u00b7 {record['memory_limit']}"),
                   ("Captured", date_label(record["captured_at"]) + f" ({record['capture_method']})")])]
    doc += [para("Warning: " + warning, style="warn") for warning in record["warnings"]]
    for name, field in (("Statement", "statement_markdown"), ("Input", "input_spec"), ("Output", "output_spec")):
        if record[field]:
            doc += [heading(name, level), para(*record[field].split("\n"))]
    for number, sample in enumerate(record["samples"], 1):
        doc += [heading(f"Example {number}: input", level), code(sample["input"]),
                heading(f"Example {number}: output", level), code(sample["output"])]
    if record["notes_section"]:
        doc += [heading("Note", level), para(*record["notes_section"].split("\n"))]
    return doc


def statements_document(listing):
    doc = [title(f"Cached statements: {len(listing)}")]
    return doc + ([table([("Key", "<"), ("Title", "<"), ("Captured", "<"), ("Warnings", ">")],
                         [[s["key"], s["title"] if s["title"] is not None else "hidden", date_label(s["captured_at"]), str(s["warnings"])] for s in listing])]
                  if listing else [para("None. Capture one with the userscript, then `gitgud statement import`.")])


# --- Source files ---------------------------------------------------------------------

def check_source(path, protected=()):
    """The resolved path of a file that is safe to read: a small text file, not a credential and not
    one of gitgud's own. Raises ValidationError / NotFoundError otherwise."""
    path = Path(path).expanduser()
    try:
        resolved = path.resolve(strict=True)
    except OSError as error:
        raise NotFoundError(f"no such file: {path}") from error
    if not resolved.is_file():
        raise ValidationError(f"{path} isn't a file")
    if SECRET_NAME.search(resolved.name) or SECRET_DIRS & set(resolved.parts):
        raise ValidationError(f"{path} looks like a credential file, and gitgud won't read it")
    for directory in protected:
        if directory and Path(directory).resolve() in (resolved, *resolved.parents):
            raise ValidationError(f"{path} is inside gitgud's own data or settings, which aren't solution files")
    size = resolved.stat().st_size
    if size > MAX_CODE_BYTES:
        raise ValidationError(f"{path} is {size} bytes; gitgud only reads files up to {MAX_CODE_BYTES}")
    return resolved


def read_source(path, protected=()):
    """(resolved path, bytes) of a safe source file."""
    resolved = check_source(path, protected)
    data = resolved.read_bytes()
    if b"\0" in data:
        raise ValidationError(f"{path} is a binary file")
    return resolved, data


def code_path(data_dir):
    return Path(data_dir) / "code.json"


def load_code_store(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {"version": CODE_FORMAT, "handles": {}}
    except (OSError, ValueError) as error:
        raise GitgudError(f"can't read your code records in {path} ({error}); "
                          "fix or move that file (gitgud won't overwrite it)") from error
    if not isinstance(data, dict) or data.get("version") != CODE_FORMAT or not isinstance(data.get("handles"), dict):
        raise GitgudError(f"{path} isn't code data this gitgud understands; fix or move that file")
    return data


def mine(store, handle):
    record = store["handles"].setdefault(handle.lower(), {})
    record.setdefault("links", {})
    record.setdefault("snapshots", [])
    return record


def target_id(target):
    return "|".join(str(part) for part in target_key(target))


def link_code(data_dir, handle, target, file_path, now, protected=()):
    """Associate a file with a target (a session, a mashup letter or a problem). Returns the link."""
    target = parse_target(target)
    resolved, _ = read_source(file_path, protected)

    def mutate(store):
        link = {"target": target, "path": str(resolved), "linked_at": now}
        mine(store, handle)["links"][target_id(target)] = link
        return link

    return update_json_file(code_path(data_dir), load_code_store, mutate)


def snapshot_code(data_dir, handle, target, file_path, now, label="discussion", phase="solving", trigger="manual",
                  submission_id=None, protected=()):
    """Copy the file as it is now. Returns (snapshot, duplicate): the same content, label and submission
    for the same target as the latest snapshot is not saved again."""
    target = parse_target(target)
    if not CODE_LABELS.fullmatch(label or ""):
        raise ValidationError("a snapshot label is short lowercase text, like current, discussion, rejected or accepted")
    if submission_id is not None and (type(submission_id) is not int or submission_id < 1):
        raise ValidationError("the submission ID must be a positive whole number")
    resolved, data = read_source(file_path, protected)
    digest = sha256(data).hexdigest()
    blobs = Path(data_dir) / "code_snapshots"
    blob = blobs / f"{digest}.src"
    if not blob.exists():
        blobs.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=blobs, prefix=".", delete=False) as output:
            output.write(data)
        os.replace(output.name, blob)

    def mutate(store):
        record = mine(store, handle)
        last = next((s for s in reversed(record["snapshots"]) if target_id(s["target"]) == target_id(target)
                     and s["label"] == label), None)
        if last and last["sha256"] == digest and last.get("submission_id") == submission_id:
            return last, True
        snapshot = {"id": "snap_" + uuid4().hex[:12], "created_at": now, "target": target, "sha256": digest,
                    "label": label, "phase": phase, "trigger": trigger, "file_name": resolved.name,
                    "file_path": str(resolved), "size_bytes": len(data), "line_count": data.count(b"\n") + (not data.endswith(b"\n")),
                    "submission_id": submission_id,
                    "submission_association": "user_claimed_unverified" if submission_id else "unassociated",
                    "submission_content_verified": False}
        record["snapshots"].append(snapshot)
        return snapshot, False

    return update_json_file(code_path(data_dir), load_code_store, mutate)


def maybe_auto_snapshot(data_dir, handle, target, trigger, phase, now, code_file=None, protected=(), belongs=None,
                        opened_at=None, closed_at=None):
    """When a note, a hint or `done` happens on a target whose file the user linked (or, for an
    active problem without an explicit link, the configured default `--code-file` on `done`/`give-up`/`hint`),
    keep what the file says now if it changed since the last snapshot. Nothing is kept when the file may
    hold another problem's solution by now (another_problem): a snapshot is permanent. A file that is this
    problem's but was edited after the AC is kept as a post-solve version. Never raises."""
    try:
        parsed = parse_target(target)
        belongs = belongs or same_target(parsed)
        record = mine(load_code_store(code_path(data_dir)), handle)
        link = find_link(data_dir, handle, parsed, belongs)
        path = link["path"] if link else (code_file if trigger in ("done", "give-up", "hint") and code_file else None)
        if not path:
            return
        resolved, data = read_source(path, protected)
        mtime = int(resolved.stat().st_mtime)
        if another_problem(record, resolved, sha256(data).hexdigest(), mtime, belongs, default=not link,
                           opened_at=opened_at, closed_at=closed_at):
            return
        if closed_at is not None and mtime > closed_at and phase == "solving":
            phase = "post_solve"
        snapshot_code(data_dir, handle, parsed, path, now, "current", phase, trigger, protected=protected)
    except (GitgudError, OSError):
        pass


def same_target(target):
    tid = target_id(target)
    return lambda other: target_id(other) == tid


def problem_targets(problem, session_ids, identify):
    """Which code targets are about a problem: the given sessions on it and the problem itself (either
    division's code). Solutions are linked to the session while practicing, so looking a problem up by
    its code has to find those too."""
    identity = identify(problem)
    return lambda target: (target["session_id"] in session_ids if target["kind"] == "session"
                           else target["kind"] == "problem" and identify(target["problem"]) == identity)


def find_link(data_dir, handle, target, belongs=None):
    """The file linked last among the targets that `belongs` accepts (by default just `target`)."""
    belongs = belongs or same_target(parse_target(target))
    links = [link for link in mine(load_code_store(code_path(data_dir)), handle)["links"].values()
             if belongs(link["target"])]
    return max(links, key=lambda link: link["linked_at"], default=None)


def resolve_code(data_dir, handle, target, code_dir=None, code_file=None, stems=(), default_ok=False, belongs=None):
    """Where the current implementation is: {"path", "source"} or {"path": None, "reason"}.

    In order: the file the user linked; a file named exactly like one of `stems` ("1817C") in the
    configured code directory (a stem may have a subdirectory: "1a2b/B"); for the active problem
    (`default_ok`), the configured default file. Nothing else is looked at, so no unrelated file is read."""
    link = find_link(data_dir, handle, target, belongs)
    if link:
        return {"path": link["path"], "source": "linked"}
    if code_dir:
        base = Path(code_dir).expanduser()
        for stem in stems:
            for extension in SOURCE_EXTENSIONS:
                candidate = base / (stem + extension)
                if candidate.is_file():
                    return {"path": str(candidate), "source": "code_dir"}
    if default_ok and code_file:
        return {"path": str(Path(code_file).expanduser()), "source": "configured_default_file"}
    return {"path": None, "reason": "no file linked for this target (gitgud code link FILE), none named like it in the "
                                     "code directory, and no default file applies"}


def snapshot_text(data_dir, digest):
    try:
        return (Path(data_dir) / "code_snapshots" / f"{digest}.src").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def is_shared_file(store_record, resolved_path, belongs, code_file=None):
    """True when `resolved_path` is reused across problems (configured --code-file, linked to
    another target, or snapshotted for another target)."""
    resolved_str = str(resolved_path)
    if code_file:
        try:
            if str(Path(code_file).expanduser().resolve()) == resolved_str:
                return True
        except OSError:
            pass
    return any(not belongs(target) for _, target in file_events(store_record, resolved_str))


def file_events(store_record, path):
    """(when, target) of every link and snapshot of one file."""
    return ([(link["linked_at"], link["target"]) for link in store_record["links"].values() if link["path"] == path]
            + [(s["created_at"], s["target"]) for s in store_record["snapshots"] if s.get("file_path") == path])


def another_problem(store_record, path, digest, mtime, belongs, default=False, opened_at=None, closed_at=None,
                    code_file=None):
    """Why the file may hold another problem's solution by now, or None. The one check behind showing a
    file's current text and snapshotting it automatically, so that neither attributes B's code to A.

    A file with a single problem is trusted. A reused one (sol.cpp) belongs to whatever it was last linked
    to or snapshotted for, unless it still says what this target's own snapshot says. `default` is the
    configured --code-file, never linked: the open problem's, but only once it was edited for it."""
    events = file_events(store_record, str(path))
    if any(belongs(s["target"]) and s["sha256"] == digest for s in store_record["snapshots"]):
        return None
    own = max((at for at, target in events if belongs(target)), default=None)
    other = max((at for at, target in events if not belongs(target)), default=None)
    if not default and other is not None and (own is None or other >= own):
        return "the file was linked to or saved for another problem since"
    if default and any(not belongs(s["target"]) and s["sha256"] == digest for s in store_record["snapshots"]):
        return "the file still has another problem's solution"
    if default and opened_at is not None and mtime < opened_at:
        return "the file wasn't edited since this problem was opened"
    shared = default or is_shared_file(store_record, path, belongs, code_file)
    if shared and closed_at is not None and mtime > closed_at and (own is None or own <= closed_at):
        return "the file is reused across problems and was modified after this attempt ended"
    return None


def code_context(data_dir, handle, target, code_dir=None, code_file=None, stems=(), default_ok=False, blind=False,
                 show_details=False, protected=(), limit=5, closed_at=None, opened_at=None, belongs=None):
    """The code part of a digest: the file as it is now (with honest provenance and reuse warnings
    when a shared file like sol.cpp may now hold a different problem) and the latest snapshots, of
    `target` or of all the targets that `belongs` accepts.
    A blind mashup letter never shows file names or paths, which may carry the original problem's code."""
    target = parse_target(target)
    belongs = belongs or same_target(target)
    found = resolve_code(data_dir, handle, target, code_dir, code_file, stems, default_ok, belongs)
    hide = blind and not show_details
    store = mine(load_code_store(code_path(data_dir)), handle)
    result = {"current": None, "snapshots": [], "unavailable": found.get("reason")}
    if found["path"]:
        try:
            resolved, data = read_source(found["path"], protected)
            default = found["source"] == "configured_default_file"
            shared = default or is_shared_file(store, resolved, belongs, code_file)
            mtime = int(resolved.stat().st_mtime)
            elsewhere = another_problem(store, resolved, sha256(data).hexdigest(), mtime, belongs, default,
                                        opened_at, closed_at, code_file)
            warnings = []
            if shared:
                warnings.append("shared solution file (e.g. sol.cpp reused across problems); current contents may not "
                                "belong to this target — prefer snapshots captured during the attempt")
            if closed_at is not None and mtime > closed_at:
                warnings.append("file was modified after this attempt ended; current contents may belong to a later "
                                "edit or another problem")
            if elsewhere:
                warnings.append(f"current contents left out: {elsewhere}; if they do belong here, "
                                "link the file again with `gitgud code link FILE`")
            result["current"] = {
                "source": found["source"],
                "file": f"{target.get('letter', 'solution')}{resolved.suffix}" if hide else resolved.name,
                **({} if hide else {"path": str(resolved)}),
                "sha256": sha256(data).hexdigest(),
                "file_modified_at": mtime,
                "is_shared_file": shared,
                "may_belong_to_another_problem": elsewhere is not None,
                "submission_content_verified": False,
                "association": "local working file; not verified against any Codeforces submission",
                "warnings": warnings,
                "text": None if elsewhere else data.decode("utf-8", errors="replace"),
            }
            result["unavailable"] = None
        except (GitgudError, OSError) as error:
            # The message names the file, and a blind letter's file may be called like its original problem.
            result["unavailable"] = ("the file linked to this letter can't be read (moved, deleted, too large or not "
                                     "source text); link it again with `gitgud code link FILE`") if hide else str(error)
    for snapshot in [s for s in store["snapshots"] if belongs(s["target"])][-limit:]:
        item = public_snapshot(snapshot, hide)
        item.setdefault("submission_content_verified", False)
        item["text"] = snapshot_text(data_dir, snapshot["sha256"])
        result["snapshots"].append(item)
    return result


def public_snapshot(snapshot, hide=False):
    """A snapshot for output; `hide` leaves out the file's name and path (a blind mashup letter)."""
    if not hide:
        return dict(snapshot)
    return {**{k: v for k, v in snapshot.items() if k != "file_path"},
            "file_name": snapshot["target"].get("letter", "solution") + Path(snapshot["file_name"]).suffix}


def public_link(link, hide=False):
    """A link for output, with the same rule as public_snapshot."""
    if not hide:
        return dict(link)
    return {**{k: v for k, v in link.items() if k != "path"},
            "file": link["target"].get("letter", "solution") + Path(link["path"]).suffix}


def snapshots_document(snapshots):
    return [title(f"Code snapshots: {len(snapshots)}"), snapshots_table(snapshots) if snapshots else para("None.")]


def snapshots_table(snapshots):
    return table([("ID", "<"), ("When", "<"), ("Label", "<"), ("Phase", "<"), ("File", "<"), ("Lines", ">"),
                  ("Submission", "<")],
                 [[s["id"], date_label(s["created_at"]), s["label"], s["phase"], s["file_name"], str(s["line_count"]),
                   f"{s['submission_id']} ({s.get('submission_association', 'user_claimed_unverified')})"
                   if s["submission_id"] else "unassociated"] for s in snapshots])


def language_of(name):
    return Path(name).suffix.lstrip(".")


def snapshot_blocks(snapshot, level=3):
    """A snapshot with the code it kept."""
    claimed = f", submission {snapshot['submission_id']} (not verified)" if snapshot.get("submission_id") else ""
    text = snapshot.get("text")
    return [heading(f"Snapshot {snapshot['id']} \u00b7 {snapshot['label']} \u00b7 {date_label(snapshot['created_at'])}{claimed}", level),
            code(text, language_of(snapshot["file_name"])) if text is not None else para("The saved copy is missing.")]


def code_document(context):
    """`gitgud code show`."""
    return [title("Solution code"), *code_blocks(context)]


def code_blocks(context, level=3):
    """What code_context found, code included: the file as it is now and the snapshots that differ from it."""
    current, snapshots = context["current"], context["snapshots"]
    doc = []
    if current:
        doc.append(fields([("File", current.get("path") or current["file"]), ("Source", current["source"]),
                           ("Association", current["association"])]))
        if current["warnings"]:
            doc.append(items(current["warnings"], style="warn"))
        doc.append(code(current["text"], language_of(current["file"])) if current["text"] is not None
                   else para("Current contents left out; see the snapshots."))
    elif context.get("unavailable"):
        doc.append(para(context["unavailable"]))
    shown = {current["sha256"]} if current and current["text"] is not None else set()
    if snapshots:
        doc += [heading("Code snapshots", level), snapshots_table(snapshots)]
    for snapshot in reversed(snapshots):  # newest first; a version is printed once
        if snapshot["sha256"] not in shown:
            shown.add(snapshot["sha256"])
            doc += snapshot_blocks(snapshot, level)
    return doc


def links_document(links):
    doc = [title(f"Linked solution files: {len(links)}")]
    return doc + ([table([("Target", "<"), ("File", "<"), ("Linked", "<")],
                         [[target_id(l["target"]), l.get("path") or l["file"], date_label(l["linked_at"])] for l in links])]
                  if links else [para("None.")])
