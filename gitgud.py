#!/usr/bin/env python3
"""gitgud: pick unsolved Codeforces problems and track your practice."""
import os
import random
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import requests

import gitgud_agent_cli as agent_cli
import gitgud_artifacts as artifacts
import gitgud_cli as cli
import gitgud_contest_notes as contest_notes
import gitgud_core as core
import gitgud_hints as hints
import gitgud_mashup as mashup
import gitgud_mashup_cli as mashup_cli
import gitgud_notes as notes
import gitgud_render as render
import gitgud_training as training
import gitgud_virtual as virtual
from gitgud_cli import parse_args

BAR_WIDTH = 24  # the longest bar in `gitgud solved`, in characters


def problem_document(p, show_details=False, show_topics=False):
    """A problem as `next`, `show` and `start` print it: code and title, then aligned facts. The
    link stays whole so terminals can open it; rating and topics only when asked (no spoilers)."""
    round_name = " · ".join(str(part) for part in (p.get("contest"), p.get("year")) if part)
    facts = [("Round", round_name)] if round_name else []
    facts.append(("Link", training.problem_url(p)))
    if show_details:
        facts.append(("Rating", f"{p.get('rating', 'unknown')} · solved by {p.get('solvedCount', 'unknown')}"))
    if show_topics:
        facts.append(("Topics", ", ".join(p.get("tags", [])) or "unknown"))
    return [render.heading(f"{p['contestId']}{p['index']} · {p['name']}", 3), render.fields(facts)]


def print_problem(p, args):
    print(render.terminal(problem_document(p, args.show_details, args.show_topics)))


def print_active(active, args):
    if not active:
        print("No active problem.")
        return
    picked = f" (picked {training.date_label(active['picked_at'])})" if active.get("picked_at") else ""
    print(f"Active problem{picked}:")
    print_problem(active, args)


def counts_table(header, counts, order, terminal, bar_style=None):
    """Counts as a table; the terminal adds a bar scaled to the largest count instead of headers."""
    if not terminal:
        return render.table([(header, "<"), ("Solved", ">")], [[str(label), str(counts[label])] for label in order])
    peak = max(counts.values())
    return render.table([("", ">"), ("", ">"), ("", "<")],
                        [[str(label), str(counts[label]),
                          render.Span("█" * max(1, round(BAR_WIDTH * counts[label] / peak)), bar_style)]
                         for label in order])


def solved_document(tracker, window_days, terminal=False, bar_style=None):
    """`gitgud solved`: every first solo AC, by year, recent month and rating (rating isn't a
    spoiler here: these problems are solved)."""
    cutoff = tracker.now - window_days * training.DAY if window_days else None
    solves = [s for s in tracker.first_accepts().values()
              if cutoff is None or s["creationTimeSeconds"] >= cutoff]
    label = f"last {window_days} days" if window_days else "all time"
    doc = [render.title(f"Solved problems ({label}): {len(solves)}")]
    if not solves:
        return doc
    by_year, by_month, by_rating = Counter(), Counter(), Counter()
    for s in solves:
        when = datetime.fromtimestamp(s["creationTimeSeconds"], timezone.utc)
        by_year[when.year] += 1
        by_month[when.strftime("%Y-%m")] += 1
        by_rating[tracker.enrich(s["problem"]).get("rating")] += 1
    unrated = by_rating.pop(None, 0)
    for name, header, counts, order in (("By year", "Year", by_year, sorted(by_year)),
                                        ("Last 12 active months", "Month", by_month, sorted(by_month)[-12:]),
                                        ("By rating", "Rating", by_rating, sorted(by_rating))):
        if counts:
            doc += [render.heading(name), counts_table(header, counts, order, terminal, bar_style)]
    if unrated:
        doc.append(render.para(f"Unrated (gym, new or special problems): {unrated}"))
    return doc


