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
    if getattr(args, "format", None) == "json":
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return
    core.show_report(args, build_doc)


def read_json_input(args):
    if getattr(args, "json_stdin", False):
        raw = sys.stdin.read()
    elif getattr(args, "json_file", None):
        try:
            raw = Path(args.json_file).expanduser().read_text(encoding="utf-8")
        except OSError as error:
            raise training.NotFoundError(f"could not read {args.json_file}: {error}") from error
    else:
        return None
    try:
        data = json.loads(raw)
    except ValueError as error:
        raise training.ValidationError(f"invalid JSON input: {error}") from error
    if not isinstance(data, dict):
        raise training.ValidationError("JSON input must be a JSON object")
    return data


def read_clipboard():
    for cmd in (["wl-paste", "--no-newline"], ["xclip", "-selection", "clipboard", "-o"],
                ["xsel", "--clipboard", "--output"], ["pbpaste"]):
        if shutil.which(cmd[0]):
            result = subprocess.run(cmd, capture_output=True, text=True)
            if result.returncode == 0:
                return result.stdout
    raise training.NotFoundError("no clipboard tool found (install wl-paste, xclip, xsel or pbpaste, or use --stdin/--file)")


def load_offline_state(args):
    """Load local caches and durable stores without contacting Codeforces."""
    handle = args.handle.lower()
    catalog = core.load_json(core.CATALOG_CACHE)
    problemset = catalog.get("problemset") or {"problems": [], "problemStatistics": []}
    contests = catalog.get("contests", [])
    contest_by_id = core.index_contests(contests)
    user = core.load_user(core.load_cache()[0], handle)
    history = mashup.History(core.data_dir() / "mashups.json")
    records = history.for_handle(handle)
    tracker = training.Tracker(user["training"], problemset.get("problems", []), contest_by_id,
                               lambda p: core.problem_identity(p, contest_by_id), core.now_ts())
    mashup.apply_history(tracker, records, handle)
    notebook = core.open_notebook(handle)[1]
    return catalog, user, tracker, history, records, notebook


def resolve_cli_target(args, user, tracker, records):
    """Resolve target flags (--mashup/--problem/--session, else active session) into (target_dict, meta).

    `--problem REF` means the practice session on that problem when there is one (the active one, else the
    latest), so whatever is recorded that way lands where plain `gitgud hint` / `gitgud code` would put it.
    """
    handle = args.handle.lower()
    if getattr(args, "mashup_selector", None):
        record = digest.resolve_mashup(records, handle, args.mashup_selector, tracker)
        if not args.problem:
            raise training.ValidationError("specify the mashup problem letter with --problem LETTER")
        letter = args.problem.strip().upper()
        if letter not in [p["letter"] for p in record["manifest"]["problems"]]:
            raise training.NotFoundError(f"mashup {record['manifest']['id']} has no problem {letter}")
        target = {"kind": "mashup", "mashup_id": record["manifest"]["id"], "letter": letter}
        return target, target_meta(target, user, tracker, records, handle)
    if getattr(args, "session_id", None):
        sid = args.session_id
        session = next((s for s in tracker.data["sessions"] if s["id"] == sid), None)
        if session is None:
            matches = [s for s in tracker.data["sessions"] if len(sid) >= 6 and s["id"].startswith(sid)]
            if len(matches) == 1:
                session = matches[0]
            elif len(matches) > 1:
                raise training.ValidationError(f"session ID prefix {sid!r} is ambiguous")
            else:
                raise training.NotFoundError(f"no session matching {sid!r}")
        target = session_target(session)
        return target, target_meta(target, user, tracker, records, handle)
    if getattr(args, "problem", None):
        try:
            p = tracker.problem_by_code(*parse_problem_ref(args.problem))
        except argparse.ArgumentTypeError as error:
            raise training.ValidationError(str(error)) from error
        found = tracker.sessions_on(p)
        current = (user.get("active") or {}).get("session_id")
        target = (session_target(next((s for s in found if s["id"] == current), found[-1])) if found
                  else {"kind": "problem", "problem": {f: p[f] for f in ("contestId", "index", "name") if p.get(f)}})
        return target, {**target_meta(target, user, tracker, records, handle), "problem": p,
                        "session_ids": {s["id"] for s in found}}
    active = user.get("active")
    if active and active.get("session_id"):
        target = {"kind": "session", "session_id": active["session_id"], "problem": active}
        return target, target_meta(target, user, tracker, records, handle)
    raise training.NotFoundError("no active problem; pass --session ID, --problem REF or --mashup SELECTOR --problem LETTER")


