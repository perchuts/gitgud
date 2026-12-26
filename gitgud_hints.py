"""Assistance tracking: hints and other help received while solving, registered by the agent that gave them.

gitgud never generates a hint. The user asks an external agent for one; the agent reads the problem
with `gitgud digest`, answers in the conversation and registers what it gave with
`gitgud hint record`. A record keeps the *intensity* (level 1-5, from a Socratic question to the
full solution) apart from the *kind* of help (conceptual, debugging, counterexample, ...), and the
*phase* (while solving, while upsolving, or a discussion after the solve), because only help
received while solving makes a solve assisted. The records are durable (`hints.json`, versioned,
written under a lock) and never mix with the user's own conjectures: they have no part in the
confidence calibration of `gitgud notes`, and --smart ignores them (no penalty until there is
evidence for one).

Solves from before tracking began stay "unknown": a missing record can't prove that a solve was
independent, so `tracking_since` (the first record, or `gitgud hint track`) is the line between eras.
"""

import json
import secrets
import statistics

from gitgud_coach import choice, key_field, normalized, source_field, text_field
from gitgud_render import fields, heading, table, title
from gitgud_training import (GitgudError, NotFoundError, ValidationError, date_label, duration_label,
                             update_json_file)

STORE_VERSION = 1
HINT_LEVELS = {1: "Socratic question or very subtle nudge", 2: "directional hint or relevant observation",
               3: "substantial structural observation", 4: "key insight or major partial solution",
               5: "full solution or editorial-level assistance"}
HINT_CATEGORIES = ("conceptual", "debugging", "counterexample", "implementation", "proof", "editorial")
HINT_PHASES = ("solving", "upsolve", "post_solve")
HINT_EVALUATIONS = ("helpful", "unhelpful", "too_revealing")
TARGET_KINDS = ("session", "mashup", "problem")
DUPLICATE_WINDOW_SECONDS = 600  # the same help registered again within this window is a retry
HINT_MARKS = {"+": "helpful", "-": "unhelpful", "!": "too_revealing", "?": None}  # postmortem grades