def pick(args, tracker, unsolved, profile, suggestions, touched):
    """Suggest problems; the first becomes the active one. Returns it (or None).

    The problem most recently given up or skipped is not suggested again right away
    unless nothing else matches.
    """
    pool = unsolved
    previous = tracker.last_closed()
    if previous and previous["status"] in ("given_up", "replaced"):
        last = tracker.identify(previous["problem"])
        pool = [p for p in unsolved if tracker.identify(p) != last] or unsolved
    preferred = [p for p in pool if p["contestId"] in touched] if args.preserve_unseen else []
    selected = []
    for tier in ([preferred, pool] if preferred else [pool]):
        remaining = args.count - len(selected)
        if not remaining:
            break
        used = {tracker.identify(p) for p in selected}
        # Do not suggest both divisions' copies, including when falling back for --count.
        distinct = {}
        for p in tier:
            identity = tracker.identify(p)
            if identity not in used:
                distinct.setdefault(identity, p)
        choices = list(distinct.values())
        if args.smart:
            selected.extend(tracker.choose(choices, remaining, profile, suggestions))
        else:
            selected.extend(random.sample(choices, min(remaining, len(choices))))
    if not selected:
        print("No unsolved problems match your filters.")
        return None

    picked_at = core.now_ts()
    # The profile that asked for the problem is kept with it (active, session, suggestions), so
    # sessions can be told apart by profile later; nothing filters on it.
    chosen_with = {"profile": args.profile} if args.profile else {}
    active = {**selected[0], "picked_at": picked_at, **chosen_with}
    tracker.ensure_session(active)
    suggestions.extend({"picked_at": picked_at, **{f: p[f] for f in ("contestId", "index", "name", "rating")},
                        **chosen_with} for p in selected)
    for p in selected:
        print_problem(p, args)
        print()
    if args.smart and args.show_topics:
        print(render.terminal(training.topics_document(profile, terminal=True)) + "\n")
    print(f"Unsolved problems matching your filters: {len(unsolved)}")
    return active


