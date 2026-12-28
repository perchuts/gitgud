"""Blind Codeforces mashups: selection, browser manifests and durable local records.

The browser only needs a name, duration and ordered problem codes. Keep the seed, source
metadata, participants, notes and results on this machine. Creating a record starts no clock.

The browser script (userscripts/gitgud-mashup.user.js) checks the same manifest, so keep both checks in sync. It never logs
in, shares, submits, registers or picks the start, and its only click that saves something follows the user's own.
"""

import argparse
import base64
import json
import random
import re
import secrets
from collections import Counter, defaultdict
from pathlib import Path
from string import ascii_uppercase
from typing import Callable, NamedTuple

from gitgud_assignment import Assignment, can_fill
from gitgud_render import table
from gitgud_training import PENDING, date_label, file_lock, key, merge_changes, save_json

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
# "(Easy Version)", "(Hard Version)", "(Version 2)" at the end of a title.
VERSION_LABEL = re.compile(r"\s*\([^()]*\bversion\b[^()]*\)\s*$", re.IGNORECASE)
PREFERRED_ROUND_WEIGHT = 3  # Div. 1 and combined rounds, before the topic overlap discount
STANDALONE_DIV2_WEIGHT = 3  # --contiguous: Div. 2 rounds that ran without another division, against any other round
ACTIONS = ("generate", "list", "status", "open", "export", "import", "manual", "attach",
           "note", "grade", "report", "resubmit")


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


def whole_number(value):
    if not re.fullmatch("[0-9]+", value):
        raise argparse.ArgumentTypeError(f"expected a whole number from 0 up, not {value!r}")
    return int(value)


def add_defaults(parser, parse_divs):
    """The mashup options that the config file can hold, so that every command accepts them. `parse_divs` reads a list for --divs."""
    def reserve(value):
        divs, colon, minimum = value.rpartition(":")
        if not colon:
            raise argparse.ArgumentTypeError(f"expected DIVS:N, like 1,combined:10, not {value!r}")
        return parse_divs(divs), whole_number(minimum)

    group = parser.add_argument_group("mashup defaults (also accepted in config profiles)")
    group.add_argument("--preset", default="trio", help="trio (default), four or a custom mashup preset")
    group.add_argument("--duration", type=int, metavar="MIN", help="override the mashup duration in minutes")
    group.add_argument("--define-preset", type=preset_definition, action="append", default=[],
                       metavar="NAME:MIN:LOW-HIGH,...", help="define an ordered mashup preset, repeatable")
    group.add_argument("--benchmark-range", type=rating_range, default="2300-2499", metavar="LOW-HIGH",
                       help="pre-contest ratings for the mashup report's comparison (default: 2300-2499)")
    group.add_argument("--preserve-divs", type=parse_divs, metavar="DIVS",
                       help="which untouched rounds --preserve-unseen saves in mashups, like 1,combined: the others are used as freely as "
                            "touched ones. A preference (default: all of them, in favor of touched rounds)")
    group.add_argument("--no-preserve-divs", dest="preserve_divs", action="store_const", const=None,
                       help="back to the default --preserve-unseen")
    group.add_argument("--contiguous", action=argparse.BooleanOptionalAction, default=False,
                       help="take consecutive letters of one round, in their order, instead of mixing rounds (default: off)")
    group.add_argument("--contiguous-tolerance", type=whole_number, default=0, metavar="N",
                       help="with --contiguous, accept ratings up to N points outside the preset's ranges, only if nothing fits them "
                            "exactly (default: 0)")
    group.add_argument("--reserve-contests", type=reserve, metavar="DIVS:N",
                       help="never leave a participant with fewer than N untouched rounds of these divisions together, between --from-year "
                            "and --to-year, like 1,combined:10. A hard limit (default: none, also with N = 0)")
    group.add_argument("--no-reserve-contests", dest="reserve_contests", action="store_const", const=None,
                       help="remove that limit")