def session_target(session):
    return {"kind": "session", "session_id": session["id"], "problem": session["problem"]}


def target_meta(target, user, tracker, records, handle):
    """What is known locally about a target, also one given in a JSON payload: its session as the synced
    submissions have it ("active" if it is the current one), or its mashup record, report and letter."""
    if target.get("kind") == "mashup":
        record = next((r for r in records if r["manifest"]["id"] == target.get("mashup_id")), None)
        return {"record": record, "report": record and record["reports"].get(handle), "letter": target.get("letter")}
    if target.get("kind") != "session":
        return {"problem": target.get("problem")}
    active = user.get("active") or {}
    session = next((s for s in tracker.data["sessions"] if s["id"] == target.get("session_id")), None)
    is_active = bool(active) and active.get("session_id") == target.get("session_id")
    if session is None and is_active:
        session = {"id": active["session_id"], "problem": active, "started_at": active.get("picked_at", core.now_ts()),
                   "status": "active"}
    return {"session": tracker.live_session(session), "active": is_active} if session else {}


def solved_target(meta, tracker, handle):
    """Whether the synced submissions have an AC on a target (see target_meta)."""
    if meta.get("session"):
        return meta["session"]["status"] in ("solved", "already_solved", "logged") or bool(meta["session"].get("solved_at"))
    report = meta.get("report")
    if meta.get("record"):
        return bool(report) and (report["problems"].get(meta["letter"], {}).get("solved", False) or bool(
            mashup_report.upsolves(meta["record"], report, tracker)["letters"].get(meta["letter"], {}).get("solved_at")))
    p = meta.get("problem")
    return bool(p) and tracker.identify(p) in tracker.first_accepts()


def inferred_phase(meta, tracker, handle):
    """The phase of help given now: help after the AC never made the solve easier."""
    if solved_target(meta, tracker, handle):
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


def hidden_statement(records, handle, show_details):
    """key -> whether a cached statement's title would name a blind letter's original problem. A Gym page
    that no saved mashup claims may be one that isn't attached yet."""
    def hidden(key):
        kind, owner, _ = key.split("_")
        if kind == "cf":
            return False
        record = next((r for r in records if owner in (r["manifest"]["id"], str(r["contest_id"]))), None)
        finished = record is None or bool((record["reports"].get(handle) or {}).get("finished"))
        return not (show_details and finished)
    return hidden


def refresh_mashups(args, history, records, tracker):
    """`digest --mashup SELECTOR --refresh`: sync the mashup the selector means. What it means can depend on
    results that aren't synced yet (a contest that just ended), so for latest-started / latest-finished /
    upsolving the ones without a final report are tried first, newest first, past any that was never
    started, until one matches. Returns what couldn't be synced, for freshness.unavailable: saved results
    are still worth showing, as long as it says that they are old."""
    handle = args.handle.lower()
    selector = args.mashup_selector.strip().lower()
    failed, synced, api = {}, set(), None

    def sync(record):
        nonlocal api
        mid = record["manifest"]["id"]
        if mid in synced or mid in failed:
            return
        try:
            api = api or remember_gym_list(core.private_api(not args.no_progress))
            mashup_cli.sync_mashup_report(args, history, record, api)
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


def refresh_contest(args, tracker, notebook):
    """`digest --vc / --live CONTEST --refresh`: bring that report up to date, as `gitgud vc` / `gitgud live` do, but
    without closing a solved active problem. Returns what couldn't be synced, if an older report or notes on the contest (see
    ContestNotes.without_report) can be shown. Without either it raises, and "you didn't take part" isn't the same error as
    "Codeforces didn't answer"."""
    kind, wanted = ("virtual", args.vc_contest_id) if args.vc_contest_id is not None else ("live", args.live_contest_id)
    said, contest_id = [], None if wanted == "latest" else wanted
    if virtual.sync_contests(tracker, args.handle, core.get_json, os.path.dirname(core.USER_CACHE), kind, contest_id, limit=1,
                             verbose=not args.no_progress, say=said.append):
        return []
    saved = any(wanted in ("latest", r["contestId"]) for r in virtual.saved_reports(tracker.data, kind))
    if not saved and not contest_notes.ContestNotes(notebook, kind).without_report(tracker, contest_id):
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