def run(args):
    """The single flow of every command: sync, close the active problem if it is finished (with
    --notes, a solve noticed by `next` / `start` gets its postmortem right away), then record / report / pick / start depending on
    `args.command`. Offline commands stop before any sync."""
    if args.command in cli.OFFLINE_COMMANDS:
        run_offline(args)
        return
    if args.command in cli.CONTEST_COMMANDS and args.action:
        run_contest_notes(args)
        return
    history = mashup.History(Path(core.NOTES_FILE).with_name("mashups.json"))
    if args.command == "mashup":
        mashup_cli.run_mashup(args, history)
        return
    if args.seed is not None:
        random.seed(args.seed)
    verbose = not args.no_progress
    command = args.command

    problemset, contests = core.load_catalog(verbose, refresh=args.refresh_catalog)
    contest_by_id = core.index_contests(contests)

    records = history.for_handle(args.handle)
    cache, read, user, tracker = core.sync_tracker(args, args.handle, problemset, contest_by_id, records)
    identify = tracker.identify
    solved = set(tracker.first_accepts())

    active = user.get("active")
    active_solved = bool(active) and identify(active) in solved
    close_as = {"give-up": "given_up", "skip": "replaced"}.get(command)
    closed = tracker.update_active(active, already_solved=active_solved, close_as=close_as)
    if active_solved or closed:
        active = None
    # A solve noticed by `next` / `start` is wrapped up before anything new starts: in a terminal
    # with --notes, the postmortem comes right away, before the next problem is picked (`next`
    # then asks whether to pick one at all).
    wrap_up = (closed if args.notes and command in cli.PICKING_COMMANDS and closed
               and closed["status"] == "solved" and notes.interactive() else None)
    if closed:
        if closed["status"] in ("solved", "given_up"):
            artifacts.maybe_auto_snapshot(
                core.data_dir(), args.handle, {"kind": "session", "session_id": closed["id"], "problem": closed["problem"]},
                trigger="done" if closed["status"] == "solved" else "give-up", phase="solving", now=core.now_ts(),
                code_file=getattr(args, "code_file", None), protected=core.protected_dirs(),
                **agent_cli.code_owner(agent_cli.session_target(closed), {"session": closed}, tracker),
            )
        message = training.closing_message(closed)
        if command in ("done", "give-up") and closed["status"] == "solved":
            message = message.split("\n")[0]  # the hint to run `gitgud done` is moot here
        print(message)
    elif close_as and not active:
        print(f"No active problem to {'give up' if command == 'give-up' else 'skip'}.")

    # `done` reports on the last solved or given-up problem even when a new one is active (plain
    # `gitgud` picks one in the run that notices an AC), until you submit to the new one: then
    # `done` must mean that one, which has no Accepted yet.
    previous = None
    if command == "done":
        previous = tracker.last_closed(("solved", "given_up"))
        if active and (tracker.ensure_session(active) or {}).get("attempts"):
            previous = None
    # With --notes, done / give-up end with a postmortem on the problem they report on.
    postmortem = None
    if args.notes and command in ("done", "give-up") and notes.interactive():
        postmortem = closed if command == "give-up" else previous
        if postmortem and postmortem["status"] not in ("solved", "given_up"):
            postmortem = None
    reported = command in ("done", "give-up") and (args.spent is not None or args.felt is not None)

    if command == "done" and active and not (previous and (reported or postmortem)):
        print(f"No Accepted submission on {active['contestId']}{active['index']} yet. "
              "Submit it on Codeforces, then run `gitgud done` again.")
    elif reported:
        if command == "done" or closed:
            print(tracker.record_report(args.spent, args.felt))
    elif command == "done" and not closed and not postmortem:
        print("No active problem; run `gitgud` for one.")

    if command in ("next", "show"):
        _, touched, reserved = mashup.exposure(user, tracker, records)
        unsolved = [p for p in core.build_candidates(problemset, contest_by_id, args)
                    if identify(p) not in solved and not mashup.has_problem(p, reserved, identify)]
    profile = (tracker.topic_profile(args.min_rating, args.max_rating, args.training_window)
               if (command == "next" and args.smart) or command == "topics" else {})

    if wrap_up:
        user["active"] = None
        read = core.save_cache(cache, read)  # the solve is kept whatever happens during the questions
        run_postmortem(args.handle, wrap_up, identify)

    if command == "next":
        if active:
            print("Your current problem (solve it, or run `gitgud give-up` / `gitgud skip`):")
            print_problem(active, args)
            if not active.get("chosen") and identify(active) not in {identify(p) for p in unsolved}:
                print("It doesn't match your current filters (picked with other options or profile?); "
                      "`gitgud skip` replaces it with one that does.")
            reminder = args.notes and core.open_notebook(args.handle)[1].reminder(active, tracker.now, args.note_reminder)
            if reminder:
                print(reminder)
        elif closed and notes.interactive() and not confirm("\nPick a new problem? [Y/n] "):
            print("No new problem for now. Run `gitgud` for one, or `gitgud start PROBLEM` to choose one yourself.")
        else:
            active = pick(args, tracker, unsolved, profile, user["suggestions"], touched)
    elif command == "start" and active:
        print(f"You already have a current problem, {active['contestId']}{active['index']}: solve it, or drop it "
              "with `gitgud give-up` / `gitgud skip`, then run `gitgud start` again.")
    elif command == "start":
        active = start_chosen(args, tracker, problemset, contest_by_id, solved)
    elif command == "show":
        print_active(active, args)
        print(f"Unsolved problems matching your filters: {len(unsolved)}")
    elif command == "log":
        print(tracker.log_solve(*args.problem, args.spent, args.felt))
    elif command == "solved":
        core.show_report(args, lambda terminal: solved_document(tracker, args.days, terminal,
                                                           render.bar_style(args.bar_color)))
    elif command == "stats":
        hint_store = hints.load_store(core.hints_file())
        window_sessions = tracker.practice_sessions()
        if args.days:
            window_sessions = [s for s in window_sessions if s.get("ended_at", tracker.now) >= tracker.now - args.days * training.DAY]
        assist = hints.assistance_stats(window_sessions, hint_store, args.handle, tracker.identify)
        core.show_report(args, lambda terminal: tracker.stats_document(args.days, args.show_details, terminal, assistance=assist))
    elif command == "topics":
        core.show_report(args, lambda terminal: training.topics_document(profile, terminal))
    elif command in cli.CONTEST_COMMANDS and args.list:
        core.show_report(args, lambda terminal: virtual.history_document(tracker.data, cli.CONTEST_COMMANDS[command], tracker.now))
    elif command in cli.CONTEST_COMMANDS:
        core.progress("analyzing contests; the first sync can take tens of seconds", verbose)
        kind = cli.CONTEST_COMMANDS[command]
        reports = virtual.sync_contests(tracker, args.handle, core.get_json, os.path.dirname(core.USER_CACHE), kind,
                                         contest_id=args.contest_id, limit=args.limit, verbose=verbose)
        notebook, helped = own_records(args.handle)
        for i, report in enumerate(reports):
            if i:
                print()
            found = contest_notes.evidence(notebook, tracker, kind, report["contestId"], report, helped)
            core.show_report(args, lambda terminal: virtual.report_document(
                report, tracker.data.get("baseline", {}), args.show_topics, args.show_details, terminal,
                virtual.live_vs_virtual(tracker.data, tracker.now))
                + contest_notes.blocks(found, kind, report["contestId"]))
        if not reports and args.contest_id is not None and contest_notes.ContestNotes(notebook, kind).noted(args.contest_id):
            print(f"Your notes on it are saved: `gitgud {command} notes {args.contest_id}`. If it isn't the contest you played, "
                  f"`gitgud {command} move {args.contest_id} CONTEST_ID` corrects it.")

    user["active"] = active
    core.save_cache(cache, read)
    if postmortem:
        run_postmortem(args.handle, postmortem, identify)


