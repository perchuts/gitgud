"""The commands AI agents use, all with `--format json`: digest, coach, hint, statement, code, skill and receiver."""
import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import requests

import gitgud_artifacts as artifacts
import gitgud_coach as coach
import gitgud_contest_notes as contest_notes
import gitgud_core as core
import gitgud_digest as digest
import gitgud_hints as hints
import gitgud_mashup as mashup
import gitgud_mashup_cli as mashup_cli
import gitgud_mashup_report as mashup_report
import gitgud_receiver as receiver
import gitgud_render as render
import gitgud_skill as skill
import gitgud_training as training
import gitgud_virtual as virtual
from gitgud_cli import parse_problem_ref


def emit_agent(args, payload, build_doc):
    """Print JSON directly from the structured payload, or render the document for terminal/Markdown."""
    if args.format == "json":
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        core.show_report(args, build_doc)


def emit_line(args, payload, text):
    emit_agent(args, payload, lambda _: [render.para(text)])


# --- What the options say ----------------------------------------------------

def read_json_input(args):
    if args.json_stdin:
        raw = sys.stdin.read()
    elif args.json_file:
        try:
            raw = Path(args.json_file).expanduser().read_text(encoding="utf-8")
        except OSError as error:
            raise training.NotFoundError(f"could not read {args.json_file}: {error}") from error
    else:
        return {}
    try:
        data = json.loads(raw)
    except ValueError as error:
        raise training.ValidationError(f"invalid JSON input: {error}") from error
    if not isinstance(data, dict):
        raise training.ValidationError("JSON input must be a JSON object")
    return data


def flag_payload(args, **fields):
    """The payload of --json-stdin / --json-file, if any, with what the flags say on top. `fields` names the flag of each field;
    the values of a repeatable flag are added to those of the payload."""
    payload = read_json_input(args)
    for field, flag in fields.items():
        value = getattr(args, flag)
        if value and isinstance(value, list):
            payload.setdefault(field, []).extend(value)
        elif value:
            payload[field] = value
    source = dict(payload["source"]) if isinstance(payload.get("source"), dict) else {}
    source.update({name: value for name, value in (("agent", args.source_agent), ("model", args.source_model)) if value})
    if source:
        payload["source"] = source
    return payload


def read_clipboard():
    for cmd in (["wl-paste", "--no-newline"], ["xclip", "-selection", "clipboard", "-o"],
                ["xsel", "--clipboard", "--output"], ["pbpaste"]):
        if shutil.which(cmd[0]):
            result = subprocess.run(cmd, capture_output=True, text=True)
            if result.returncode == 0:
                return result.stdout
    raise training.NotFoundError("no clipboard tool found (install wl-paste, xclip, xsel or pbpaste, or use --stdin/--file)")


def problem_ref(raw):
    try:
        return parse_problem_ref(raw)
    except argparse.ArgumentTypeError as error:
        raise training.ValidationError(str(error)) from error


# --- Targets: the session, problem or mashup letter that a command is about -----

def has_target(args):
    return bool(args.mashup_selector or args.problem or args.session_id)


def resolve_cli_target(args, local):
    """Resolve target flags (--mashup/--problem/--session, else active session) into (target_dict, meta).

    `--problem REF` means the practice session on that problem when there is one (the active one, else the
    latest), so whatever is recorded that way lands where plain `gitgud hint` / `gitgud code` would put it.
    """
    active = local.user.get("active") or {}
    if args.mashup_selector:
        record = digest.resolve_mashup(local.records, local.handle, args.mashup_selector, local.tracker)
        if not args.problem:
            raise training.ValidationError("specify the mashup problem letter with --problem LETTER")
        letter = args.problem.strip().upper()
        if letter not in [p["letter"] for p in record["manifest"]["problems"]]:
            raise training.NotFoundError(f"mashup {record['manifest']['id']} has no problem {letter}")
        target = {"kind": "mashup", "mashup_id": record["manifest"]["id"], "letter": letter}
    elif args.session_id:
        target = session_target(local.tracker.find_session(args.session_id))
    elif args.problem:
        p = local.tracker.problem_by_code(*problem_ref(args.problem))
        found = local.tracker.sessions_on(p)
        target = (session_target(next((s for s in found if s["id"] == active.get("session_id")), found[-1])) if found
                  else {"kind": "problem", "problem": {f: p[f] for f in ("contestId", "index", "name") if p.get(f)}})
        return target, {**target_meta(target, local), "problem": p, "session_ids": {s["id"] for s in found}}
    elif active.get("session_id"):
        target = {"kind": "session", "session_id": active["session_id"], "problem": active}
    else:
        raise training.NotFoundError("no active problem; pass --session ID, --problem REF or --mashup SELECTOR --problem LETTER")
    return target, target_meta(target, local)


