"""`gitgud mashup`: what each action does, from generating a contest to reading its results."""
import os
import sys
import webbrowser
from collections import Counter
from pathlib import Path

import gitgud_core as core
import gitgud_digest as digest
import gitgud_hints as hints
import gitgud_mashup as mashup
import gitgud_mashup_report as mashup_report
import gitgud_notes as notes
import gitgud_render as render
import gitgud_training as training
import gitgud_virtual as virtual


def generate_mashup(args, history):
    problemset, contests = core.load_catalog(not args.no_progress, refresh=args.refresh_catalog)
    contest_by_id = core.index_contests(contests)
    notebooks = notes.load_store(core.NOTES_FILE)
    # `touched` only orders the rounds, and stays empty with --no-preserve-unseen. `exposures` is what each participant really knows.
    seen, touched, exposures = set(), Counter(), {}
    for handle in args.participants:
        records = history.for_handle(handle)
        cache, read, user, tracker = core.sync_tracker(args, handle, problemset, contest_by_id, records)
        core.save_cache(cache, read)
        exposed, used, _ = mashup.exposure(user, tracker, records, notebooks.get(handle))
        seen.update(exposed)
        exposures[handle] = used
        if args.preserve_unseen:
            touched.update(used)
    margin = args.contiguous_tolerance if args.contiguous else 0
    bounds = min(lo for lo, _ in args.ranges) - margin, max(hi for _, hi in args.ranges) + margin
    pool = core.build_candidates(problemset, contest_by_id, args, bounds)
    divs, minimum = args.reserve_contests or (set(), 0)
    reserve = core.reserve_contests(problemset, contest_by_id, divs, args.from_year, args.to_year) if minimum else set()
    limits = mashup_limits(args, contest_by_id, tracker, exposures, reserve, minimum)
    record = mashup.generate(args, pool, tracker.identify, core.round_categories, seen, touched, core.now_ts(), limits,
                             {cid for cid, c in contest_by_id.items() if core.standalone_div2(c)})
    history.records.append(record)
    # A missing browser or interrupted tab must never cost the selection, so it is saved before anything opens.
    history.save((lambda: check_reserve(record, reserve, sorted(divs), minimum)) if minimum else None)
    return record


def mashup_limits(args, contest_by_id, tracker, exposures, reserve, minimum):
    """What --preserve-divs and --reserve-contests allow, given {participant: the contests they have touched}."""
    scoped = bool(args.preserve_unseen and args.preserve_divs)
    if not scoped and not minimum:
        return mashup.NO_LIMITS
    to_save, reserves = Counter(), []
    saved = {cid for cid, c in contest_by_id.items() if core.round_categories(c["name"]) & args.preserve_divs} if scoped else set()
    for handle, touched in exposures.items():
        to_save.update(saved - touched)
        if minimum:
            untouched = reserve - touched
            reserves.append((untouched, max(0, len(untouched) - minimum)))
            if len(untouched) < minimum:
                print(f"gitgud: warning: {handle} already has fewer untouched rounds than --reserve-contests keeps ({len(untouched)} of "
                      f"{minimum}), so this mashup can't touch another one.", file=sys.stderr)
    return mashup.Limits(mashup.contests_touched(tracker), reserves, to_save, scoped)


def check_reserve(record, reserve, divs, minimum):
    """Count the untouched rounds again before `record` is saved, from the files as they are now: another gitgud may have reserved,
    picked or synced something since they were read. This is the count of the next run, not the prediction that the selection used."""
    counts = {}
    for handle in record["handles"]:
        local = core.load_local(handle)
        seen, before, _ = mashup.exposure(local.user, local.tracker, local.records, local.notebook.data)
        after = mashup.exposure(local.user, local.tracker, [*local.records, record], local.notebook.data)[1]
        before, after = len(reserve - before), len(reserve - after)
        if (after < min(before, minimum)
                or any(mashup.has_problem(p, seen, local.tracker.identify) for p in record["originals"].values())):
            raise RuntimeError("your practice or mashups changed while this mashup was being chosen, and it no longer respects them or "
                               "--reserve-contests. Nothing was saved: run the same command again.")
        counts[handle] = {"before": before, "after": after}
    record["parameters"]["reserve"] = {"divs": divs, "minimum": minimum, "untouched": counts}