def confirm(question):
    """Ask a yes/no question; Enter means yes, Ctrl-C / Ctrl-D mean no."""
    try:
        answer = input(question).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer in ("", "y", "yes")


def start_chosen(args, tracker, problemset, contest_by_id, solved):
    """`gitgud start PROBLEM`: make a problem the user chose the active one, exactly as if `next`
    had picked it (same session, notes, `done`, postmortem; the clock starts now), whatever the
    filters say. Returns the new active problem, or None after saying why it was refused.

    Refused for a problem already solved, and for one attempted in a contest or virtual contest:
    --smart already counts that attempt, and an upsolve must not turn it into a success.
    """
    contest_id, index = args.problem
    name = f"{contest_id}{index}"
    found = next((p for p in problemset["problems"]
                  if p.get("contestId") == contest_id and p.get("index") == index), None)
    if found is None:
        print(f"{name} isn't in the Codeforces problemset catalog (if it's brand new, "
              "try again with --refresh-catalog).")
        return None
    problem = core.catalog_problem(found, contest_by_id.get(contest_id, {}), core.solved_counts(problemset))
    identity = tracker.identify(problem)
    if identity in solved:
        print(f"You already solved {name}.")
        return None
    if tracker.attempted_in_contest(identity):
        print(f"Not started: you attempted {name} in a contest or virtual contest, which --smart already counts.")
        return None
    # `chosen` marks the session as the user's pick (shown in `stats`); `profile` as in pick().
    active = {**problem, "picked_at": core.now_ts(), "chosen": True,
              **({"profile": args.profile} if args.profile else {})}
    tracker.ensure_session(active)
    print("Your current problem (`gitgud note`, `gitgud done` and the rest work as usual):")
    print_problem(active, args)
    return active


def own_records(handle):
    """(the Notebook, the recorded hints) of `handle` for a contest report, which doesn't depend on them: if a file can't be read,
    say so and go on without it."""
    found = []
    for name, read, nothing in (("notes", lambda: core.open_notebook(handle)[1], notes.Notebook({})),
                                ("recorded hints", lambda: hints.mine(hints.load_store(core.hints_file()), handle)["hints"], [])):
        try:
            found.append(read())
        except (RuntimeError, OSError) as error:  # damaged, or it can't be opened
            print(f"gitgud: {error}. The report is shown without your {name}.", file=sys.stderr)
            found.append(nothing)
    return found


def run_postmortem(handle, session, identify=None):
    """Ask the postmortem questions on `session` and save the answers. Runs after the cache is
    saved, so time spent thinking about an answer can't hold back the rest of the run. Nothing is locked
    while the user thinks either: the notes are read again to store the answers, so a note written in
    another terminal meanwhile is kept."""
    notebook = core.open_notebook(handle)[1]
    record = hints.mine(hints.load_store(core.hints_file()), handle)
    session_hints = hints.of_session(record["hints"], session, identify)
    can_confirm = (session.get("status") == "solved" and record["tracking_since"] is not None
                   and not any(hints.phase_in(h, session) == "solving" for h in session_hints)
                   and f"session|{session['id']}" not in record["confirmations"])
    answers = notes.ask_postmortem(session, notebook.sessions.get(session["id"]), hints=session_hints,
                                   confirm_independent=can_confirm)
    hint_grades = answers.pop("hint_grades", None) or {}
    confirm_indep = answers.pop("confirm_independent", False)
    with training.file_lock(core.NOTES_FILE):
        store, notebook = core.open_notebook(handle)
        changed = notebook.record_postmortem(session, answers)
        if changed:
            training.save_json(core.NOTES_FILE, store)
    for hid, verdict in hint_grades.items():
        hints.evaluate_hint(core.hints_file(), handle, hid, verdict, None, core.now_ts())
        changed = True
    if confirm_indep:
        hints.confirm_independent(core.hints_file(), handle, agent_cli.session_target(session), core.now_ts(), session, identify)
        changed = True
    if changed:
        print("Postmortem saved; `gitgud notes` shows it.")