def session_target(session):
    return {"kind": "session", "session_id": session["id"], "problem": session["problem"]}


def target_meta(target, local):
    """What is known locally about a target, also one given in a JSON payload: its session as the synced
    submissions have it ("active" if it is the current one), or its mashup record, report and letter."""
    if target["kind"] == "mashup":
        record = next((r for r in local.records if r["manifest"]["id"] == target["mashup_id"]), None)
        return {"record": record, "report": record and record["reports"].get(local.handle), "letter": target["letter"]}
    if target["kind"] == "problem":
        return {"problem": target["problem"]}
    active = local.user.get("active") or {}
    is_active = active.get("session_id") == target["session_id"]
    session = next((s for s in local.tracker.data["sessions"] if s["id"] == target["session_id"]), None)
    if session is None and is_active:
        session = {"id": active["session_id"], "problem": active, "started_at": active.get("picked_at", core.now_ts()),
                   "status": "active"}
    return {"session": local.tracker.live_session(session), "active": is_active} if session else {}


def solved_target(meta, local):
    """Whether the synced submissions have an AC on a target (see target_meta)."""
    if meta.get("session"):
        return meta["session"]["status"] in ("solved", "already_solved", "logged") or bool(meta["session"].get("solved_at"))
    report = meta.get("report")
    if meta.get("record"):
        return bool(report) and (report["problems"].get(meta["letter"], {}).get("solved", False) or bool(
            mashup_report.upsolves(meta["record"], report, local.tracker)["letters"].get(meta["letter"], {}).get("solved_at")))
    p = meta.get("problem")
    return bool(p) and local.tracker.identify(p) in local.tracker.first_accepts()


def inferred_phase(meta, local):
    """The phase of help given now: help after the AC never made the solve easier."""
    if solved_target(meta, local):
        return "post_solve"
    over = (meta.get("session") or {}).get("status") == "given_up" or (meta.get("report") or {}).get("finished")
    return "upsolve" if over else "solving"


def code_owner(target, meta, tracker):
    """Whose files count as this target's (gitgud_artifacts), and when it was worked on: the arguments
    code_context and maybe_auto_snapshot share."""
    session, report = meta.get("session"), meta.get("report")
    if target["kind"] == "mashup":
        over = report and report.get("finished")
        return {"closed_at": report["started_at"] + report["duration_seconds"] if over else None}
    p = target["problem"] if session else meta["problem"]
    ids = meta.get("session_ids") or ({session["id"]} if session else set())
    return {"belongs": artifacts.problem_targets(p, ids, tracker.identify),
            "opened_at": session["started_at"] if session else None,
            "closed_at": (session.get("solved_at") or session.get("ended_at")) if session else None}


def hidden_letter(target, meta, show_details):
    """A mashup letter's original problem, and so its files' names, stays hidden until the contest is over
    and the user asks for details."""
    finished = bool(meta.get("report") and meta["report"].get("finished"))
    return target["kind"] == "mashup" and not (finished and show_details)


def hidden_statement(local, show_details):
    """key -> whether a cached statement's title would name a blind letter's original problem. A Gym page
    that no saved mashup claims may be one that isn't attached yet."""
    def hidden(key):
        kind, owner, _ = key.split("_")
        if kind == "cf":
            return False
        record = next((r for r in local.records if owner in (r["manifest"]["id"], str(r["contest_id"]))), None)
        finished = record is None or bool((record["reports"].get(local.handle) or {}).get("finished"))
        return not (show_details and finished)
    return hidden


# --- digest --------------------------------------------------------------------