def run_digest(args):
    handle = args.handle.lower()
    mode = "cached"
    unavailable = []
    if args.include_statement and getattr(args, "statement_inbox", None):
        inbox = Path(args.statement_inbox).expanduser()
        if inbox.is_dir():
            ingested = artifacts.ingest_inbox(core.cache_dir(), inbox, core.now_ts())
            for bad in ingested["invalid"]:
                unavailable.append({"component": f"statement_inbox:{bad['file']}", "reason": bad["reason"],
                                    "recovery": "re-capture the statement from Codeforces"})
    catalog, user, tracker, history, records, notebook = load_offline_state(args)
    if args.refresh:
        try:
            problemset, contests = core.load_catalog(not args.no_progress, refresh=args.refresh_catalog)
            contest_by_id = core.index_contests(contests)
            cache, read, user, tracker = core.sync_tracker(args, handle, problemset, contest_by_id, records)
            try:
                if args.vc_contest_id is not None or args.live_contest_id is not None:
                    unavailable += refresh_contest(args, tracker, notebook)
            finally:
                core.save_cache(cache, read)  # the submissions are news, whatever became of the contest
        except (requests.RequestException, RuntimeError, ValueError) as error:
            if isinstance(error, training.GitgudError):
                raise
            raise training.ApiError(str(error)) from error
        catalog = core.load_json(core.CATALOG_CACHE)
        if args.mashup_selector:
            unavailable += refresh_mashups(args, history, records, tracker)
            records = history.for_handle(handle)
            mashup.apply_history(tracker, records, handle)
        mode = "refreshed"

    coach_store = coach.load_store(core.coaching_file()) if args.coaching else None
    hint_store = hints.load_store(core.hints_file())
    cdata = virtual.ContestData(os.path.dirname(core.USER_CACHE),
                                core.get_json if args.refresh else mashup_cli.saved_only, not args.no_progress)
    env = {
        "handle": handle, "now": core.now_ts(), "user": user, "tracker": tracker, "notebook": notebook,
        "mashup_records": records, "coach_store": coach_store, "hint_store": hint_store,
        "catalog_updated_at": catalog.get("updated_at"), "submissions_last_checked": user.get("submissions_synced_at"),
        "cache_dir": core.cache_dir(), "data_dir": core.data_dir(), "benchmark_range": args.benchmark_range,
        "min_rating": args.min_rating, "max_rating": args.max_rating, "training_window": args.training_window,
        "code_dir": getattr(args, "code_dir", None), "code_file": getattr(args, "code_file", None),
        "protected": core.protected_dirs(), "contest_data": cdata,
    }
    if args.current:
        scope, problem_ref = "current", None
    elif args.mashup_selector:
        scope, problem_ref = "mashup", args.problem
    elif args.session_id:
        scope, problem_ref = "session", None
    elif args.vc_contest_id is not None:
        scope, problem_ref = "vc", None
    elif args.live_contest_id is not None:
        scope, problem_ref = "live", None
    elif args.problem:
        try:
            problem_ref = parse_problem_ref(args.problem)
        except argparse.ArgumentTypeError as error:
            raise training.ValidationError(str(error)) from error
        scope = "problem"
    else:
        scope, problem_ref = "overview", None
    payload = digest.build_digest(
        env, scope=scope, days=args.days, limit=args.limit,
        mashup_selector=args.mashup_selector, problem_ref=problem_ref,
        session_id=args.session_id, contest_id=args.vc_contest_id if scope == "vc" else args.live_contest_id,
        include_code=args.include_code, include_statement=args.include_statement,
        include_benchmark=bool(args.benchmark), include_coaching=args.coaching, show_details=args.show_details,
        show_topics=args.show_topics, mode=mode, unavailable=unavailable,
    )
    emit_agent(args, payload, lambda terminal: digest.digest_document(payload, terminal=terminal))


def coaching_filter(args, user, tracker, records):
    """How `gitgud coach` and `gitgud hint` may show their records. The commands that write show the whole record they
    changed, which another agent may have started, so they need it as much as the ones that read."""
    return digest.SpoilerFilter(records, args.handle.lower(), tracker, user.get("active"), args.show_details, args.show_topics)