CHOOSING_HELP = """choosing the problems:
  gitgud mashup --preserve-divs 1,combined         save untouched Div. 1 and combined rounds if a complete mashup
                                                   is possible without them, else touch as few as possible
  gitgud mashup --reserve-contests 1,combined:10   never go below 10 untouched ones: rather no mashup at all
  gitgud mashup --contiguous                       consecutive letters of one round, like its C, D, E as A, B, C
  gitgud mashup --contiguous --contiguous-tolerance 100
                                                   the same; ratings 100 points off are accepted if nothing fits exactly
The first is a preference, which --no-preserve-unseen turns off. The second is a limit: only --no-reserve-contests or
N = 0 removes it. All can go in a config profile; --no-contiguous, --no-preserve-divs and --no-reserve-contests undo them."""


def add_options(parser):
    parser.usage = "%(prog)s [ACTION [ARGS...]] [options]"
    parser.epilog = f"{CHOOSING_HELP}\n\n{parser.epilog}"
    parser.add_argument("action", nargs="?", choices=ACTIONS, default="generate",
                        help="generate (default), list, status, open, export FILE, import FILE, manual "
                             "(reveals codes), attach CONTEST_ID, note [CONTEST_ID] LETTER [TEXT [CONFIDENCE]], "
                             "grade [CONTEST_ID] [GRADES] (which ideas were correct, like 2+ 5-), report or resubmit")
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
    usage, args.gym_id = required.get(action, ""), None
    if action in ("note", "grade"):
        # Like `gitgud note` and `gitgud vc grade`: what is missing is asked for. gitgud.parse_note checks the words
        # after the letter (and suggests quotes), gitgud.note_grades the grades.
        if args.values and args.values[0].isascii() and args.values[0].isdigit():
            args.gym_id = int(args.values.pop(0))
        if action == "note" and (not args.values or not re.fullmatch("[A-Za-z]", args.values[0])):
            parser.error('usage: gitgud mashup note [CONTEST_ID] LETTER ["TEXT" [CONFIDENCE]]')
        if args.gym_id is not None and args.local_id:
            parser.error("name the mashup by its CONTEST_ID in the Gym or with --id, not both")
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


def task_label(index):
    """F1 and F2 are versions of one task: F."""
    return index.rstrip("0123456789") or index


def task_keys(p, identify):
    """What tells that two problems are the same task to someone solving blind: the copies in other
    divisions, and the easy and hard versions, which give each other away. Problems that share any
    key are the same task. Versions are F1 and F2 (whatever their titles) or, in newer rounds,
    separate letters with the same title apart from the version label. The raw code still matches
    when an old cache lacks the title."""
    keys = {identify(p), ("key", key(p)), ("task", p["contestId"], task_label(p["index"]))}
    title, versions = VERSION_LABEL.subn("", p.get("name") or "")
    return keys | {("title", p["contestId"], title.casefold())} if versions else keys


def group_tasks(problems, identify):
    """{problem code: task}, with one task for all problems linked by their task_keys()."""
    tasks = {}  # key -> task
    for p in problems:
        keys = task_keys(p, identify)
        linked = {tasks[k] for k in keys if k in tasks}
        task = min(linked, default=key(p))
        if len(linked) > 1:  # this problem joins tasks that looked separate so far
            tasks = {k: task if other in linked else other for k, other in tasks.items()}
        tasks.update(dict.fromkeys(keys, task))
    return {key(p): tasks["key", key(p)] for p in problems}


def exposed_keys(p, tracker):
    """The task_keys() that seeing a problem gives away: the catalog lists a shared task under one division only, and its versions
    with it."""
    listed = tracker.catalog.get(tracker.identify(p), p)
    return task_keys(p, tracker.identify) | task_keys(listed, tracker.identify)


def contests_touched(tracker):
    """A function: problem -> every contest that exposure() would call touched because of it. It knows the whole catalog, so filters
    can't hide the Div. 1 round that a Div. 2 problem comes from."""
    contests = defaultdict(set)
    for p in tracker.by_code.values():
        for k in task_keys(p, tracker.identify):
            contests[k].add(p["contestId"])
    return lambda p: {p["contestId"]}.union(*(contests[k] for k in exposed_keys(p, tracker) if k in contests))