def refresh_mashups(args, local):
    """`digest --mashup SELECTOR --refresh`: sync the mashup the selector means. What it means can depend on
    results that aren't synced yet (a contest that just ended), so for latest-started / latest-finished /
    upsolving the ones without a final report are tried first, newest first, past any that was never
    started, until one matches. Returns what couldn't be synced, for freshness.unavailable: saved results
    are still worth showing, as long as it says that they are old."""
    handle, records, tracker = local.handle, local.records, local.tracker
    selector = args.mashup_selector.strip().lower()
    failed, synced, api = {}, set(), None

    def sync(record):
        nonlocal api
        mid = record["manifest"]["id"]
        if mid in synced or mid in failed:
            return
        try:
            api = api or remember_gym_list(core.private_api(not args.no_progress))
            mashup_cli.sync_mashup_report(args, local.history, record, api)
            synced.add(mid)
        except (requests.RequestException, RuntimeError, ValueError) as error:
            failed[mid] = str(error)

    if selector in ("latest-started", "latest-finished", "upsolving", "latest-upsolving"):
        for record in reversed(records):
            report = record["reports"].get(handle)
            if report and report["finished"] and not report["pending"]:
                continue
            sync(record)
            report = record["reports"].get(handle)
            if report and (report["finished"] or selector == "latest-started"):
                break
    mashup.apply_history(tracker, records, handle)
    try:
        selected = digest.resolve_mashup(records, handle, args.mashup_selector, tracker)
    except training.NotFoundError as error:
        reasons = "; ".join(dict.fromkeys(failed.values()))
        raise training.NotFoundError(f"{error}" + (f" (syncing failed: {reasons})" if reasons else "")) from error
    sync(selected)
    # A failure on an older mashup than the one shown says nothing about it.
    relevant = [r for r in records if r["manifest"]["id"] in failed and r["created_at"] >= selected["created_at"]]
    saved = selected["reports"].get(handle)
    return [{"component": f"mashup_sync:{r['manifest']['id']}",
             "reason": failed[r["manifest"]["id"]] + (f" (showing the results saved {training.date_label(saved['synced_at'])})"
                                                      if r is selected and saved else ""),
             "recovery": "verify Codeforces API credentials and that a timed participation was started"} for r in relevant]


def refresh_contest(args, local):
    """`digest --vc / --live CONTEST --refresh`: bring that report up to date, as `gitgud vc` / `gitgud live` do, but
    without closing a solved active problem. Returns what couldn't be synced, if an older report or notes on the contest (see
    ContestNotes.without_report) can be shown. Without either it raises, and "you didn't take part" isn't the same error as
    "Codeforces didn't answer"."""
    kind, wanted = ("virtual", args.vc_contest_id) if args.vc_contest_id is not None else ("live", args.live_contest_id)
    said, contest_id, tracker = [], None if wanted == "latest" else wanted, local.tracker
    if virtual.sync_contests(tracker, args.handle, core.get_json, os.path.dirname(core.USER_CACHE), kind, contest_id, limit=1,
                             verbose=not args.no_progress, say=said.append):
        return []
    saved = any(wanted in ("latest", r["contestId"]) for r in virtual.saved_reports(tracker.data, kind))
    if not saved and not contest_notes.ContestNotes(local.notebook, kind).without_report(tracker, contest_id):
        failed = virtual.participations(tracker, kind, contest_id)
        raise (training.ApiError if failed else training.NotFoundError)(" ".join(said))
    return [{"component": f"contest_sync:{wanted}", "reason": " ".join(said) + f" (showing {'the saved report' if saved else 'your notes'})",
             "recovery": "check the connection and the contest ID, then retry"}]


def remember_gym_list(api):
    """`api`, asking for the user's Gym contests only once: looking for several mashups in the same list
    needs no request each, and Codeforces allows one every two seconds."""
    listing = None

    def call(method, params):
        nonlocal listing
        if method != "contest.list":
            return api(method, params)
        listing = listing if listing is not None else api(method, params)
        return listing
    return call


def refresh(args, local):
    """`digest --refresh`: sync what the digest is about into `local`. Returns what couldn't be synced."""
    unavailable = []
    try:
        problemset, contests = core.load_catalog(not args.no_progress, refresh=args.refresh_catalog)
        cache, read, local.user, local.tracker = core.sync_tracker(args, local.handle, problemset, core.index_contests(contests),
                                                                   local.records)
        try:
            if args.vc_contest_id is not None or args.live_contest_id is not None:
                unavailable = refresh_contest(args, local)
        finally:
            core.save_cache(cache, read)  # the submissions are news, whatever became of the contest
    except training.GitgudError:
        raise
    except (requests.RequestException, RuntimeError, ValueError) as error:
        raise training.ApiError(str(error)) from error
    local.catalog = core.load_json(core.CATALOG_CACHE)
    if args.mashup_selector:
        unavailable = refresh_mashups(args, local)
        local.records = local.history.for_handle(local.handle)
        mashup.apply_history(local.tracker, local.records, local.handle)
    return unavailable


def digest_scope(args):
    """(scope, what it is about) from the options, of which parse_args lets through one at most."""
    if args.mashup_selector:
        return "mashup", (args.mashup_selector, args.problem)
    if args.problem:
        return "problem", problem_ref(args.problem)
    for scope, value in (("session", args.session_id), ("vc", args.vc_contest_id), ("live", args.live_contest_id)):
        if value:
            return scope, value
    return ("current" if args.current else "overview"), None