def run_coach(args):
    handle = args.handle.lower()
    now = core.now_ts()
    tokens = args.action or ["summary"]
    head = tokens[0]
    cpath = core.coaching_file()
    _, user, tracker, _, records, _ = load_offline_state(args)
    shown = coaching_filter(args, user, tracker, records)

    def build_source(payload):
        src = dict(payload.get("source") or {}) if isinstance(payload.get("source"), dict) else {}
        if args.source_agent:
            src["agent"] = args.source_agent
        if args.source_model:
            src["model"] = args.source_model
        if src:
            payload["source"] = src

    def build_horizon(payload):
        if args.horizon_mashups:
            payload["horizon"] = {"kind": "mashups", "target_count": args.horizon_mashups}
        elif args.horizon_sessions:
            payload["horizon"] = {"kind": "sessions", "target_count": args.horizon_sessions}
        elif args.horizon_days:
            payload["horizon"] = {"kind": "days", "target_days": args.horizon_days}

    if head == "review":
        if len(tokens) != 2 or tokens[1] != "add":
            raise training.ValidationError("usage: gitgud coach review add [--json-stdin | --json-file FILE | --summary ...]")
        payload = read_json_input(args) or {}
        if args.summary:
            payload["summary"] = args.summary
        if args.scope:
            payload["scope"] = {"kind": args.scope, **({"label": args.scope_label} if args.scope_label else {})}
        elif "scope" not in payload:
            payload["scope"] = {"kind": "general", **({"label": args.scope_label} if args.scope_label else {})}
        if args.fact:
            payload.setdefault("facts", []).extend(args.fact)
        if args.interpretation:
            payload.setdefault("interpretations", []).extend(args.interpretation)
        if args.recommendation:
            payload.setdefault("recommendations", []).extend(args.recommendation)
        if args.idempotency_key:
            payload["idempotency_key"] = args.idempotency_key
        build_source(payload)
        saved, dup = coach.add_review(cpath, handle, payload, now)
        saved = shown.record(saved)
        out = {"review": saved, "duplicate": dup}
        emit_agent(args, out, lambda _: coach.item_document("review", saved))
        return

    if head == "objective":
        if len(tokens) < 2:
            raise training.ValidationError("usage: gitgud coach objective <add|evaluate|update|sessions> ...")
        sub = tokens[1]
        if sub == "add":
            if len(tokens) != 2:
                raise training.ValidationError("usage: gitgud coach objective add [--json-stdin | --title ... --intervention ...]")
            payload = read_json_input(args) or {}
            if args.title:
                payload["title"] = args.title
            if args.description:
                payload["description"] = args.description
            if args.intervention:
                payload["intervention"] = args.intervention
            if args.success_criteria:
                payload["success_criteria"] = args.success_criteria
            if args.origin_review:
                payload["origin_review_id"] = args.origin_review
            if args.status:
                payload["status"] = args.status
            if args.agree:
                payload["agreed_by_user"] = True
                payload.setdefault("status", "active")
            if args.idempotency_key:
                payload["idempotency_key"] = args.idempotency_key
            build_horizon(payload)
            build_source(payload)
            saved, dup = coach.add_objective(cpath, handle, payload, now)
            saved = shown.record(saved)
            out = {"objective": saved, "duplicate": dup}
            emit_agent(args, out, lambda _: coach.item_document("objective", saved))
            return
        if len(tokens) != 3:
            raise training.ValidationError(f"usage: gitgud coach objective {sub} OBJECTIVE_ID")
        obj_id = tokens[2]
        if sub == "evaluate":
            payload = read_json_input(args) or {}
            if args.verdict:
                payload["verdict"] = args.verdict
            if args.summary:
                payload["summary"] = args.summary
            if args.fact:
                payload.setdefault("facts", []).extend(args.fact)
            if args.interpretation:
                payload["interpretation"] = "; ".join(args.interpretation)
            if args.status:
                payload["new_status"] = args.status
            if args.agree:
                payload["agreed_by_user"] = True
            if args.conclusion:
                payload["conclusion"] = args.conclusion
            if args.follow_up:
                payload["follow_up"] = args.follow_up
            if args.idempotency_key:
                payload["idempotency_key"] = args.idempotency_key
            build_source(payload)
            saved, dup = coach.evaluate_objective(cpath, handle, obj_id, payload, now)
            saved = shown.record(saved)
            out = {"objective_id": obj_id, "evaluation": saved, "duplicate": dup}
            emit_agent(args, out, lambda _: coach.item_document("evaluation", {**saved, "objective_id": obj_id}))
            return
        if sub == "update":
            payload = read_json_input(args) or {}
            if args.status:
                payload["status"] = args.status
            if args.agree:
                payload["agreed_by_user"] = True
            if args.title:
                payload["title"] = args.title
            if args.description:
                payload["description"] = args.description
            if args.intervention:
                payload["intervention"] = args.intervention
            if args.success_criteria:
                payload["success_criteria"] = args.success_criteria
            if args.reason:
                payload["reason"] = args.reason
            if args.conclusion:
                payload["conclusion"] = args.conclusion
            build_horizon(payload)
            saved = shown.record(coach.update_objective(cpath, handle, obj_id, payload, now))
            emit_agent(args, {"objective": saved}, lambda _: coach.item_document("objective", saved))
            return
        if sub == "sessions":
            store = shown.store(coach.load_store(cpath), handle)
            kind, obj = coach.find_item(store, handle, obj_id)
            if kind != "objective":
                raise training.ValidationError(f"{obj_id} is a {kind}, not an objective")
            prog = coach.objective_progress(obj, coach.finished_sessions(tracker.practice_sessions()),
                                            coach.finished_mashups(records, handle), now, user.get("created_at"))
            full = {**obj, "progress": prog}
            emit_agent(args, {"objective_id": obj_id, "title": obj["title"], "progress": prog},
                       lambda _: coach.evidence_document(full))
            return
        raise training.ValidationError(f"unknown objective action {sub!r}")

    # Read-only coach queries
    store = shown.store(coach.load_store(cpath), handle)
    fin_s = coach.finished_sessions(tracker.practice_sessions())
    fin_m = coach.finished_mashups(records, handle)
    played = {"contests": coach.played_contests(tracker.data["virtual_reports"].values()),
              "live": coach.played_contests(tracker.data["live_reports"].values())}

    if head == "summary":
        data = coach.coaching_summary(store, handle, fin_s, fin_m, now, user.get("created_at"), **played)
        emit_agent(args, data, lambda _: coach.summary_document(data))
    elif head == "history":
        reviews = coach.list_reviews(store, handle, days=args.days, limit=args.limit, now=now,
                                     theme=args.theme, problem=args.problem, mashup_id=args.mashup_id)
        emit_agent(args, {"reviews": reviews}, lambda _: coach.reviews_document(reviews))
    elif head == "show":
        if len(tokens) != 2:
            raise training.ValidationError("usage: gitgud coach show ID")
        kind, item = coach.find_item(store, handle, tokens[1])
        if kind == "objective":
            item = {**item, "progress": coach.objective_progress(item, fin_s, fin_m, now, user.get("created_at"))}
        emit_agent(args, {"kind": kind, kind: item}, lambda _: coach.item_document(kind, item))
    elif head == "objectives":
        status_filter = "all" if args.all_objectives else ("active" if args.active else ("proposed" if args.proposed else args.status))
        objs = coach.list_objectives(store, handle, fin_s, fin_m, now, status=status_filter, due_only=args.due,
                                     log_since=user.get("created_at"))
        emit_agent(args, {"objectives": objs}, lambda _: coach.objectives_document(objs))
    elif head == "patterns":
        pats = coach.recurring_patterns(store, handle, limit=args.limit, events=coach.Events(fin_s, fin_m, **played))
        emit_agent(args, {"patterns": pats}, lambda _: coach.patterns_document(pats))
    else:
        raise training.ValidationError(f"unknown coach action {head!r}")