def load_store(path):
    """{"version", "handles"}; empty only if the file doesn't exist. Unreadable data raises."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {"version": STORE_VERSION, "handles": {}}
    except (OSError, ValueError) as error:
        raise GitgudError(f"can't read your hint records in {path} ({error}); "
                          "fix or move that file (gitgud won't overwrite it)") from error
    if not isinstance(data, dict) or data.get("version") != STORE_VERSION or not isinstance(data.get("handles"), dict):
        raise GitgudError(f"{path} isn't hint data this gitgud understands (expected version {STORE_VERSION}); "
                          "fix or move that file (gitgud won't overwrite it)")
    return data


def mine(store, handle):
    record = store["handles"].setdefault(handle.lower(), {})
    record.setdefault("tracking_since", None)
    record.setdefault("hints", [])
    record.setdefault("confirmations", {})
    return record


def confirmation_key(target):
    return "|".join(str(part) for part in target_key(target))


def parse_target(value):
    """Where the help went: a gitgud session, a mashup letter (its original problem is never stored
    here, so a blind letter can't leak), or a problem that has no session (an upsolve)."""
    if not isinstance(value, dict):
        raise ValidationError("'target' is required: {\"kind\": \"session\", \"session_id\": ...}, "
                              "{\"kind\": \"mashup\", \"mashup_id\": ..., \"letter\": \"B\"} or "
                              "{\"kind\": \"problem\", \"problem\": {\"contestId\": 1, \"index\": \"A\"}}")
    kind = choice(value.get("kind"), TARGET_KINDS, "target.kind")
    if kind == "session" and isinstance(value.get("session_id"), str):
        target = {"kind": kind, "session_id": value["session_id"]}
        if isinstance(value.get("problem"), dict):
            target["problem"] = {k: value["problem"][k] for k in ("contestId", "index", "name") if k in value["problem"]}
        return target
    if kind == "mashup" and isinstance(value.get("mashup_id"), str) and isinstance(value.get("letter"), str):
        return {"kind": kind, "mashup_id": value["mashup_id"], "letter": value["letter"].upper()}
    problem = value.get("problem")
    if kind == "problem" and isinstance(problem, dict) and type(problem.get("contestId")) is int and problem.get("index"):
        return {"kind": kind, "problem": {k: problem[k] for k in ("contestId", "index", "name") if k in problem}}
    raise ValidationError(f"'target' is incomplete for kind {kind!r}")


def target_key(target):
    if target["kind"] == "session":
        return ("session", target["session_id"])
    if target["kind"] == "mashup":
        return ("mashup", target["mashup_id"], target["letter"])
    return ("problem", target["problem"]["contestId"], target["problem"]["index"])


def record_hint(path, handle, payload, now):
    """Register help received. Returns (hint, duplicate): the same idempotency_key, or the same
    target, level, category and text within DUPLICATE_WINDOW_SECONDS, returns the saved record."""
    if not isinstance(payload, dict):
        raise ValidationError("a hint is a JSON object")
    level = payload.get("level")
    if type(level) is not int or level not in HINT_LEVELS:
        raise ValidationError("'level' must be 1-5: " + "; ".join(f"{n} = {text}" for n, text in HINT_LEVELS.items()))
    elapsed = payload.get("elapsed_seconds")
    if elapsed is not None and (type(elapsed) is not int or elapsed < 0):
        raise ValidationError("'elapsed_seconds' must be a whole number of seconds")
    hint = {"level": level, "category": choice(payload.get("category"), HINT_CATEGORIES, "category", "conceptual"),
            "phase": choice(payload.get("phase"), HINT_PHASES, "phase", "solving"),
            "text": text_field(payload, "text", required=True, limit=10000), "target": parse_target(payload.get("target")),
            "phase_inferred": payload.get("phase_inferred") is True,
            "elapsed_seconds": elapsed, "source": source_field(payload), "idempotency_key": key_field(payload),
            "code_snapshot_id": text_field(payload, "code_snapshot_id", limit=100)}

    def mutate(store):
        record = mine(store, handle)
        for old in record["hints"]:
            same_key = hint["idempotency_key"] and old.get("idempotency_key") == hint["idempotency_key"]
            same_help = (now - old["created_at"] <= DUPLICATE_WINDOW_SECONDS
                         and target_key(old["target"]) == target_key(hint["target"])
                         and (old["level"], old["category"]) == (level, hint["category"])
                         and normalized(old["text"]) == normalized(hint["text"]))
            if same_key or same_help:
                return old, True
        if record["tracking_since"] is None:
            record["tracking_since"] = now
        if hint["phase"] == "solving":
            # Recorded solving assistance supersedes any earlier independent confirmation.
            record["confirmations"].pop(confirmation_key(hint["target"]), None)
        saved = {"id": "h_" + secrets.token_hex(6), "created_at": now, **hint, "evaluation": None,
                 "evaluation_note": None}
        record["hints"].append(saved)
        return saved, False

    return update_json_file(path, load_store, mutate)


def confirm_independent(path, handle, target, now, session=None, identify=None):
    """Explicitly confirm that a target was solved without external assistance.
    Returns (confirmation, duplicate). Refuses if solving-phase assistance is already recorded: for a
    `session`, whichever way it was targeted (see of_session), as in its assistance status."""
    target = parse_target(target)
    tkey = target_key(target)
    ckey = confirmation_key(target)

    def mutate(store):
        record = mine(store, handle)
        given = (of_session(record["hints"], session, identify) if session else
                 [h for h in record["hints"] if target_key(h["target"]) == tkey])
        if any(phase_in(h, session) == "solving" for h in given):
            raise ValidationError("can't confirm independent: solving-phase assistance is already recorded for this target")
        if record["tracking_since"] is None:
            record["tracking_since"] = now
        existing = record["confirmations"].get(ckey)
        if existing:
            return existing, True
        entry = {"target": target, "confirmed_at": now, "status": "independent"}
        record["confirmations"][ckey] = entry
        return entry, False

    return update_json_file(path, load_store, mutate)


def start_tracking(path, handle, now):
    """From now on a solve with no recorded help counts as independent. Returns the timestamp."""
    def mutate(store):
        record = mine(store, handle)
        if record["tracking_since"] is None:
            record["tracking_since"] = now
        return record["tracking_since"]

    return update_json_file(path, load_store, mutate)


def evaluate_hint(path, handle, hint_id, evaluation, note, now):
    """The user's verdict on a hint (None clears it). Returns the hint."""
    if evaluation is not None and evaluation not in HINT_EVALUATIONS:
        raise ValidationError("the evaluation must be one of " + ", ".join(HINT_EVALUATIONS))

    def mutate(store):
        for hint in mine(store, handle)["hints"]:
            if hint["id"] == hint_id:
                hint.update(evaluation=evaluation, evaluation_note=note, evaluated_at=now)
                return hint
        raise NotFoundError(f"no hint {hint_id!r} (see `gitgud hint list`)")

    return update_json_file(path, load_store, mutate)


def find_hints(store, handle, session_id=None, mashup_id=None, letter=None, phase=None, days=0, now=0):
    """Saved hints of one target, phase or period, oldest first."""
    found = []
    for hint in mine(store, handle)["hints"]:
        target = hint["target"]
        if session_id and not (target["kind"] == "session" and target["session_id"] == session_id):
            continue
        if mashup_id and not (target["kind"] == "mashup" and target["mashup_id"] == mashup_id):
            continue
        if letter and target.get("letter") != letter.upper():
            continue
        if phase and hint["phase"] != phase or days and hint["created_at"] < now - days * 86400:
            continue
        found.append(hint)
    return sorted(found, key=lambda h: (h["created_at"], h["id"]))


def for_problem(hints, problem, identify):
    """Hints given on a problem, whichever way they were targeted (a session, or the problem itself)."""
    identity = identify(problem)
    return [h for h in hints if h["target"].get("problem") and h["target"]["kind"] in ("problem", "session")
            and identify(h["target"]["problem"]) == identity]


def of_session(hints, session, identify=None):
    """Every hint given on a session, oldest first: those recorded on it, and those recorded on its
    problem while it was open. The one answer to "which hints does this session have": counts, lists,
    the assistance status, the postmortem and confirmations all use it, so they can't disagree."""
    end = session.get("ended_at", float("inf"))

    def given(hint):
        target = hint["target"]
        if target["kind"] == "session":
            return target["session_id"] == session["id"]
        return (target["kind"] == "problem" and identify is not None and bool(session.get("problem"))
                and session["started_at"] <= hint["created_at"] <= end
                and identify(target["problem"]) == identify(session["problem"]))

    return sorted(filter(given, hints), key=lambda h: (h["created_at"], h["id"]))


def phase_in(hint, session):
    """The phase a hint counts in. One that gitgud inferred as "solving" before it knew about the AC, but
    that came after it, was a post-solve discussion. A phase someone stated is never second-guessed."""
    session = session or {}
    solved_at = session.get("solved_at") or (session.get("ended_at") if session.get("status") == "solved" else None)
    if hint["phase"] == "solving" and hint.get("phase_inferred") and solved_at and hint["created_at"] > solved_at:
        return "post_solve"
    return hint["phase"]


def session_assistance(session, hints, tracking_since, confirmations=None, identify=None):
    """How a session was helped, in four distinct states:
    - "assisted": one or more solving-phase hints were recorded;
    - "independent": zero solving hints and explicitly confirmed independent by the user;
    - "no_recorded_assistance": zero solving hints, not confirmed, started after tracking_since;
    - "unknown": zero solving hints, not confirmed, predating tracking_since (or tracking inactive).
    Help during an upsolve or in a post-solve discussion is listed apart and doesn't change the status."""
    confirmations = confirmations or {}
    mine_ = of_session(hints, session, identify)
    by_phase = {phase: [h for h in mine_ if phase_in(h, session) == phase] for phase in HINT_PHASES}
    solving = by_phase["solving"]
    skey = f"session|{session['id']}"
    pkey = (f"problem|{session['problem']['contestId']}|{session['problem']['index']}"
            if "contestId" in session.get("problem", {}) and "index" in session.get("problem", {}) else None)
    confirmed = skey in confirmations or (pkey is not None and pkey in confirmations)
    if solving:
        status = "assisted"
    elif confirmed:
        status = "independent"
    elif tracking_since is not None and session["started_at"] >= tracking_since:
        status = "no_recorded_assistance"
    else:
        status = "unknown"
    first = min((h["created_at"] for h in solving), default=None)
    solved_at = session.get("ended_at") if session.get("status") == "solved" else None
    return {"status": status, "confirmed_independent": bool(confirmed and not solving),
            "count": len(solving), "max_level": max((h["level"] for h in solving), default=None),
            "categories": sorted({h["category"] for h in solving}), "first_hint_at": first,
            "seconds_from_first_hint_to_solve": solved_at - first if first is not None and solved_at and solved_at >= first else None,
            "upsolve_count": len(by_phase["upsolve"]), "post_solve_count": len(by_phase["post_solve"])}


def assistance_stats(sessions, store, handle, identify=None):
    """Solved sessions split into independent / no_recorded_assistance / assisted / unknown,
    with what the assisted ones needed: max level, kinds of help, and time from first hint to AC."""
    record = mine(store, handle)
    summary = {"tracking_since": record["tracking_since"], "total_solved": 0, "independent": 0,
               "no_recorded_assistance": 0, "assisted": 0, "unknown": 0,
               "by_max_level": {}, "by_category": {}}
    after = []
    for session in sessions:
        if session.get("status") != "solved":
            continue
        info = session_assistance(session, record["hints"], record["tracking_since"], record["confirmations"], identify)
        summary["total_solved"] += 1
        summary[info["status"]] += 1
        if info["status"] == "assisted":
            level = str(info["max_level"])
            summary["by_max_level"][level] = summary["by_max_level"].get(level, 0) + 1
            for category in info["categories"]:
                summary["by_category"][category] = summary["by_category"].get(category, 0) + 1
            if info["seconds_from_first_hint_to_solve"] is not None:
                after.append(info["seconds_from_first_hint_to_solve"])
    summary["median_seconds_from_first_hint_to_solve"] = statistics.median(after) if after else None
    return summary


def public_hint(hint, show_details=False, blind=False):
    """A hint for output: without the retry key, and without problem details a spoiler-free
    report doesn't show (a blind mashup's hint never carries its problem)."""
    result = {k: v for k, v in hint.items() if k not in ("idempotency_key", "phase_inferred")}
    target = dict(result["target"])
    if "problem" in target:
        if blind and not show_details:
            del target["problem"]
        else:
            target["problem"] = {k: v for k, v in target["problem"].items() if k not in ("rating", "tags", "solvedCount")}
    result["target"] = target
    return result


def hint_label(hint):
    """"Hint (L2 debugging)", as the timelines show it."""
    return f"Hint (L{hint['level']} {hint['category']})"


def where(hint):
    target = hint["target"]
    if target["kind"] == "mashup":
        return f"mashup {target['mashup_id']} {target['letter']}"
    if target["kind"] == "session":
        return "session " + target["session_id"][:8]
    return f"{target['problem']['contestId']}{target['problem']['index']}"


def hints_document(hints, assistance=None):
    doc = [title(f"Hints recorded: {len(hints)}")]
    if assistance and assistance["tracking_since"] is not None:
        doc.append(fields([("Tracked since", date_label(assistance["tracking_since"])),
                           ("Solves", f"{assistance['independent']} confirmed independent \u00b7 "
                                      f"{assistance['no_recorded_assistance']} no recorded assistance \u00b7 "
                                      f"{assistance['assisted']} assisted \u00b7 "
                                      f"{assistance['unknown']} unknown")]))
    if not hints:
        return doc
    return doc + [table([("ID", "<"), ("When", "<"), ("Where", "<"), ("Level", ">"), ("Kind", "<"), ("Phase", "<"),
                         ("Verdict", "<"), ("Hint", "<")],
                        [[h["id"], date_label(h["created_at"]), where(h), str(h["level"]), h["category"], h["phase"],
                          h["evaluation"] or "\u2014", h["text"]] for h in hints])]


def hint_document(hint):
    return [title(f"Hint {hint['id']}"), fields([
        ("Where", where(hint)), ("When", date_label(hint["created_at"])),
        ("Level", f"{hint['level']} ({HINT_LEVELS[hint['level']]})"), ("Kind", hint["category"]), ("Phase", hint["phase"]),
        ("After", duration_label(hint["elapsed_seconds"]) if hint["elapsed_seconds"] is not None else "unknown"),
        ("Verdict", hint["evaluation"] or "not evaluated"), ("Given by", ", ".join(f"{k}: {v}" for k, v in hint["source"].items()) or "unknown")]),
        heading("Text", 3), table([("", "<")], [[hint["text"]]])]