def run_digest(args):
    unavailable = []
    if args.include_statement and args.statement_inbox:
        inbox = Path(args.statement_inbox).expanduser()
        if inbox.is_dir():
            unavailable = [{"component": f"statement_inbox:{bad['file']}", "reason": bad["reason"],
                            "recovery": "re-capture the statement from Codeforces"}
                           for bad in artifacts.ingest_inbox(core.cache_dir(), inbox, core.now_ts())["invalid"]]
    local = core.load_local(args.handle)
    if args.refresh:
        unavailable += refresh(args, local)
    scope, about = digest_scope(args)
    payload = digest.build_digest(
        local, scope, about, now=core.now_ts(), mode="refreshed" if args.refresh else "cached", unavailable=unavailable,
        coach_store=coach.load_store(core.coaching_file()) if args.coaching else None,
        hint_store=hints.load_store(core.hints_file()),
        contest_data=virtual.ContestData(core.cache_dir(), core.get_json if args.refresh else mashup_cli.saved_only,
                                         not args.no_progress),
        cache_dir=core.cache_dir(), data_dir=core.data_dir(), protected=core.protected_dirs(),
        **{option: getattr(args, option) for option in digest.OPTIONS})
    emit_agent(args, payload, lambda terminal: digest.digest_document(payload, terminal=terminal))


# --- coach -----------------------------------------------------------------------

def coaching_filter(args, local):
    """How `gitgud coach` and `gitgud hint` may show their records. The commands that write show the whole record they
    changed, which another agent may have started, so they need it as much as the ones that read."""
    return digest.SpoilerFilter(local.records, local.handle, local.tracker, local.user.get("active"), args.show_details,
                                args.show_topics)


def usage(words):
    return training.ValidationError(f"usage: gitgud coach {words}")


def run_coach(args):
    local, now = core.load_local(args.handle), core.now_ts()
    shown = coaching_filter(args, local)
    action, *rest = args.action or ["summary"]
    if action == "review":
        if rest != ["add"]:
            raise usage("review add [--json-stdin | --json-file FILE | --summary ...]")
        payload = flag_payload(args, summary="summary", facts="fact", interpretations="interpretation",
                               recommendations="recommendation", idempotency_key="idempotency_key")
        if args.scope or "scope" not in payload:
            payload["scope"] = {"kind": args.scope or "general", **({"label": args.scope_label} if args.scope_label else {})}
        saved, dup = coach.add_review(core.coaching_file(), local.handle, payload, now)
        saved = shown.record(saved)
        emit_agent(args, {"review": saved, "duplicate": dup}, lambda _: coach.item_document("review", saved))
    elif action == "objective" and rest[:1] != ["sessions"]:
        change_objective(args, rest, local, shown, now)
    else:
        query_coaching(args, action, rest, local, shown, now)


# What the user decides about an objective and how it reads: the flags `add` and `update` share.
OBJECTIVE_FLAGS = {name: name for name in ("title", "description", "intervention", "success_criteria", "status")}


def objective_payload(args, **fields):
    payload = flag_payload(args, **fields)
    if args.agree:
        payload["agreed_by_user"] = True
    return payload


def add_horizon(args, payload):
    for kind, field, value in (("mashups", "target_count", args.horizon_mashups), ("sessions", "target_count", args.horizon_sessions),
                               ("days", "target_days", args.horizon_days)):
        if value:
            payload["horizon"] = {"kind": kind, field: value}
            return


def change_objective(args, words, local, shown, now):
    """`gitgud coach objective add`, `evaluate ID` and `update ID`."""
    path, action = core.coaching_file(), words[0] if words else None
    if action is None:
        raise usage("objective <add|evaluate|update|sessions> ...")
    if action == "add":
        if len(words) != 1:
            raise usage("objective add [--json-stdin | --title ... --intervention ...]")
        payload = objective_payload(args, **OBJECTIVE_FLAGS, origin_review_id="origin_review", idempotency_key="idempotency_key")
        if args.agree:
            payload.setdefault("status", "active")
        add_horizon(args, payload)
        saved, dup = coach.add_objective(path, local.handle, payload, now)
        saved = shown.record(saved)
        emit_agent(args, {"objective": saved, "duplicate": dup}, lambda _: coach.item_document("objective", saved))
        return
    if len(words) != 2:
        raise usage(f"objective {action} OBJECTIVE_ID")
    objective_id = words[1]
    if action == "evaluate":
        payload = objective_payload(args, verdict="verdict", summary="summary", facts="fact", new_status="status",
                                    conclusion="conclusion", follow_up="follow_up", idempotency_key="idempotency_key")
        if args.interpretation:
            payload["interpretation"] = "; ".join(args.interpretation)
        saved, dup = coach.evaluate_objective(path, local.handle, objective_id, payload, now)
        saved = shown.record(saved)
        emit_agent(args, {"objective_id": objective_id, "evaluation": saved, "duplicate": dup},
                   lambda _: coach.item_document("evaluation", {**saved, "objective_id": objective_id}))
    elif action == "update":
        payload = objective_payload(args, **OBJECTIVE_FLAGS, reason="reason", conclusion="conclusion")
        add_horizon(args, payload)
        saved = shown.record(coach.update_objective(path, local.handle, objective_id, payload, now))
        emit_agent(args, {"objective": saved}, lambda _: coach.item_document("objective", saved))
    else:
        raise training.ValidationError(f"unknown objective action {action!r}")