def run_hint(args):
    handle = args.handle.lower()
    now = core.now_ts()
    hpath = core.hints_file()
    _, user, tracker, _, records, _ = load_offline_state(args)
    shown = coaching_filter(args, user, tracker, records)

    def public(hint):
        return shown.hint(hints.public_hint(hint, show_details=args.show_details, blind=(hint["target"]["kind"] == "mashup")))

    if args.action == "track":
        since = hints.start_tracking(hpath, handle, now)
        emit_agent(args, {"tracking_since": since}, lambda _: [render.para(f"Hint tracking active since {training.date_label(since)}.")])
        return
    if args.action == "show":
        store = hints.load_store(hpath)
        found = next((h for h in hints.mine(store, handle)["hints"] if h["id"] == args.hint_id), None)
        if not found:
            raise training.NotFoundError(f"no hint {args.hint_id!r}")
        pub = public(found)
        emit_agent(args, {"hint": pub}, lambda _: hints.hint_document(pub))
        return
    if args.action == "evaluate":
        verdict = None if args.clear else ("helpful" if args.helpful else ("unhelpful" if args.unhelpful else "too_revealing"))
        saved = hints.evaluate_hint(hpath, handle, args.hint_id, verdict, args.eval_note, now)
        pub = public(saved)
        emit_agent(args, {"hint": pub}, lambda _: hints.hint_document(pub))
        return
    if args.action == "confirm-independent":
        if args.mashup_selector or args.session_id or args.problem:
            target, meta = resolve_cli_target(args, user, tracker, records)
        else:  # the active problem once its AC is synced, else the last solve: never one still open
            active = next((s for s in map(tracker.live_session, tracker.data["sessions"])
                           if s["id"] == (user.get("active") or {}).get("session_id") and s.get("solved_at")), None)
            session = active or tracker.last_closed(("solved",))
            if session is None:
                raise training.NotFoundError("no solved problem to confirm (after an AC, run `gitgud done` first)")
            target, meta = session_target(session), {"session": session}
        if not solved_target(meta, tracker, handle):
            raise training.ValidationError(f"can't confirm independent: there is no Accepted on {hints.where({'target': target})} "
                                           "in the synced submissions (if there is one, run `gitgud done` or "
                                           "`gitgud digest --refresh` first)")
        saved, dup = hints.confirm_independent(hpath, handle, target, now, meta.get("session"), tracker.identify)
        emit_agent(args, {"confirmation": saved, "duplicate": dup},
                   lambda _: [render.para(f"Confirmed independent solve on {hints.where({'target': target})}.")])
        return
    if args.action == "record":
        payload = read_json_input(args) or {}
        if args.level is not None:
            payload["level"] = args.level
        if args.category and "category" not in payload:
            payload["category"] = args.category
        if args.text is not None:
            payload["text"] = args.text
        elif args.stdin:
            payload["text"] = sys.stdin.read()
        if args.idempotency_key:
            payload["idempotency_key"] = args.idempotency_key
        if args.code_snapshot:
            payload["code_snapshot_id"] = args.code_snapshot
        src = dict(payload.get("source") or {}) if isinstance(payload.get("source"), dict) else {}
        if args.source_agent:
            src["agent"] = args.source_agent
        if args.source_model:
            src["model"] = args.source_model
        if src:
            payload["source"] = src
        if "target" not in payload:
            payload["target"], meta = resolve_cli_target(args, user, tracker, records)
        else:
            payload["target"] = hints.parse_target(payload["target"])
            meta = target_meta(payload["target"], user, tracker, records, handle)
            if meta.get("session"):  # with its problem, which the hint has to name once the cache is gone
                payload["target"] = session_target(meta["session"])
        # Infer phase and elapsed_seconds cleanly when omitted
        if args.phase:
            payload["phase"] = args.phase
            payload["phase_inferred"] = False
        elif "phase" not in payload:
            payload.update(phase=inferred_phase(meta, tracker, handle), phase_inferred=True)
        if "elapsed_seconds" not in payload:
            if "session" in meta and isinstance(meta["session"].get("started_at"), int):
                payload["elapsed_seconds"] = max(0, now - meta["session"]["started_at"])
            elif "report" in meta and meta["report"] and isinstance(meta["report"].get("started_at"), int):
                payload["elapsed_seconds"] = max(0, now - meta["report"]["started_at"])
        saved, dup = hints.record_hint(hpath, handle, payload, now)
        artifacts.maybe_auto_snapshot(
            core.data_dir(), handle, saved["target"], trigger="hint", phase=saved["phase"], now=now,
            code_file=getattr(args, "code_file", None) if meta.get("active") else None, protected=core.protected_dirs(),
            **code_owner(payload["target"], meta, tracker),
        )
        pub = public(saved)
        emit_agent(args, {"hint": pub, "duplicate": dup}, lambda _: hints.hint_document(pub))
        return

    # list
    store = hints.load_store(hpath)
    mid = None
    letter = None
    if args.mashup_selector:
        rec = digest.resolve_mashup(records, handle, args.mashup_selector, tracker)
        mid = rec["manifest"]["id"]
        letter = args.problem.upper() if args.problem else None
    found = hints.find_hints(store, handle, mashup_id=mid, letter=letter, phase=args.phase, days=args.days, now=now)
    if args.session_id and not args.mashup_selector:
        found = hints.of_session(found, resolve_cli_target(args, user, tracker, records)[1]["session"], tracker.identify)
    if args.problem and not args.mashup_selector:
        try:
            cid, index = parse_problem_ref(args.problem)
        except argparse.ArgumentTypeError as error:
            raise training.ValidationError(str(error)) from error
        found = hints.for_problem(found, tracker.problem_by_code(cid, index), tracker.identify)
    pub_list = [public(h) for h in found]
    assist = hints.assistance_stats(tracker.practice_sessions(), store, handle, tracker.identify)
    emit_agent(args, {"hints": pub_list, "assistance": assist}, lambda _: hints.hints_document(pub_list, assist))


