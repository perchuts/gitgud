"""Blind Codeforces mashups: selection, browser manifests and durable local records.

The browser only needs a name, duration and ordered problem codes. Keep the seed, source
metadata, participants, notes and results on this machine. Creating a record starts no clock.
"""

import argparse
import base64
import json
import random
import re
import secrets
from collections import Counter
from pathlib import Path
from string import ascii_uppercase

from gitgud_render import table
from gitgud_training import PENDING, date_label, key, save_json

CREATOR = "https://codeforces.com/mashup/new"
FRAGMENT = "#gitgud="
MAX_PROBLEMS = 26
MAX_MANIFEST_BYTES = 16384
ORIGINAL_INDEX = re.compile("[A-Z][0-9]{0,2}")
PRESETS = {
    "trio": (105, [(1400, 1700), (1700, 2100), (1800, 2200)]),
    "four": (150, [(1400, 1700), (1700, 2100), (1900, 2200), (2100, 2400)]),
}
LEGACY_PRESETS = {
    "short": (105, [(1500, 1800), (1800, 2100), (1900, 2300), (2100, 2500)]),
    "full": (180, [(1500, 1800), (1800, 2100), (2000, 2300), (2200, 2600),
                   (2400, 2800), (2700, 3200)]),
}
PREFERRED_ROUND_WEIGHT = 3  # Div. 1 and combined rounds, before the topic overlap discount
ACTIONS = ("generate", "list", "status", "open", "export", "import", "manual", "attach",
           "note", "report", "resubmit")


def rating_range(value):
    match = re.fullmatch(r"([0-9]+)-([0-9]+)", value)
    if not match or int(match[1]) > int(match[2]):
        raise argparse.ArgumentTypeError("expected an inclusive rating range like 2300-2499")
    return int(match[1]), int(match[2])


def preset_definition(value):
    """One repeatable config option. Later definitions win, including within a profile."""
    parts = value.split(":")
    if (len(parts) != 3 or not re.fullmatch(r"[\w.-]+", parts[0])
            or not parts[1].isdigit() or int(parts[1]) < 1):
        raise argparse.ArgumentTypeError("expected NAME:MINUTES:LOW-HIGH,LOW-HIGH,...")
    ranges = [rating_range(r) for r in parts[2].split(",")]
    if len(ranges) > MAX_PROBLEMS:
        raise argparse.ArgumentTypeError("a mashup can have at most 26 problems")
    return parts[0], (int(parts[1]), ranges)


def add_defaults(parser):
    group = parser.add_argument_group("mashup defaults (also accepted in config profiles)")
    group.add_argument("--preset", default="trio", help="trio (default), four or a custom mashup preset")
    group.add_argument("--duration", type=int, metavar="MIN", help="override the mashup duration in minutes")
    group.add_argument("--define-preset", type=preset_definition, action="append", default=[],
                       metavar="NAME:MIN:LOW-HIGH,...", help="define an ordered mashup preset, repeatable")
    group.add_argument("--benchmark-range", type=rating_range, default="2300-2499", metavar="LOW-HIGH",
                       help="pre-contest ratings for the mashup report's comparison (default: 2300-2499)")


def add_options(parser):
    parser.usage = "%(prog)s [ACTION [ARGS...]] [options]"
    parser.add_argument("action", nargs="?", choices=ACTIONS, default="generate",
                        help="generate (default), list, status, open, export FILE, import FILE, manual "
                             "(reveals codes), attach CONTEST_ID, note LETTER [TEXT [CONFIDENCE]], report "
                             "or resubmit")
    parser.add_argument("values", nargs="*", metavar="ARG")
    parser.add_argument("--id", dest="local_id", help="local mashup ID (default: latest for your handle)")
    parser.add_argument("--list", action="store_true", help="list saved mashups")
    parser.add_argument("--handles", help="comma-separated participants to include alongside --handle")
    parser.add_argument("--no-open", action="store_true", help="generate without opening the creator")
    parser.add_argument("--open", action="store_true", help="open both links per problem for resubmit")
    parser.add_argument("--benchmark", action=argparse.BooleanOptionalAction,
                        help="compare a finished report with the original rounds (default: on)")
    parser.add_argument("--refresh", action="store_true",
                        help="fetch native results again for status/report/resubmit, e.g. to look for upsolves")
    parser.add_argument("--offline", action="store_true", help="read the last saved report without network access")
    parser.add_argument("--format", choices=("terminal", "markdown"),
                        help="report layout (default: terminal when printing to one, else Markdown)")