def query_coaching(args, action, words, local, shown, now):
    """The read-only `gitgud coach` actions."""
    if action == "objective" and len(words) != 2:
        raise usage("objective sessions OBJECTIVE_ID")
    store, handle = shown.store(coach.load_store(core.coaching_file()), local.handle), local.handle
    sessions = coach.finished_sessions(local.tracker.practice_sessions())
    mashups = coach.finished_mashups(local.records, handle)
    played = {"contests": coach.played_contests(local.tracker.data["virtual_reports"].values()),
              "live": coach.played_contests(local.tracker.data["live_reports"].values())}
    since = local.user.get("created_at")

    def with_progress(objective):
        return {**objective, "progress": coach.objective_progress(objective, sessions, mashups, now, since)}

    if action == "summary":
        data = coach.coaching_summary(store, handle, sessions, mashups, now, since, **played)
        emit_agent(args, data, lambda _: coach.summary_document(data))
    elif action == "history":
        reviews = coach.list_reviews(store, handle, days=args.days, limit=args.limit, now=now,
                                     theme=args.theme, problem=args.problem, mashup_id=args.mashup_id)
        emit_agent(args, {"reviews": reviews}, lambda _: coach.reviews_document(reviews))
    elif action == "show":
        if len(words) != 1:
            raise usage("show ID")
        kind, item = coach.find_item(store, handle, words[0])
        item = with_progress(item) if kind == "objective" else item
        emit_agent(args, {"kind": kind, kind: item}, lambda _: coach.item_document(kind, item))
    elif action == "objective":
        kind, item = coach.find_item(store, handle, words[1])
        if kind != "objective":
            raise training.ValidationError(f"{words[1]} is a {kind}, not an objective")
        item = with_progress(item)
        emit_agent(args, {"objective_id": words[1], "title": item["title"], "progress": item["progress"]},
                   lambda _: coach.evidence_document(item))
    elif action == "objectives":
        status = "all" if args.all_objectives else "active" if args.active else "proposed" if args.proposed else args.status
        found = coach.list_objectives(store, handle, sessions, mashups, now, status=status, due_only=args.due, log_since=since)
        emit_agent(args, {"objectives": found}, lambda _: coach.objectives_document(found))
    elif action == "patterns":
        found = coach.recurring_patterns(store, handle, limit=args.limit, events=coach.Events(sessions, mashups, **played))
        emit_agent(args, {"patterns": found}, lambda _: coach.patterns_document(found))
    else:
        raise training.ValidationError(f"unknown coach action {action!r}")


# --- hint --------------------------------------------------------------------------

def run_hint(args):
    local, now, path = core.load_local(args.handle), core.now_ts(), core.hints_file()
    shown = coaching_filter(args, local)

    def public(hint):
        return shown.hint(hints.public_hint(hint, show_details=args.show_details, blind=hint["target"]["kind"] == "mashup"))

    def emit_hint(hint, **more):
        pub = public(hint)
        emit_agent(args, {"hint": pub, **more}, lambda _: hints.hint_document(pub))

    if args.action == "track":
        since = hints.start_tracking(path, local.handle, now)
        emit_line(args, {"tracking_since": since}, f"Hint tracking active since {training.date_label(since)}.")
    elif args.action == "show":
        found = next((h for h in hints.mine(hints.load_store(path), local.handle)["hints"] if h["id"] == args.hint_id), None)
        if not found:
            raise training.NotFoundError(f"no hint {args.hint_id!r}")
        emit_hint(found)
    elif args.action == "evaluate":
        verdict = next((verdict for verdict in hints.HINT_EVALUATIONS if getattr(args, verdict)), None)  # None: --clear
        emit_hint(hints.evaluate_hint(path, local.handle, args.hint_id, verdict, args.eval_note, now))
    elif args.action == "confirm-independent":
        saved, dup = confirm_independent(args, local, now)
        emit_line(args, {"confirmation": saved, "duplicate": dup}, f"Confirmed independent solve on {hints.where(saved)}.")
    elif args.action == "record":
        saved, dup = record_hint(args, local, now)
        emit_hint(saved, duplicate=dup)
    else:
        store = hints.load_store(path)
        found = [public(h) for h in listed_hints(args, local, store, now)]
        assist = hints.assistance_stats(local.tracker.practice_sessions(), store, local.handle, local.tracker.identify)
        emit_agent(args, {"hints": found, "assistance": assist}, lambda _: hints.hints_document(found, assist))