def exposure(user, tracker, records, notebook=None):
    """Include attempts even without a verdict, skipped suggestions, and all reserved letters."""
    seen, touched = set(), set()

    def mark(p):
        if p and "contestId" in p and "index" in p:
            p = tracker.by_code.get(key(p), p)
            seen.update(exposed_keys(p, tracker))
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
            reserved.update(exposed_keys(p, tracker))
    # A submission in Div. 2 can touch a Div. 1 round even when the catalog lists only Div. 1.
    for p in tracker.by_code.values():
        if has_problem(p, seen, tracker.identify):
            touched.add(p["contestId"])
    return seen, touched, reserved


def has_problem(problem, tasks, identify):
    return not tasks.isdisjoint(task_keys(problem, identify))


# --- Selection ----------------------------------------------------------------

class Limits(NamedTuple):
    """Which untouched rounds a mashup may touch, by contest ID. One is touched by a problem of it or by a copy of one in another round.
    Each participant's untouched rounds are their own. This is never derived from the counts that select() prefers rounds by."""
    touches: Callable  # see contests_touched()
    reserves: list     # --reserve-contests, a hard limit: (the rounds that one participant hasn't touched, how many of them may go) each
    to_save: Counter   # --preserve-divs, a preference: {round: how many participants haven't touched it}
    scoped: bool       # whether --preserve-divs applies, even if nothing is left to save

    def costs(self, problems):
        """{problem code: the rounds in these limits that it touches}"""
        limited = set(self.to_save).union(*(rounds for rounds, _ in self.reserves))
        return {key(p): self.touches(p) & limited for p in problems} if limited else {}

    def sparing(self, pools, costs):
        """(the Assignment that touches the fewest rounds to save, how many). Only for pools that can be filled within the reserves."""
        for most in range(len(self.to_save) + 1):  # with all of them allowed it is no limit
            plan = Assignment(pools, costs, [*self.reserves, (set(self.to_save), most)] if self.to_save else self.reserves)
            if plan.possible():
                return plan, most


NO_LIMITS = Limits(lambda p: set(), [], Counter(), False)


def usable(p):
    """The creator only takes programming problems with an ordinary code."""
    return p.get("type", "PROGRAMMING") == "PROGRAMMING" and bool(ORIGINAL_INDEX.fullmatch(p["index"]))


def select(candidates, ranges, identify, categories, seen, touched, seed, limits=NO_LIMITS):
    """Choose in letter order, keeping only choices that admit a complete contest.

    Prefer already exposed rounds, then fresh sources within the mashup, then the rounds that
    most participants know. A weighted random order favors Div. 1 / combined rounds and new topics
    without hard-filtering either. Each task enters it once, however many copies or versions fit.

    With --preserve-divs, only the rounds to save come last: whether any other is known no longer matters.
    """
    rng = random.Random(seed)
    pools = [{} for _ in ranges]
    eligible = [p for p in sorted(candidates, key=key) if usable(p) and not has_problem(p, seen, identify)]
    tasks = group_tasks(eligible, identify)
    for p in eligible:
        for pool, (low, high) in zip(pools, ranges):
            if low <= p["rating"] <= high:
                pool.setdefault(tasks[key(p)], {})[key(p)] = p
    if not can_fill(pools, set()):
        raise RuntimeError("not enough distinct unseen problems for every slot. "
                           "Try wider year/division filters or another preset.")
    costs = limits.costs(eligible)
    plan = Assignment(pools, costs, limits.reserves)
    if not plan.possible():
        raise RuntimeError("no complete mashup leaves enough untouched rounds (--reserve-contests). "
                           "Try wider year/division filters, another preset or a smaller reserve.")
    if limits.scoped:
        plan, _ = limits.sparing(pools, costs)
    elif touched:
        # Check the whole assignment before ranking individual choices. Otherwise an early
        # letter can consume the last touched-round option for a later, narrower band.
        preferred = []
        for pool in pools:
            tier = {}
            for task, codes in pool.items():
                exposed = {code: p for code, p in codes.items() if touched[p["contestId"]]}
                if exposed:
                    tier[task] = exposed
            preferred.append(tier)
        preferred = Assignment(preferred, costs, limits.reserves)
        if preferred.possible():
            plan = preferred
    selected, used, sources, topics, opened = [], set(), set(), Counter(), set()

    def preferred_round(p):
        return bool(categories(p["contest"]) & {"1", "combined"})

    def exposes(p):
        """The rounds to save that it touches, once for each participant they are new to."""
        return sum(limits.to_save[c] for c in costs.get(key(p), set()) - opened)

    def rank(p):
        """Among the copies of a task, the better known round, then Div. 1, whose entrants the benchmark needs."""
        return exposes(p), -touched[p["contestId"]], not preferred_round(p)

    def representative(codes):
        """One problem per task. Between versions of one round, any."""
        best = min(map(rank, codes.values()))
        return codes[rng.choice([code for code, p in codes.items() if rank(p) == best])]

    def priority(p):
        weight = PREFERRED_ROUND_WEIGHT if preferred_round(p) else 1
        overlap = sum(topics[t] for t in p.get("tags", []))
        known = 0 if limits.scoped else touched[p["contestId"]]
        return (exposes(p), not known, p["contestId"] in sources, -known, rng.expovariate(weight / (1 + overlap)))

    for i, pool in enumerate(plan.pools):
        choices = [representative(codes) for task, codes in pool.items() if task not in used]
        for choice in sorted(choices, key=priority):
            task = tasks[key(choice)]
            # Copies can touch different rounds, so one of them may do where the representative doesn't.
            p = next((p for p in [choice, *sorted(pool[task].values(), key=rank)]
                      if plan.possible(i + 1, used | {task}, opened | costs.get(key(p), set()))), None)
            if p:
                used.add(task)
                sources.add(p["contestId"])
                topics.update(p.get("tags", []))
                opened |= costs.get(key(p), set())
                selected.append(p)
                break
    return selected