def run_statement(args):
    handle = args.handle.lower()
    now = core.now_ts()
    _, user, tracker, _, records, _ = load_offline_state(args)
    hidden = hidden_statement(records, handle, args.show_details)

    def report(key, saved, status, reason):
        out = {"statement": artifacts.public_statement(saved, blind=hidden(key)), "status": status,
               **({"reason": reason} if reason else {})}
        emit_agent(args, out, lambda _: [render.para(f"Statement {key}: {status}{f' ({reason})' if reason else ''}.")])

    def report_several(res):
        emit_agent(args, res, lambda _: [
            render.para("Imported: " + ", ".join(f"{len(res[name])} {name}" for name in res) + "."),
            *([render.items([f"{item.get('key') or item['file']}: {item['reason']}"
                             for item in res["skipped"] + res["invalid"]])] if res["skipped"] or res["invalid"] else [])])

    if args.action == "list":
        listing = artifacts.list_statements(core.cache_dir(), hidden)
        emit_agent(args, {"statements": listing}, lambda _: artifacts.statements_document(listing))
        return

    if args.action == "import":
        src = args.path or getattr(args, "statement_inbox", None)
        if not src:
            raise training.ValidationError("pass a captured file/directory or configure --statement-inbox")
        p = Path(src).expanduser()
        if p.is_dir():
            report_several(artifacts.ingest_inbox(core.cache_dir(), p, now))
            return
        if not p.is_file():
            raise training.NotFoundError(f"no such file or directory: {p}")
        captures = artifacts.captures_in(p.read_text(encoding="utf-8"))
        if len(captures) != 1:
            report_several(artifacts.save_captures(core.cache_dir(), captures, "file", now))
            return
        capture = artifacts.parse_capture(captures[0])
        key = artifacts.capture_key(capture)
        report(key, *artifacts.save_statement(core.cache_dir(), key, capture, "file", now))
        return

    if args.action == "save":
        raw = None
        method = "manual"
        if args.source_file or args.path:
            fp = Path(args.source_file or args.path).expanduser()
            if not fp.is_file():
                raise training.NotFoundError(f"no such file: {fp}")
            raw = fp.read_text(encoding="utf-8")
            method = "file"
        elif args.clipboard:
            raw = read_clipboard()
            method = "clipboard"
        elif args.stdin:
            raw = sys.stdin.read()
            method = "stdin"
        else:
            raise training.ValidationError("provide statement input via --file PATH, --stdin, or --clipboard")
        # Accept either userscript JSON capture or plain Markdown text
        stripped = raw.strip()
        if stripped.startswith("{"):
            captures = artifacts.captures_in(stripped)
            if len(captures) != 1:  # a page with every problem: each says which one it is
                if args.mashup_selector or args.problem or args.session_id:
                    raise training.ValidationError("this has the statements of several problems; save it without --problem, --mashup or --session")
                report_several(artifacts.save_captures(core.cache_dir(), captures, method, now))
                return
            capture = artifacts.parse_capture(captures[0])
        else:
            capture = {"target": None, "title": args.title or "", "time_limit": "", "memory_limit": "",
                       "statement_markdown": stripped, "input_spec": "", "output_spec": "",
                       "samples": [], "notes_section": "", "warnings": [],
                       "flags": {"has_images": False, "image_urls": [], "is_interactive": False, "incomplete": not bool(stripped)},
                       "source_url": None, "captured_at": now}
        if args.mashup_selector or args.problem or args.session_id or capture["target"] is None:
            target, meta = resolve_cli_target(args, user, tracker, records)
            if target["kind"] == "mashup":
                key = artifacts.mashup_key(target["mashup_id"], target["letter"])
            else:
                prob = meta.get("problem") or target["problem"]  # the code that was typed, else the session's
                key = artifacts.problem_key(prob["contestId"], prob["index"])
        else:
            key = artifacts.capture_key(capture)
        report(key, *artifacts.save_statement(core.cache_dir(), key, capture, method, now))
        return

    # show
    if getattr(args, "statement_inbox", None):
        inbox = Path(args.statement_inbox).expanduser()
        if inbox.is_dir():
            artifacts.ingest_inbox(core.cache_dir(), inbox, now)
    target, meta = resolve_cli_target(args, user, tracker, records)
    blind = False
    if target["kind"] == "mashup":
        rec = meta["record"]
        rep = meta.get("report")
        finished = bool(rep and rep.get("finished"))
        blind = not (finished and args.show_details)
        orig = mashup.source_problems(rec, tracker.by_code).get(target["letter"]) if (finished and args.show_details) else None
        stmt = artifacts.statement_for_mashup(core.cache_dir(), target["mashup_id"], target["letter"],
                                              gym_id=rec.get("contest_id"), original=orig)
    else:
        stmt = next((found for p in (meta.get("problem"), target["problem"]) if p and (
            found := artifacts.statement_for_problem(core.cache_dir(), p["contestId"], p["index"]))), None)
    if stmt is None:
        raise training.NotFoundError("no cached statement for this target; capture it with gitgud-statement.user.js or `gitgud statement save`")
    pub = artifacts.public_statement(stmt, blind=blind, show_details=args.show_details)
    emit_agent(args, {"statement": pub}, lambda _: artifacts.statement_document(pub))