def wants_report_help(argv):
    """`gitgud mashup report --help`, with the options in any order."""
    return bool({"-h", "--help"} & set(argv)) and next((word for word in argv if word in ACTIONS), None) == "report"


def report_help():
    """Only the options that change the report. The real parser also accepts everything the config file
    may hold (filters, presets, notes...), which would bury them."""
    parser = argparse.ArgumentParser(
        prog="gitgud mashup report", usage="%(prog)s [options]", add_help=False,
        description="Show your latest mashup's result, compared with the original rounds once it is finished.",
        epilog="`gitgud mashup --help` lists every action and option.")
    common = parser.add_argument_group("common")
    common.add_argument("--no-benchmark", action="store_true", help="leave out the comparison (on by default)")
    common.add_argument("--show-details", action="store_true",
                        help="add the original problems and ratings, more numbers in the comparison, "
                             "and its rows for problems you haven't solved (spoilers)")
    common.add_argument("--refresh", action="store_true", help="check Codeforces again, e.g. after an upsolve in the Gym")
    common.add_argument("--id", metavar="ID", help="show an older mashup (`gitgud mashup --list` has the IDs)")
    config = parser.add_argument_group("set once in your config (`gitgud config`)")
    config.add_argument("--benchmark-range", metavar="LOW-HIGH", help="ratings to compare with (default: 2300-2499)")
    config.add_argument("--bar-color", metavar="COLOR", help="a color name, none or a hex RRGGBB (default: blue)")
    rare = parser.add_argument_group("rarely needed")
    rare.add_argument("--show-topics", action="store_true", help="add the original problems' tags")
    rare.add_argument("--offline", action="store_true", help="use only saved data, without network access")
    rare.add_argument("--format", metavar="FORMAT",
                      help="terminal or markdown (default: Markdown when piped or redirected)")
    rare.add_argument("--no-progress", action="store_true", help="hide the [gitgud] messages")
    return parser


def check_options(parser, args):
    if args.list:
        if args.action != "generate" or args.values:
            parser.error("--list takes no action or arguments")
        args.action = "list"
    action = args.action
    required = {"export": "FILE", "import": "FILE", "attach": "CONTEST_ID"}
    usage = required.get(action, "")
    if action == "note":
        # Like `gitgud note`: the text and confidence are optional, and asked for when missing.
        # gitgud.parse_note checks the words after the letter (and suggests quotes).
        if not args.values or not re.fullmatch("[A-Za-z]", args.values[0]):
            parser.error('usage: gitgud mashup note LETTER ["TEXT" [CONFIDENCE]]')
    elif len(args.values) != len(usage.split()):
        parser.error(f"usage: gitgud mashup {action} {usage}".rstrip())
    if action == "attach" and (not args.values[0].isascii() or not args.values[0].isdigit()
                               or not 0 < int(args.values[0]) <= 2147483647):
        parser.error("CONTEST_ID must be a positive integer")
    if args.local_id and action in ("generate", "import", "list"):
        parser.error("--id selects an existing mashup")
    if args.handles is not None and action != "generate":
        parser.error("--handles is for generating shared mashups")
    if args.open and action != "resubmit" or args.no_open and action != "generate":
        parser.error("use --open with resubmit and --no-open when generating")
    if args.refresh and action not in ("status", "report", "resubmit"):
        parser.error("--refresh is for status, report or resubmit")
    if args.benchmark is not None and action != "report":
        parser.error("--benchmark is only for mashup report")
    if args.offline and (action != "report" or args.refresh):
        parser.error("--offline is for a saved report without --refresh")
    if args.format and action != "report":
        parser.error("--format is only for mashup report")
    if action == "generate":
        presets = {**PRESETS, **LEGACY_PRESETS, **dict(args.define_preset)}
        if args.preset not in presets:
            parser.error(f"unknown preset {args.preset!r}, choose from {', '.join(presets)}")
        default, args.ranges = presets[args.preset]
        args.duration = default if args.duration is None else args.duration
        if not 1 <= args.duration <= 2147483647:
            parser.error("--duration must be a positive number of minutes")
        handles = [args.handle] + ([] if args.handles is None else args.handles.split(","))
        args.participants = list(dict.fromkeys(h.strip().lower() for h in handles))
        if any(not re.fullmatch(r"[a-z0-9_.-]+", h) for h in args.participants):
            parser.error("expected comma-separated Codeforces handles")