def select_contiguous(candidates, ranges, identify, seen, touched, seed, limits, tolerance, standalone):
    """(problems, tolerance used): consecutive letters of one round, in their order, whatever their ratings do.

    A letter is any version of that problem (C1 or C2) that nobody has seen and whose rating fits. Without one the window doesn't exist:
    nothing is skipped or guessed from a parallel round. Windows that fit exactly come first, whatever they touch: the tolerance is
    only for when there are none. Then come those that touch the fewest rounds to save (without --preserve-divs, those of the best
    known rounds). The draw is between rounds, favoring `standalone` ones, and then between the windows of that round, so having many
    versions gives no advantage.
    """
    rng = random.Random(seed)
    eligible = [p for p in sorted(candidates, key=key) if usable(p) and not has_problem(p, seen, identify)]
    tasks, costs = group_tasks(eligible, identify), limits.costs(eligible)
    rounds = defaultdict(lambda: defaultdict(list))  # contest -> position of the letter -> its versions
    for p in eligible:
        rounds[p["contestId"]][ascii_uppercase.index(p["index"][0])].append(p)
    windows, reserve_forbids = [], False  # (contest, plan, what it exposes)
    for margin in dict.fromkeys((0, tolerance)):
        for contest, letters in rounds.items():
            for start in sorted(letters):
                pools = []
                for position, (low, high) in enumerate(ranges, start):
                    pool = {}
                    for p in letters.get(position, ()):
                        if low - margin <= p["rating"] <= high + margin:
                            pool.setdefault(tasks[key(p)], {})[key(p)] = p
                    pools.append(pool)
                if not can_fill(pools, set()):  # a letter is missing, or two of them are versions of one task
                    continue
                if not Assignment(pools, costs, limits.reserves).possible():
                    reserve_forbids = True
                    continue
                plan, exposed = limits.sparing(pools, costs)
                windows.append((contest, plan, (exposed, limits.to_save[contest]) if limits.scoped else -touched[contest]))
        if windows:
            break
    else:
        raise RuntimeError(f"no round has {len(ranges)} consecutive unseen problems that fit the preset"
                           + (" and leaves enough untouched rounds (--reserve-contests)" if reserve_forbids else "")
                           + ". Try wider years or divisions, a larger --contiguous-tolerance or another preset.")
    best = min(exposed for _, _, exposed in windows)
    by_contest = defaultdict(list)
    for contest, plan, exposed in windows:
        if exposed == best:
            by_contest[contest].append(plan)
    contests = sorted(by_contest)
    contest = rng.choices(contests, [STANDALONE_DIV2_WEIGHT if c in standalone else 1 for c in contests])[0]
    plan, selected, used, opened = rng.choice(by_contest[contest]), [], set(), set()
    for i, pool in enumerate(plan.pools):
        versions = [(task, p) for task, codes in pool.items() for p in codes.values()]
        task, p = next((task, p) for task, p in rng.sample(versions, len(versions))
                       if plan.possible(i + 1, used | {task}, opened | costs.get(key(p), set())))
        used.add(task)
        opened |= costs.get(key(p), set())
        selected.append(p)
    return selected, margin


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