def run_offline(args):
    """Offline commands: config, skill, receiver, note, notes, digest, coach, hint, statement, code."""
    if args.command == "config":
        cli.run_config(args)
        return
    if args.command == "skill":
        agent_cli.run_skill(args)
        return
    if args.command == "receiver":
        agent_cli.run_receiver(args)
        return
    if args.command == "digest":
        agent_cli.run_digest(args)
        return
    if args.command == "coach":
        agent_cli.run_coach(args)
        return
    if args.command == "hint":
        agent_cli.run_hint(args)
        return
    if args.command == "statement":
        agent_cli.run_statement(args)
        return
    if args.command == "code":
        agent_cli.run_code(args)
        return
    store, notebook = core.open_notebook(args.handle)
    if args.command == "note":
        add_note(args, core.load_cache()[0].get(args.handle.lower(), {}).get("active"), store, notebook)
        return
    tracker = core.offline_tracker(args.handle)
    hint_store = hints.load_store(core.hints_file())
    found = notes.attempts(notebook, tracker, args.days, hints=hints.mine(hint_store, args.handle)["hints"])
    if args.format == "csv":
        notes.print_csv(found, args.max_break, args.show_details, args.show_topics)
    else:
        records = mashup.History(core.data_dir() / "mashups.json").for_handle(args.handle)
        rated = contest_notes.rated_notes(notebook, tracker, mashup.contest_ends(records, args.handle), args.days)
        core.show_report(args, lambda terminal: notes.document(found, tracker.now, args.days, args.max_break,
                                                          args.show_details, args.show_topics, terminal, rated))


def add_note(args, active, store, notebook):
    """`gitgud note`: add a note to the active problem as the cache has it, asking for the text
    when none was given."""
    if not active or not active.get("session_id") or not isinstance(active.get("picked_at"), int):
        print("No active problem to take notes on; run `gitgud` to get one.")
        return
    text, confidence = notes.note_text(args)
    if text:
        with training.file_lock(core.NOTES_FILE):
            store, notebook = core.open_notebook(args.handle)
            print(notebook.add(active, text, confidence, core.now_ts()))
            training.save_json(core.NOTES_FILE, store)
        artifacts.maybe_auto_snapshot(
            core.data_dir(), args.handle, {"kind": "session", "session_id": active["session_id"], "problem": active},
            trigger="note", phase="solving", now=core.now_ts(), protected=core.protected_dirs(),
        )


def run_contest_notes(args):
    """`gitgud vc` / `gitgud live` start, note, status, notes, grade, finish and move. All offline, and what writes reads nothing but
    the notes file (`grade` lists the notes first, unless it was told the grades): quick, whatever state the caches are in."""
    kind, handle = cli.CONTEST_COMMANDS[args.command], args.handle.lower()

    def mine(store):
        return contest_notes.ContestNotes(notes.Notebook(store.setdefault(handle, {})), kind)

    if args.action in ("status", "notes"):
        saved, tracker = mine(notes.load_store(core.NOTES_FILE)), core.offline_tracker(handle)
        document = (saved.status_document(tracker) if args.action == "status"
                    else saved.notes_document(tracker, args.contest_id, args.index))
        core.show_report(args, lambda _: document)
        return
    if args.action == "note":
        saved = mine(notes.load_store(core.NOTES_FILE))  # checked first: nobody types a note in vain
        context = saved.for_note(args.contest_id, args.index, core.now_ts(), lambda: core.offline_tracker(handle))
        text, confidence = notes.note_text(args)
        if not text:
            return
        note = args.index, text, confidence, core.now_ts()
    elif args.action == "grade":
        saved = mine(notes.load_store(core.NOTES_FILE))
        args.contest_id, seen = saved.to_grade(args.contest_id, core.now_ts())
        if not args.grades:
            core.show_report(args, lambda _: saved.notes_document(core.offline_tracker(handle), args.contest_id))
        grades = notes.note_grades(args.grades, seen)
        if not grades:
            return
    change = {"start": lambda saved: saved.start(args.contest_id, core.now_ts()),
              "note": lambda saved: saved.add(context, *note),
              "grade": lambda saved: saved.grade(args.contest_id, seen, grades),
              "finish": lambda saved: saved.finish(core.now_ts()),
              "move": lambda saved: saved.move(args.contest_id, *args.moved_to, core.now_ts())}[args.action]
    print(training.update_json_file(core.NOTES_FILE, notes.load_store, lambda store: change(mine(store))))


def main(argv=None):
    args = parse_args(argv)
    try:
        run(args)
    except training.GitgudError as error:  # the exit code tells agents what kind of failure it was
        print(f"gitgud: {error}", file=sys.stderr)
        sys.exit(error.exit_code)
    except (requests.RequestException, RuntimeError, OSError, ValueError) as error:
        sys.exit(f"gitgud: {error}")


if __name__ == "__main__":
    main()