def confirm_independent(args, local, now):
    if has_target(args):
        target, meta = resolve_cli_target(args, local)
    else:  # the active problem once its AC is synced, else the last solve: never one still open
        tracker = local.tracker
        active = next((s for s in map(tracker.live_session, tracker.data["sessions"])
                       if s["id"] == (local.user.get("active") or {}).get("session_id") and s.get("solved_at")), None)
        session = active or tracker.last_closed(("solved",))
        if session is None:
            raise training.NotFoundError("no solved problem to confirm (after an AC, run `gitgud done` first)")
        target, meta = session_target(session), {"session": session}
    if not solved_target(meta, local):
        raise training.ValidationError(f"can't confirm independent: there is no Accepted on {hints.where({'target': target})} "
                                       "in the synced submissions (if there is one, run `gitgud done` or "
                                       "`gitgud digest --refresh` first)")
    return hints.confirm_independent(core.hints_file(), local.handle, target, now, meta.get("session"), local.tracker.identify)


def record_hint(args, local, now):
    """Save a hint, with the phase and the time since the start that weren't given worked out from the target."""
    payload = flag_payload(args, level="level", idempotency_key="idempotency_key", code_snapshot_id="code_snapshot")
    payload.setdefault("category", args.category)
    if args.text is not None:
        payload["text"] = args.text
    elif args.stdin:
        payload["text"] = sys.stdin.read()
    if "target" not in payload:
        payload["target"], meta = resolve_cli_target(args, local)
    else:
        payload["target"] = hints.parse_target(payload["target"])
        meta = target_meta(payload["target"], local)
        if meta.get("session"):  # with its problem, which the hint has to name once the cache is gone
            payload["target"] = session_target(meta["session"])
    if args.phase:
        payload.update(phase=args.phase, phase_inferred=False)
    elif "phase" not in payload:
        payload.update(phase=inferred_phase(meta, local), phase_inferred=True)
    began = (meta.get("session") or meta.get("report") or {}).get("started_at")
    if "elapsed_seconds" not in payload and isinstance(began, int):
        payload["elapsed_seconds"] = max(0, now - began)
    saved, dup = hints.record_hint(core.hints_file(), local.handle, payload, now)
    artifacts.maybe_auto_snapshot(
        core.data_dir(), local.handle, saved["target"], trigger="hint", phase=saved["phase"], now=now,
        code_file=args.code_file if meta.get("active") else None, protected=core.protected_dirs(),
        **code_owner(payload["target"], meta, local.tracker))
    return saved, dup


def listed_hints(args, local, store, now):
    mashup_id = letter = None
    if args.mashup_selector:
        mashup_id = digest.resolve_mashup(local.records, local.handle, args.mashup_selector, local.tracker)["manifest"]["id"]
        letter = args.problem
    found = hints.find_hints(store, local.handle, mashup_id=mashup_id, letter=letter, phase=args.phase, days=args.days, now=now)
    if args.session_id and not args.mashup_selector:
        found = hints.of_session(found, resolve_cli_target(args, local)[1]["session"], local.tracker.identify)
    if args.problem and not args.mashup_selector:
        found = hints.for_problem(found, local.tracker.problem_by_code(*problem_ref(args.problem)), local.tracker.identify)
    return found


# --- statement -----------------------------------------------------------------------

def run_statement(args):
    local, now = core.load_local(args.handle), core.now_ts()
    if args.action == "list":
        listing = artifacts.list_statements(core.cache_dir(), hidden_statement(local, args.show_details))
        emit_agent(args, {"statements": listing}, lambda _: artifacts.statements_document(listing))
    elif args.action == "import":
        import_statements(args, local, now)
    elif args.action == "save":
        save_statement(args, local, now)
    else:
        show_statement(args, local, now)


def store_statement(args, local, key, capture, method, now):
    saved, status, reason = artifacts.save_statement(core.cache_dir(), key, capture, method, now)
    blind = hidden_statement(local, args.show_details)(key)
    emit_line(args, {"statement": artifacts.public_statement(saved, blind=blind), "status": status,
                     **({"reason": reason} if reason else {})}, f"Statement {key}: {status}{f' ({reason})' if reason else ''}.")


def report_several(args, result):
    problems = [f"{item.get('key') or item['file']}: {item['reason']}" for item in result["skipped"] + result["invalid"]]
    emit_agent(args, result, lambda _: [
        render.para("Imported: " + ", ".join(f"{len(result[name])} {name}" for name in result) + "."),
        *([render.items(problems)] if problems else [])])