def run_code(args):
    handle = args.handle.lower()
    now = core.now_ts()
    _, user, tracker, _, records, _ = load_offline_state(args)

    def hide(target):
        return hidden_letter(target, target_meta(target, user, tracker, records, handle), args.show_details)

    if args.action == "list":
        saved = artifacts.mine(artifacts.load_code_store(artifacts.code_path(core.data_dir())), handle)
        links, snaps = list(saved["links"].values()), saved["snapshots"]
        if args.mashup_selector or args.problem or args.session_id:
            target, meta = resolve_cli_target(args, user, tracker, records)
            belongs = code_owner(target, meta, tracker).get("belongs") or artifacts.same_target(target)
            links, snaps = ([item for item in group if belongs(item["target"])] for group in (links, snaps))
        links = [artifacts.public_link(link, hide(link["target"])) for link in links]
        snaps = [artifacts.public_snapshot(snap, hide(snap["target"])) for snap in snaps]
        emit_agent(args, {"links": links, "snapshots": snaps},
                   lambda _: artifacts.links_document(links) + artifacts.snapshots_document(snaps))
        return

    if args.action == "show" and args.snapshot_id:
        saved = artifacts.mine(artifacts.load_code_store(artifacts.code_path(core.data_dir())), handle)
        snap = next((s for s in saved["snapshots"] if s["id"] == args.snapshot_id), None)
        if not snap:
            raise training.NotFoundError(f"no snapshot {args.snapshot_id!r}")
        out = {**artifacts.public_snapshot(snap, hide(snap["target"])),
               "text": artifacts.snapshot_text(core.data_dir(), snap["sha256"])}
        emit_agent(args, {"snapshot": out}, lambda _: artifacts.snapshot_blocks(out, level=1))
        return

    target, meta = resolve_cli_target(args, user, tracker, records)
    owner = code_owner(target, meta, tracker)
    if args.action == "link":
        link = artifacts.link_code(core.data_dir(), handle, target, args.path, now, protected=core.protected_dirs())
        snap, _ = artifacts.snapshot_code(core.data_dir(), handle, target, args.path, now,
                                          label="current", phase=args.phase, trigger="link", protected=core.protected_dirs())
        link, snap = artifacts.public_link(link, hide(target)), artifacts.public_snapshot(snap, hide(target))
        emit_agent(args, {"link": link, "snapshot": snap},
                   lambda _: [render.para(f"Linked {link.get('path') or link['file']} (snapshot {snap['id']}).")])
        return

    if args.action == "snapshot":
        file_path = args.path
        if not file_path:
            existing = artifacts.find_link(core.data_dir(), handle, target, owner.get("belongs"))
            file_path = existing["path"] if existing else (getattr(args, "code_file", None) if meta.get("active") else None)
        if not file_path:
            raise training.NotFoundError("no file passed and none linked for this target; pass FILE or run `gitgud code link FILE`")
        snap, dup = artifacts.snapshot_code(core.data_dir(), handle, target, file_path, now,
                                            label=args.label, phase=args.phase, trigger="manual",
                                            submission_id=args.submission_id, protected=core.protected_dirs())
        snap = artifacts.public_snapshot(snap, hide(target))
        emit_agent(args, {"snapshot": snap, "duplicate": dup},
                   lambda _: [render.para(f"Snapshot {snap['id']} ({snap['label']}, {snap['submission_association']}).")])
        return

    # show
    if target["kind"] == "mashup":
        default_ok = bool(meta["report"] and not meta["report"].get("finished"))
        stems = (f"{target['mashup_id']}/{target['letter']}", target["letter"])
    else:
        default_ok = bool(meta.get("active"))
        stems = tuple(dict.fromkeys(f"{p['contestId']}{p['index']}" for p in (meta.get("problem"), target["problem"])
                                    if p and "contestId" in p))
    ctx = artifacts.code_context(
        core.data_dir(), handle, target, code_dir=getattr(args, "code_dir", None),
        code_file=getattr(args, "code_file", None), stems=stems, default_ok=default_ok,
        blind=hide(target), protected=core.protected_dirs(), **owner,
    )
    if ctx["current"] is None and not ctx["snapshots"]:
        raise training.NotFoundError(ctx.get("unavailable") or "no code found for this target")
    emit_agent(args, ctx, lambda _: artifacts.code_document(ctx))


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