def import_mashup(path, handle, history):
    """An offline import can still check shared tasks and recover source details from disk."""
    with open(path, encoding="utf-8") as source:
        manifest = mashup.decode_manifest(source.read(mashup.MAX_MANIFEST_BYTES + 1))
    cached = core.load_json(core.CATALOG_CACHE)
    contests = core.index_contests(cached.get("contests", []))
    problemset = cached.get("problemset", {})
    wanted = {training.key(p): p["letter"] for p in manifest["problems"]}
    originals, identities = {}, set()
    if problemset:
        counts = core.solved_counts(problemset)
        for p in problemset["problems"]:
            if "contestId" not in p or training.key(p) not in wanted:
                continue
            letter = wanted[training.key(p)]
            if letter in originals:
                continue
            identity = core.problem_identity(p, contests)
            if identity in identities:
                raise RuntimeError("this manifest contains two copies of a shared problem")
            identities.add(identity)
            originals[letter] = core.catalog_problem(p, contests.get(p["contestId"], {}), counts)
    record = history.import_manifest(manifest, handle, core.now_ts())
    record.setdefault("originals", originals)
    history.save()
    return record


def browse(url):
    """A freshly launched browser would otherwise inherit API credentials from the shell."""
    credentials = {name: os.environ.pop(name) for name in core.AUTH_ENV if name in os.environ}
    try:
        return webbrowser.open(url, new=2)
    except (OSError, webbrowser.Error):
        return False
    finally:
        os.environ.update(credentials)


def open_creator(record):
    if record["contest_id"]:
        raise RuntimeError("this mashup is already attached. Open it from Codeforces Gym.")
    url = mashup.CREATOR + mashup.FRAGMENT + mashup.encode_manifest(record["manifest"])
    if browse(url):
        print("Confirm creation on Codeforces, then start a native participation. "
              "Afterwards run `gitgud mashup report`.")
    else:
        print("Could not open the browser. Your selection is saved.")
    print("To recover, run `gitgud mashup open` or `gitgud mashup export mashup.json`.")


def sync_mashup_report(args, history, record, api=None):
    """(report, whether this run fetched it). A final report is reused without any request until
    `--refresh`, which also brings its later native submissions (upsolves) up to date."""
    handle = args.handle.lower()
    report = record["reports"].get(handle)
    if args.offline:
        if report is None:
            raise RuntimeError("no saved report yet. Run `gitgud mashup report` online first.")
        return report, False
    if report and report["finished"] and not report["pending"] and not args.refresh:
        return report, False
    api = api or core.private_api(not args.no_progress)
    if record["contest_id"] is None:
        history.attach(record, mashup_report.discover(record["manifest"], api))
    report = mashup_report.fetch(record, handle, api, core.now_ts, core.SUBMISSION_PAGE_SIZE)
    record["reports"][handle] = report
    history.save()
    return report, True


def mashup_practice(args, history, sync):
    """The practice log with attached mashups in original problem coordinates, for upsolves and
    resubmission. It reads the caches as the last run saved them (public upsolves arrive with any
    online gitgud command) and syncs the public history only when `sync(that log)` is true, never
    with --offline. The cached catalog is enough to match shared Div. 1/2 copies, so it is only
    downloaded when missing or with --refresh-catalog."""
    catalog, _, tracker = core.cached_tracker(args.handle)
    records = history.for_handle(args.handle)
    mashup.apply_history(tracker, records, args.handle)
    if args.offline or not sync(tracker):
        return tracker
    problemset, contests = catalog.get("problemset"), catalog.get("contests")
    if not problemset or not contests or args.refresh_catalog:
        problemset, contests = core.load_catalog(not args.no_progress, refresh=args.refresh_catalog)
    cache, read, _, tracker = core.sync_tracker(args, args.handle, problemset, core.index_contests(contests), records)
    core.save_cache(cache, read)
    return tracker


def resubmit(args, history, record, report):
    if not report["finished"] or report["pending"]:
        raise RuntimeError("wait for the contest to finish (or solve every problem) and for judging before resubmitting")
    # Today's public ACs decide what is missing, so the public history is always synced here.
    tracker = mashup_practice(args, history, lambda _: True)
    links = mashup_report.resubmission_links(record, tracker)
    if not links:
        native = any(s["verdict"] == "OK" for s in report["submissions"] + report.get("later_submissions", []))
        print("All accepted mashup problems already have a public AC." if native
              else "No accepted mashup submissions to resubmit.")
    for letter, source, submit in links:
        print(f"{letter}  Accepted solution  {source}\n   Submit manually    {submit}")
        if args.open:
            browse(source)
            browse(submit)


def saved_only(method, params=None, verbose=False):
    """Stands in for get_json with --offline: only what is already on disk can be used."""
    raise RuntimeError("not saved on this computer")