def import_statements(args, local, now):
    source = args.path or args.statement_inbox
    if not source:
        raise training.ValidationError("pass a captured file/directory or configure --statement-inbox")
    path = Path(source).expanduser()
    if path.is_dir():
        report_several(args, artifacts.ingest_inbox(core.cache_dir(), path, now))
        return
    if not path.is_file():
        raise training.NotFoundError(f"no such file or directory: {path}")
    captures = artifacts.captures_in(path.read_text(encoding="utf-8"))
    if len(captures) != 1:
        report_several(args, artifacts.save_captures(core.cache_dir(), captures, "file", now))
        return
    capture = artifacts.parse_capture(captures[0])
    store_statement(args, local, artifacts.capture_key(capture), capture, "file", now)


def statement_input(args):
    """(text, where it came from) of `statement save`."""
    if args.source_file or args.path:
        path = Path(args.source_file or args.path).expanduser()
        if not path.is_file():
            raise training.NotFoundError(f"no such file: {path}")
        return path.read_text(encoding="utf-8").strip(), "file"
    if args.clipboard:
        return read_clipboard().strip(), "clipboard"
    if args.stdin:
        return sys.stdin.read().strip(), "stdin"
    raise training.ValidationError("provide statement input via --file PATH, --stdin, or --clipboard")


def save_statement(args, local, now):
    """A capture of the userscript, or plain Markdown."""
    text, method = statement_input(args)
    if text.startswith("{"):
        captures = artifacts.captures_in(text)
        if len(captures) != 1:  # a page with every problem: each says which one it is
            if has_target(args):
                raise training.ValidationError("this has the statements of several problems; save it without --problem, --mashup or --session")
            report_several(args, artifacts.save_captures(core.cache_dir(), captures, method, now))
            return
        capture = artifacts.parse_capture(captures[0])
    else:
        capture = {"target": None, "title": args.title or "", "time_limit": "", "memory_limit": "",
                   "statement_markdown": text, "input_spec": "", "output_spec": "",
                   "samples": [], "notes_section": "", "warnings": [],
                   "flags": {"has_images": False, "image_urls": [], "is_interactive": False, "incomplete": not text},
                   "source_url": None, "captured_at": now}
    if capture["target"] is not None and not has_target(args):
        key = artifacts.capture_key(capture)
    else:
        target, meta = resolve_cli_target(args, local)
        if target["kind"] == "mashup":
            key = artifacts.mashup_key(target["mashup_id"], target["letter"])
        else:
            p = meta.get("problem") or target["problem"]  # the code that was typed, else the session's
            key = artifacts.problem_key(p["contestId"], p["index"])
    store_statement(args, local, key, capture, method, now)


def show_statement(args, local, now):
    if args.statement_inbox:
        inbox = Path(args.statement_inbox).expanduser()
        if inbox.is_dir():
            artifacts.ingest_inbox(core.cache_dir(), inbox, now)
    target, meta = resolve_cli_target(args, local)
    blind = hidden_letter(target, meta, args.show_details)
    if target["kind"] == "mashup":
        original = None if blind else mashup.source_problems(meta["record"], local.tracker.by_code).get(target["letter"])
        found = artifacts.statement_for_mashup(core.cache_dir(), target["mashup_id"], target["letter"],
                                               gym_id=meta["record"].get("contest_id"), original=original)
    else:
        found = next((saved for p in (meta.get("problem"), target["problem"]) if p and (
            saved := artifacts.statement_for_problem(core.cache_dir(), p["contestId"], p["index"]))), None)
    if found is None:
        raise training.NotFoundError("no cached statement for this target; capture it with gitgud-statement.user.js or `gitgud statement save`")
    public = artifacts.public_statement(found, blind=blind, show_details=args.show_details)
    emit_agent(args, {"statement": public}, lambda _: artifacts.statement_document(public))


# --- code ------------------------------------------------------------------------------