# --- Shared problem identity and exposure ------------------------------------

def source_problems(record, catalog):
    """Resolve imported codes against the catalog. Generated records retain their source titles
    so a problem that leaves the catalog can still be matched to its other division."""
    saved = record.get("originals", {})
    return {p["letter"]: catalog.get(key(p)) or saved.get(p["letter"])
            or {"contestId": p["contestId"], "index": p["index"]}
            for p in record["manifest"]["problems"]}


def exposure(user, tracker, records, notebook=None):
    """Include attempts even without a verdict, skipped suggestions, and all reserved letters.
    A raw code also rules out a problem if an old cache lacks its title."""
    seen, touched = set(), set()

    def mark(p):
        if p and "contestId" in p and "index" in p:
            p = tracker.by_code.get(key(p), p)
            seen.add(tracker.identify(p))
            seen.add(("key", key(p)))
            touched.add(p["contestId"])

    for s in tracker.submissions.values():
        mark(s["problem"])
    for session in tracker.data["sessions"]:
        mark(session["problem"])
    for p in user.get("suggestions", []):
        mark(p)
    mark(user.get("active"))
    for entry in (notebook or {}).get("sessions", {}).values():
        mark(entry.get("problem"))
    reserved = set()
    for record in records:
        for p in source_problems(record, tracker.by_code).values():
            mark(p)
            reserved.update((tracker.identify(p), ("key", key(p))))
    # A submission in Div. 2 can touch a Div. 1 round even when the catalog lists only Div. 1.
    for p in tracker.by_code.values():
        if tracker.identify(p) in seen or ("key", key(p)) in seen:
            touched.add(p["contestId"])
    return seen, touched, reserved


def has_problem(problem, identities, identify):
    return ("key", key(problem)) in identities or identify(problem) in identities


def can_fill(pools, used):
    """Bipartite matching avoids stranding a narrower slot when rating bands overlap.
    A shared Div. 1/2 identity has capacity one, even when both codes are in the catalog."""
    assigned = {}

    def place(slot, visited):
        for identity in pools[slot]:
            if identity in used or identity in visited:
                continue
            visited.add(identity)
            if identity not in assigned or place(assigned[identity], visited):
                assigned[identity] = slot
                return True
        return False

    return all(place(slot, set()) for slot in range(len(pools)))


def select(candidates, ranges, identify, categories, seen, touched, seed):
    """Choose in letter order, keeping only choices that admit a complete contest.

    Prefer already exposed rounds, then fresh sources within the mashup. A weighted random
    order favors Div. 1 / combined rounds and new topics without hard-filtering either.
    """
    rng = random.Random(seed)
    pools = [{} for _ in ranges]
    for p in sorted(candidates, key=key):
        if (p.get("type", "PROGRAMMING") != "PROGRAMMING" or not ORIGINAL_INDEX.fullmatch(p["index"])
                or has_problem(p, seen, identify)):
            continue
        for pool, (low, high) in zip(pools, ranges):
            if low <= p["rating"] <= high:
                pool.setdefault(identify(p), {})[key(p)] = p
    if not can_fill(pools, set()):
        raise RuntimeError("not enough distinct unseen problems for every slot. "
                           "Try wider year/division filters or another preset.")
    if touched:
        # Check the whole assignment before ranking individual choices. Otherwise an early
        # letter can consume the last touched-round option for a later, narrower band.
        preferred = []
        for pool in pools:
            tier = {}
            for identity, codes in pool.items():
                exposed = {code: p for code, p in codes.items() if touched[p["contestId"]]}
                if exposed:
                    tier[identity] = exposed
            preferred.append(tier)
        if can_fill(preferred, set()):
            pools = preferred
    selected, used, sources, topics = [], set(), set(), Counter()

    def priority(p):
        divisions = categories(p["contest"])
        weight = PREFERRED_ROUND_WEIGHT if divisions & {"1", "combined"} else 1
        overlap = sum(topics[t] for t in p.get("tags", []))
        return (-touched[p["contestId"]], p["contestId"] in sources, rng.expovariate(weight / (1 + overlap)))

    for i, pool in enumerate(pools):
        choices = [p for identity, codes in pool.items() if identity not in used for p in codes.values()]
        for p in sorted(choices, key=priority):
            identity = identify(p)
            if can_fill(pools[i + 1:], used | {identity}):
                used.add(identity)
                sources.add(p["contestId"])
                topics.update(p.get("tags", []))
                selected.append(p)
                break
    return selected