def run_mashup(args, history):
    """Local actions, including notes and recovery, don't even need a catalog refresh."""
    action, handle = args.action, args.handle.lower()
    if action == "generate":
        record = generate_mashup(args, history)
        print(mashup.status(record, handle))
        if not args.no_open:
            open_creator(record)
        return
    if action == "list":
        records = history.for_handle(handle)
        print(render.terminal(mashup.list_document(records, handle)) if records else "No saved mashups.")
        return
    if action == "import":
        record = import_mashup(args.values[0], handle, history)
        print(mashup.status(record, handle))
        return

    record = history.find(handle, args.local_id, args.gym_id)
    manifest = record["manifest"]
    if action == "open":
        open_creator(record)
    elif action == "export":
        path = Path(args.values[0])
        if path.exists():
            raise RuntimeError(f"{path} already exists. Choose a new export filename.")
        training.save_json(path, manifest)
        print(f"Saved {path} for import on {mashup.CREATOR}. It contains the original problem codes.")
    elif action == "manual":
        print(mashup.CREATOR)
        print(f"{manifest['name']} | {manifest['durationMinutes']} minutes")
        for p in manifest["problems"]:
            print(f"{p['letter']}  {p['contestId']}{p['index']}")
    elif action == "note":
        letter = args.values[0].upper()
        if letter not in {p["letter"] for p in manifest["problems"]}:
            raise RuntimeError(f"this mashup has no problem {letter}")
        text, confidence = notes.note_text(args)  # the letter is checked first: nobody types a note in vain
        if text:
            with training.file_lock(core.NOTES_FILE):
                store, notebook = core.open_notebook(handle)
                # Which mashup, because without its ID the note went to the latest one, maybe not the one it is about.
                print(f"{notebook.add_mashup(manifest['id'], letter, text, confidence, core.now_ts())}\nMashup {mashup.status(record, handle)}")
                training.save_json(core.NOTES_FILE, store)
    elif action == "grade":
        grade_mashup(args, history, record)
    elif action == "attach":
        history.attach(record, int(args.values[0]))
        print(mashup.status(record, handle))
    elif action == "status":
        if args.refresh:
            sync_mashup_report(args, history, record)
        print(mashup.status(record, handle))
    elif action == "resubmit":
        resubmit(args, history, record, sync_mashup_report(args, history, record)[0])
    else:
        report_mashup(args, history, record)


def report_mashup(args, history, record):
    """`gitgud mashup report`: the result, compared with the original rounds once it is final."""
    manifest, handle = record["manifest"], args.handle.lower()
    report, fetched = sync_mashup_report(args, history, record)
    # A run that already contacted Codeforces also looks for public upsolves of open letters.
    tracker = mashup_practice(args, history, lambda tracker: fetched and report["finished"]
                              and mashup_report.open_letters(record, report, tracker))
    later = mashup_report.upsolves(record, report, tracker)
    notebook = core.open_notebook(handle)[1]
    hint_store = hints.load_store(core.hints_file())
    shown = digest.SpoilerFilter([record], handle.lower(), tracker, None, args.show_details)
    mashup_hints = [shown.hint(h) for h in hints.find_hints(hint_store, handle, mashup_id=manifest["id"])]
    final = report["finished"] and not report["pending"]
    data = virtual.ContestData(os.path.dirname(core.USER_CACHE), saved_only if args.offline else core.get_json,
                               not args.no_progress)

    def build(terminal):
        comparison = ()
        if final and args.benchmark is not False:
            comparison = mashup_report.benchmark(manifest, report, handle, args.benchmark_range, data,
                                                 args.show_details, terminal, render.bar_style(args.bar_color),
                                                 required=bool(args.benchmark),
                                                 hidden=() if args.show_details
                                                 else mashup_report.open_letters(record, report, tracker))
            if not comparison:
                core.progress("no data from the original rounds, so there is no comparison", not args.no_progress)
        return mashup_report.document(record, report, notebook.mashup_notes(manifest["id"]), later,
                                      args.show_details, args.show_topics, terminal, comparison,
                                      hints=mashup_hints)

    core.show_report(args, build)
    if args.benchmark and not final:
        raise RuntimeError("benchmarking is available once the contest finishes (or every problem is solved) and judging ends")


def grade_mashup(args, history, record):
    """`gitgud mashup grade`: the user says which ideas were correct, offline, by the numbers of the notes. Unless a mashup was
    named, it is the latest one with notes: the next one may have been generated already."""
    handle = args.handle.lower()
    notebook = core.open_notebook(handle)[1]
    if args.local_id is None and args.gym_id is None:
        record = next((r for r in reversed(history.for_handle(handle)) if notebook.mashup_notes(r["manifest"]["id"])), record)
    local_id, label = record["manifest"]["id"], mashup.label(record)
    seen = notebook.mashup_notes(local_id)
    if not seen:
        raise training.NotFoundError(f"you have no notes on {label}.")
    if not args.grades:
        core.show_report(args, lambda _: mashup_report.notes_document(label, seen))
    grades = notes.note_grades(args.grades, seen)
    if grades:
        print(training.update_json_file(core.NOTES_FILE, notes.load_store, lambda store: notes.record_grades(
            notes.Notebook(store.setdefault(handle, {})).mashup_notes(local_id), seen, grades, label)))