def run_code(args):
    local, now = core.load_local(args.handle), core.now_ts()
    data_dir, handle, protected = core.data_dir(), local.handle, core.protected_dirs()

    def link_shown(link):
        return artifacts.public_link(link, hidden_letter(link["target"], target_meta(link["target"], local), args.show_details))

    def snapshot_shown(snap):
        return artifacts.public_snapshot(snap, hidden_letter(snap["target"], target_meta(snap["target"], local), args.show_details))

    if args.action == "list" or args.action == "show" and args.snapshot_id:
        saved = artifacts.mine(artifacts.load_code_store(artifacts.code_path(data_dir)), handle)
        if args.action == "show":
            snap = next((s for s in saved["snapshots"] if s["id"] == args.snapshot_id), None)
            if not snap:
                raise training.NotFoundError(f"no snapshot {args.snapshot_id!r}")
            snap = {**snapshot_shown(snap), "text": artifacts.snapshot_text(data_dir, snap["sha256"])}
            emit_agent(args, {"snapshot": snap}, lambda _: artifacts.snapshot_blocks(snap, level=1))
            return
        links, snaps = list(saved["links"].values()), saved["snapshots"]
        if has_target(args):
            target, meta = resolve_cli_target(args, local)
            belongs = code_owner(target, meta, local.tracker).get("belongs") or artifacts.same_target(target)
            links, snaps = ([item for item in group if belongs(item["target"])] for group in (links, snaps))
        links, snaps = list(map(link_shown, links)), list(map(snapshot_shown, snaps))
        emit_agent(args, {"links": links, "snapshots": snaps},
                   lambda _: artifacts.links_document(links) + artifacts.snapshots_document(snaps))
        return

    target, meta = resolve_cli_target(args, local)
    owner = code_owner(target, meta, local.tracker)
    if args.action == "link":
        link = artifacts.link_code(data_dir, handle, target, args.path, now, protected=protected)
        snap, _ = artifacts.snapshot_code(data_dir, handle, target, args.path, now,
                                          label="current", phase=args.phase, trigger="link", protected=protected)
        link, snap = link_shown(link), snapshot_shown(snap)
        emit_line(args, {"link": link, "snapshot": snap}, f"Linked {link.get('path') or link['file']} (snapshot {snap['id']}).")
    elif args.action == "snapshot":
        link = None if args.path else artifacts.find_link(data_dir, handle, target, owner.get("belongs"))
        path = args.path or (link["path"] if link else args.code_file if meta.get("active") else None)
        if not path:
            raise training.NotFoundError("no file passed and none linked for this target; pass FILE or run `gitgud code link FILE`")
        snap, dup = artifacts.snapshot_code(data_dir, handle, target, path, now, label=args.label, phase=args.phase,
                                            trigger="manual", submission_id=args.submission_id, protected=protected)
        snap = snapshot_shown(snap)
        emit_line(args, {"snapshot": snap, "duplicate": dup},
                  f"Snapshot {snap['id']} ({snap['label']}, {snap['submission_association']}).")
    else:
        if target["kind"] == "mashup":
            default_ok = bool(meta["report"] and not meta["report"].get("finished"))
            stems = (f"{target['mashup_id']}/{target['letter']}", target["letter"])
        else:
            default_ok = bool(meta.get("active"))
            stems = tuple(dict.fromkeys(f"{p['contestId']}{p['index']}" for p in (meta.get("problem"), target["problem"])
                                        if p and "contestId" in p))
        found = artifacts.code_context(
            data_dir, handle, target, code_dir=args.code_dir, code_file=args.code_file, stems=stems, default_ok=default_ok,
            blind=hidden_letter(target, meta, args.show_details), protected=protected, **owner)
        if found["current"] is None and not found["snapshots"]:
            raise training.NotFoundError(found.get("unavailable") or "no code found for this target")
        emit_agent(args, found, lambda _: artifacts.code_document(found))


# --- skill and receiver -------------------------------------------------------------------

def run_skill(args):
    targets = [t.strip() for t in args.target.split(",") if t.strip()] if args.target else None
    if args.action == "snippet":
        text = skill.snippet()
        if args.format == "json":
            print(json.dumps({"snippet": text}, indent=2, ensure_ascii=False))
        else:
            print(text)
        return
    if args.action == "status":
        data = skill.status(targets=targets, custom_dir=args.custom_dir)
        emit_agent(args, data, lambda _: skill.status_document(data))
        return
    if args.action == "install":
        data = skill.install(targets=targets, custom_dir=args.custom_dir, copy=args.copy, force=args.force)
        emit_agent(args, data, lambda _: skill.install_document(data))
        if data["conflicts"]:
            raise training.ValidationError("one or more targets had conflicts and were not overwritten; see the reasons above")
        return
    data = skill.uninstall(targets=targets, custom_dir=args.custom_dir, force=args.force)
    emit_agent(args, data, lambda _: skill.uninstall_document(data))


def run_receiver(args):
    base = Path(core.CONFIG_FILE).parent
    where = base, base.parent / "systemd" / "user"  # where systemd looks for the user's services
    if args.action == "install":
        data = receiver.install(*where, core.cache_dir(), new_key=args.new_key, run=receiver.systemctl, probe=receiver.check)
        emit_agent(args, data, lambda _: receiver.install_document(data))
    elif args.action == "uninstall":
        data = receiver.uninstall(*where, run=receiver.systemctl)
        emit_agent(args, data, lambda _: receiver.uninstall_document(data))
    else:
        data = receiver.status(*where, probe=receiver.check)
        emit_agent(args, data, lambda _: receiver.status_document(data))