# --- Versioned wire format, deliberately smaller than the local record --------

def validate_manifest(data):
    """Reject unknown fields as well as malformed data. Mirror the userscript's wire contract."""
    invalid = "invalid gitgud mashup manifest (expected version 1)"
    if (not isinstance(data, dict) or set(data) != {"v", "id", "name", "durationMinutes", "problems"}
            or type(data["v"]) is not int or data["v"] != 1
            or not isinstance(data["id"], str) or not re.fullmatch("[0-9a-f]{16}", data["id"])
            or data["name"] != "gitgud " + data["id"]
            or type(data["durationMinutes"]) is not int or not 1 <= data["durationMinutes"] <= 2147483647
            or not isinstance(data["problems"], list) or not 1 <= len(data["problems"]) <= MAX_PROBLEMS):
        raise ValueError(invalid)
    seen = set()
    for letter, p in zip(ascii_uppercase, data["problems"]):
        if (not isinstance(p, dict) or set(p) != {"letter", "contestId", "index"} or p["letter"] != letter
                or type(p["contestId"]) is not int or not 1 <= p["contestId"] <= 2147483647
                or not isinstance(p["index"], str) or not ORIGINAL_INDEX.fullmatch(p["index"])
                or key(p) in seen):
            raise ValueError(invalid)
        seen.add(key(p))
    return data


def encode_manifest(manifest):
    compact = json.dumps(validate_manifest(manifest), separators=(",", ":"), sort_keys=True).encode()
    return base64.urlsafe_b64encode(compact).decode().rstrip("=")


def decode_manifest(text):
    """Read exported JSON, the compact transfer code or the complete gitgud link."""
    if len(text) > MAX_MANIFEST_BYTES:
        raise ValueError("mashup manifest is too large")
    text = text.strip().removeprefix(CREATOR).removeprefix(FRAGMENT)
    try:
        if not text.startswith("{"):
            if not re.fullmatch("[a-zA-Z0-9_-]+", text):
                raise ValueError
            text = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode()
        return validate_manifest(json.loads(text))
    except (ValueError, RecursionError) as error:
        raise ValueError("invalid gitgud mashup manifest (expected version 1)") from error


def generate(args, candidates, identify, categories, seen, touched, now):
    seed = args.seed if args.seed is not None else secrets.randbits(64)
    problems = select(candidates, args.ranges, identify, categories, seen, touched, seed)
    local_id = secrets.token_hex(8)
    originals = dict(zip(ascii_uppercase, problems))
    manifest = validate_manifest({
        "v": 1, "id": local_id, "name": "gitgud " + local_id, "durationMinutes": args.duration,
        "problems": [{"letter": letter, "contestId": p["contestId"], "index": p["index"]}
                     for letter, p in originals.items()],
    })
    return {"manifest": manifest, "created_at": now, "preset": args.preset, "seed": seed,
            "parameters": {"ranges": args.ranges, "from_year": args.from_year, "to_year": args.to_year,
                           "divs": sorted(args.divs), "preserve_unseen": args.preserve_unseen,
                           "profile": args.profile},
            "handles": args.participants, "originals": originals, "reports": {}, "contest_id": None}


class History:
    """One local record per mashup, with independent reports for each participating handle."""

    def __init__(self, path):
        self.path = Path(path)
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data["version"] != 1 or not isinstance(data["mashups"], list):
                raise ValueError
            self.records = data["mashups"]
            for item in self.records:
                validate_manifest(item["manifest"])
                if (not isinstance(item["handles"], list) or not isinstance(item["reports"], dict)
                        or not isinstance(item["created_at"], int) or not isinstance(item["preset"], str)
                        or item["contest_id"] is not None and type(item["contest_id"]) is not int):
                    raise TypeError
        except FileNotFoundError:
            self.records = []
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError(f"can't read mashups in {path}. Fix or move the file before continuing.") from error

    def save(self):
        save_json(self.path, {"version": 1, "mashups": self.records})

    def for_handle(self, handle):
        return [r for r in self.records if handle.lower() in r["handles"]]

    def find(self, handle, local_id=None):
        for record in reversed(self.for_handle(handle)):
            if not local_id or record["manifest"]["id"] == local_id:
                return record
        raise RuntimeError("no matching mashup for this handle. Run `gitgud mashup --list` or `gitgud mashup`.")

    def import_manifest(self, manifest, handle, now):
        for record in self.records:
            if record["manifest"]["id"] == manifest["id"]:
                if record["manifest"] != manifest:
                    raise RuntimeError("the local ID is already in use by another manifest")
                if handle.lower() not in record["handles"]:
                    record["handles"].append(handle.lower())
                return record
        record = {"manifest": manifest, "created_at": now, "preset": "imported", "seed": None,
                  "parameters": {}, "handles": [handle.lower()], "reports": {}, "contest_id": None}
        self.records.append(record)
        return record

    def attach(self, record, contest_id):
        if any(r is not record and r["contest_id"] == contest_id for r in self.records):
            raise RuntimeError("this Codeforces contest is already attached to another mashup")
        if record["reports"] and record["contest_id"] != contest_id:
            raise RuntimeError("can't change the contest ID of a mashup with saved results")
        record["contest_id"] = contest_id
        self.save()