def generate(args, candidates, identify, categories, seen, touched, now, limits=NO_LIMITS, standalone=()):
    """A new record, not saved yet. `standalone` has the contests that --contiguous favors."""
    seed = args.seed if args.seed is not None else secrets.randbits(64)
    mode = {"mode": "contiguous" if args.contiguous else "artificial"}
    if args.contiguous:
        problems, applied = select_contiguous(candidates, args.ranges, identify, seen, touched, seed, limits,
                                              args.contiguous_tolerance, standalone)
        mode.update(contiguous_tolerance=args.contiguous_tolerance, applied_tolerance=applied)
    else:
        problems = select(candidates, args.ranges, identify, categories, seen, touched, seed, limits)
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
                           "preserve_divs": args.preserve_divs and sorted(args.preserve_divs),
                           "profile": args.profile, **mode},
            "handles": args.participants, "originals": originals, "reports": {}, "contest_id": None}


class History:
    """One local record per mashup, with independent reports for each participating handle."""

    def __init__(self, path):
        self.path = Path(path)
        self.records = self.read()
        self.base = json.dumps(self.records)  # what this process started from: see save()

    def read(self):
        """The records on disk; [] only if the file doesn't exist. Unreadable data raises: these are
        selections and results that can't be rebuilt, so they are never overwritten."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data["version"] != 1 or not isinstance(data["mashups"], list):
                raise ValueError
            for item in data["mashups"]:
                validate_manifest(item["manifest"])
                if (not isinstance(item["handles"], list) or not isinstance(item["reports"], dict)
                        or not isinstance(item["created_at"], int) or not isinstance(item["preset"], str)
                        or item["contest_id"] is not None and type(item["contest_id"]) is not int):
                    raise TypeError
            return data["mashups"]
        except FileNotFoundError:
            return []
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError(f"can't read mashups in {self.path}. Fix or move the file before continuing.") from error

    def save(self, check=None):
        """Write only what this process changed, over what the file says now: another gitgud may have
        attached, synced or generated a mashup since this one read it (see training.merge_changes).
        Callers hold on to their records, so those stay the same objects in memory. `check()` runs with the
        file locked, before anything is written, and raises if what it says now rules this change out."""
        with file_lock(self.path):
            if check:
                check()
            base = json.loads(self.base)
            disk = self.read() if self.path.exists() else base
            save_json(self.path, {"version": 1, "mashups": merge_changes(base, self.records, disk)})
            known = {r["manifest"]["id"] for r in self.records}
            self.records.extend(r for r in disk if r["manifest"]["id"] not in known)
            self.base = json.dumps(self.records)

    def for_handle(self, handle):
        return [r for r in self.records if handle.lower() in r["handles"]]

    def find(self, handle, local_id=None, gym_id=None):
        """The mashup with a local ID or a contest ID in the Gym, else the latest one."""
        for record in reversed(self.for_handle(handle)):
            if (not local_id or record["manifest"]["id"] == local_id) and gym_id in (None, record["contest_id"]):
                return record
        if gym_id is not None:  # known only once the mashup is attached, by hand or by its first sync
            raise RuntimeError(f"none of your mashups is known to be contest {gym_id} in the Gym. `gitgud mashup list` shows their "
                               "IDs, for --id.")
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


def label(record):
    """A mashup in a sentence, by the ID that the user can pass: that of its Gym contest, once it is known."""
    return f"mashup {record['contest_id'] or record['manifest']['id']}"


def contest_ends(records, handle):
    """{local ID: when that participation of `handle` ended}, of the mashups with a report."""
    reports = {r["manifest"]["id"]: r["reports"].get(handle.lower()) for r in records}
    return {local_id: report["started_at"] + report["duration_seconds"] for local_id, report in reports.items() if report}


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