def state(record, handle, synced=True):
    """Where a mashup stands: attached or not, finished, judging, last synced."""
    report = record["reports"].get(handle.lower())
    parts = [f"Gym {record['contest_id']}" if record["contest_id"] else "awaiting attachment"]
    if report:
        parts.append(("finished" if report["finished"] else "in progress") + (" (pending)" if report["pending"] else ""))
        if synced:
            parts.append("synced " + date_label(report["synced_at"]))
    return " · ".join(parts)


def status(record, handle):
    m = record["manifest"]
    return (f"{m['id']} · {date_label(record['created_at'])} · {record['preset']} · "
            f"{len(m['problems'])} problems, {m['durationMinutes']} min · {state(record, handle)}")


def list_document(records, handle):
    """`gitgud mashup list`: newest first, one row each (the ID is what --id takes)."""
    return [table([("ID", "<"), ("Created", "<"), ("Preset", "<"), ("Problems", ">"), ("Length", ">"), ("State", "<")],
                  [[r["manifest"]["id"], date_label(r["created_at"]).split()[0], r["preset"],
                    str(len(r["manifest"]["problems"])), f"{r['manifest']['durationMinutes']} min",
                    state(r, handle, synced=False)] for r in reversed(records)])]


def apply_history(tracker, records, handle):
    """Present native submissions once, under their original problems, without rewriting user.status.

    Signed contest.status can see submissions missing from the public user history. Match by
    submission ID so a later public sync, cache rebuild or problemset AC can't duplicate a solve.
    Submissions after the participation (upsolves) count as solves but are given a practice author,
    so contest groups, --smart's contest evidence and the VC estimator never see them.
    """
    attached = {r["contest_id"]: r for r in records if r["contest_id"]}
    if not attached:
        return
    tracker.contests = tracker.contests.copy()
    tracker.submissions = tracker.data["submissions"].copy()
    originals = {cid: source_problems(r, tracker.by_code) for cid, r in attached.items()}
    for identifier, s in tracker.data["submissions"].items():
        p = s["problem"]
        cid = s.get("contestId", p["contestId"])
        if cid not in attached:
            continue
        source = originals[cid].get(p["index"]) if p["contestId"] == cid else p
        if source:
            tracker.submissions[identifier] = {**s, "mashupId": cid, "problem": source}
    for cid, record in attached.items():
        report = record["reports"].get(handle.lower())
        if not report:
            continue
        tracker.contests[cid] = {"durationSeconds": report["duration_seconds"]}
        author = {"participantType": report["mode"], "startTimeSeconds": report["started_at"],
                  "members": [{"handle": handle}]}
        later = {"participantType": "PRACTICE", "members": [{"handle": handle}]}
        for events, party in ((report["submissions"], author), (report.get("later_submissions", []), later)):
            for s in events:
                identifier = str(s["id"])
                verdict = s["verdict"]
                # An incremental user.status sync can finish judging before the next signed
                # report. Never replace a final verdict with an older pending snapshot.
                raw = tracker.submissions.get(identifier)
                if verdict in PENDING and raw and raw.get("verdict") not in PENDING:
                    verdict = raw["verdict"]
                tracker.submissions[identifier] = {
                    "id": s["id"], "mashupId": cid, "creationTimeSeconds": s["at"],
                    "problem": originals[cid][s["letter"]], "verdict": verdict, "author": party,
                }
