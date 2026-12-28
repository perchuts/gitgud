"""The command line: every command and its options, and the config file with their defaults (`gitgud config`)."""
import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import gitgud_coach as coach
import gitgud_core as core
import gitgud_digest as digest
import gitgud_hints as hints
import gitgud_mashup as mashup
import gitgud_notes as notes
import gitgud_render as render
import gitgud_skill as skill
import gitgud_training as training

def parse_bar_color(value):
    """A name, "none" or RRGGBB. An optional "#" works on the command line, but starts a comment in
    the config file, so the help shows the form without it."""
    color = value.lower().removeprefix("#")
    if color in render.BAR_COLORS or color == "none" or re.fullmatch("[0-9a-f]{6}", color):
        return color
    raise argparse.ArgumentTypeError(f"unknown color {value!r}, use {', '.join(render.BAR_COLORS)}, none "
                                     "or a hex RRGGBB like ff8800")


def parse_divs(raw):
    divs = {v.strip().lower() for v in raw.split(",") if v.strip()}
    if not divs or not divs <= set(core.DIVS_CHOICES):
        raise argparse.ArgumentTypeError(f"expected a comma-separated list of {', '.join(core.DIVS_CHOICES)}, "
                                         "e.g. 1,combined")
    return divs


DURATION_PATTERN = re.compile(r"(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?")


def parse_duration(raw):
    """Seconds from "45m", "2h", "1h30m", "1d" or a bare number of minutes."""
    text = raw.strip().lower()
    if text.isdigit():
        seconds = int(text) * 60
    else:
        match = DURATION_PATTERN.fullmatch(text)
        if not text or not match:
            raise argparse.ArgumentTypeError("expected a duration like 45m, 2h, 1h30m, 1d or 90 (minutes)")
        days, hours, minutes = (int(v or 0) for v in match.groups())
        seconds = ((days * 24 + hours) * 60 + minutes) * 60
    if seconds <= 0:
        raise argparse.ArgumentTypeError("the duration must be positive")
    return seconds


# "1234C", "1234 C", "1234/C2", or a contest / problemset URL.
PROBLEM_REF = re.compile(r"(?:.*/(?:contest|problemset/problem)/)?(\d+)(?:/problem)?\s*[/:]?\s*([A-Za-z]\d?)/?")


def parse_problem_ref(raw):
    """(contestId, index) from a problem reference like 1234C or a Codeforces problem URL."""
    match = PROBLEM_REF.fullmatch(raw.strip())
    if not match:
        raise argparse.ArgumentTypeError(f"{raw!r} is not a problem; write it like 1234C or paste its URL")
    return int(match.group(1)), match.group(2).upper()


def parse_contest(raw):
    """A contest ID, or "latest" (the newest participation)."""
    if raw == "latest":
        return raw
    if not raw.isdigit() or int(raw) < 1:
        raise argparse.ArgumentTypeError(f"{raw!r} is neither a positive CONTEST_ID nor latest")
    return int(raw)


# A "[name]" line in the config file starts the options of the profile `name`.
PROFILE_HEADER = re.compile(r"\s*\[([\w.-]+)\]\s*(?:#.*)?")


def run_config(args):
    """Access the raw file so even a broken profile can be viewed or repaired."""
    path = Path(core.CONFIG_FILE)
    if args.path:
        print(path)
        return
    if args.show:
        try:
            print(path.read_text(encoding="utf-8"), end="")
        except FileNotFoundError:
            raise RuntimeError("No config yet. Run `gitgud config` to create one.") from None
        return

    command = os.getenv("VISUAL") or os.getenv("EDITOR")
    editor = shlex.split(command) if command else [shutil.which("editor") or "vi"]
    if not editor or not editor[0]:
        raise RuntimeError("Set VISUAL or EDITOR to an editor command.")
    if not path.exists():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.touch(mode=0o600, exist_ok=False)
    try:
        result = subprocess.run([*editor, str(path)])
    except OSError as error:
        raise RuntimeError(f"Could not open {path} with {editor[0]!r}. "
                           f"Check VISUAL or EDITOR. {error}") from error
    if result.returncode:
        raise RuntimeError(f"{editor[0]} exited with status {result.returncode} while editing {path}")


def read_config():
    """(options before any profile, {profile name: its options}) from the config file.

    Options are written exactly as on the command line. A `[name]` line starts a profile:
    the options after it, up to the next `[...]` line, apply only with `--profile name`, so
    switching between training setups is one flag instead of retyping the filters.
    """
    try:
        with open(core.CONFIG_FILE, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return [], {}
    sections, current = {None: []}, None
    for line in lines:
        header = PROFILE_HEADER.fullmatch(line)
        if header:
            current = header.group(1)
            sections.setdefault(current, [])
        else:
            sections[current].append(line)
    split = {name: shlex.split("\n".join(body), comments=True) for name, body in sections.items()}
    return split.pop(None), split


def profile_flag(tokens):
    """The value of the last --profile in `tokens`, or None."""
    chosen = None
    for i, token in enumerate(tokens):
        if token == "--profile" and i + 1 < len(tokens):
            chosen = tokens[i + 1]
        elif token.startswith("--profile="):
            chosen = token.split("=", 1)[1]
    return chosen


def config_args(ap, argv):
    """Default flags from the config file: the options before any profile, then those of the
    profile chosen by --profile (on the command line, else in the file's top part), so the
    profile's options override the general ones and the command line overrides both."""
    general, profiles = read_config()
    name = profile_flag(argv) or profile_flag(general)
    if name is None:
        return general
    if name not in profiles:
        known = ", ".join(profiles) or f"none; add a [{name}] section to {core.CONFIG_FILE}"
        ap.error(f"unknown profile {name!r} (profiles: {known})")
    if profile_flag(profiles[name]) is not None:
        ap.error(f"profile [{name}] in {core.CONFIG_FILE} sets --profile; a profile can't select another one")
    return general + profiles[name]


# Every command; plain `gitgud` (no command) is "next". Only "next" ever picks a problem.
COMMANDS = {
    "next": "show your current problem, or pick a new one if you have none",
    "start": "make a problem you choose the current one, e.g. the next one of the same contest",
    "done": "report on the problem you solved: time worked and/or how it felt",
    "give-up": "close the current problem as given up",
    "skip": "drop the current problem without counting it as a give-up",
    "log": "add a problem you solved outside gitgud, so --smart learns from it",
    "note": "record a thought on your current problem, optionally with a 0-100 confidence",
    "show": "show the current problem without picking one",
    "stats": "your gitgud sessions: times, feelings, completion rate",
    "solved": "all your Codeforces solves by year, month and rating",
    "topics": "what --smart has learned about your weak topics",
    "vc": "virtual contest reports, and your notes while you play one (start, note, notes, finish)",
    "live": "live contest reports (official result, comparison with virtual contests), and your notes during a round",
    "mashup": "generate a blind native Codeforces mashup or review its results",
    "notes": "your practice notes and postmortems, to read or to save as Markdown or CSV (e.g. for an LLM)",
    "digest": "export structured training context for review or external AI agents (Markdown or JSON)",
    "coach": "inspect and record persistent coaching reviews and training objectives",
    "hint": "record, list, evaluate or confirm assistance received while solving",
    "statement": "manage locally captured problem statements",
    "code": "associate and snapshot local solution files for problems",
    "skill": "install, verify or uninstall the portable gitgud Agent Skill",
    "receiver": "save the statements of the problems you open in the browser by themselves (set up once)",
    "config": "open your defaults and profiles in your editor",
}
# Commands that can start a new active problem (and so wrap up a solve they notice first).
PICKING_COMMANDS = ("next", "start")
# Reports are gitgud_render documents: a terminal layout when printing to one, Markdown when piped
# (`--format` overrides; `mashup report` has its own). Other output is always the terminal layout.
REPORT_COMMANDS = ("stats", "solved", "topics", "vc", "live", "notes")
CONTEST_COMMANDS = {"vc": "virtual", "live": "live"}  # -> gitgud_virtual.KINDS
# What `gitgud vc` and `gitgud live` can do with the notes of a contest (see gitgud_contest_notes): action -> (arguments, help).
CONTEST_ACTIONS = {
    "start": ("CONTEST_ID", "open your notes on a contest, a little before or after it begins"),
    "note": ('[CONTEST_ID] PROBLEM ["TEXT" [CONF]]', "add one on problem A, C1... (it asks for what is missing); CONTEST_ID: also later, to upsolve"),
    "status": ("", "which contest is open, since when, and the notes per problem"),
    "notes": ("[CONTEST_ID] [PROBLEM]", "show them: the open contest's, else the latest one's"),
    "grade": ("[CONTEST_ID] [GRADES]", "say which ideas were correct, like 2+ 5-, to check your confidence; without GRADES, gitgud asks"),
    "finish": ("", "close them (optional: reports have the notes anyway, and nothing is deleted)"),
    "move": ("CONTEST_ID NEW_ID|vc|live", "file your latest notes on a contest under another one, after a mistake"),
}
REPORT_FORMATS = ("terminal", "markdown")
AGENT_FORMATS = ("terminal", "markdown", "json")
# Commands that only use the local files and never contact Codeforces (see run_offline; `digest --refresh` syncs read-only).
OFFLINE_COMMANDS = ("note", "notes", "config", "digest", "coach", "hint", "statement", "code", "skill", "receiver")
# Flags from before the subcommands, mapped to what replaced them (for a helpful error).
RENAMED_FLAGS = {
    "--give-up": "gitgud give-up [TIME]",
    "--force-new": "gitgud skip",
    "--active-only": "gitgud show",
    "--spent": "gitgud done TIME (or gitgud give-up TIME)",
    "--stats": "gitgud solved",
    "--solved-history": "gitgud solved",
    "--training-stats": "gitgud stats",
    "--history-window": "--days, e.g. gitgud stats --days 30",
    "--vc-report": "gitgud vc CONTEST_ID",
    "--sync-vcs": "gitgud vc",
    "--vc-history": "gitgud vc --list",
    "--vc-limit": "gitgud vc --limit N",
}


def add_common_options(ap):
    """Options shared by all commands that read defaults from the config file."""
    ap.add_argument("--handle", required=True, help="your Codeforces handle")
    ap.add_argument("--profile", metavar="NAME",
                    help=f"also use the options under [NAME] in {core.CONFIG_FILE}")

    filters = ap.add_argument_group("problem filters")
    filters.add_argument("--min-rating", type=int, default=2200, help="default: 2200")
    filters.add_argument("--max-rating", type=int, default=2500, help="default: 2500")
    filters.add_argument("--from-year", type=int, default=2022, help="earliest contest year (default: 2022)")
    filters.add_argument("--to-year", type=int, default=2100, help="latest contest year (default: no limit)")
    filters.add_argument("--divs", type=parse_divs, default="1,2,educational,combined",
                         help="comma-separated rounds to pick from: 1-4 (plain rounds of that division), "
                              "educational, combined (default: 1,2,educational,combined)")

    picking = ap.add_argument_group("picking")
    picking.add_argument("--count", type=int, default=1, help="problems to suggest (default: 1)")
    picking.add_argument("--smart", action="store_true", help="favor topics you have struggled with")
    picking.add_argument("--training-window", type=int, default=180, metavar="DAYS",
                         help="days of history --smart learns from (default: 180, 0 = all)")
    picking.add_argument("--seed", type=int, help="random seed for reproducible picks")
    picking.add_argument("--preserve-unseen", action=argparse.BooleanOptionalAction, default=True,
                         help="prefer previously touched rounds for practice and mashups (default: on)")
    mashup.add_defaults(ap)

    display = ap.add_argument_group("display")
    # Each has a --no-... form, so that a caller can insist on no spoilers whatever the config file says.
    display.add_argument("--show-details", action=argparse.BooleanOptionalAction, default=False,
                         help="show problem ratings and solve counts (default: off)")
    display.add_argument("--show-topics", action=argparse.BooleanOptionalAction, default=False,
                         help="show problem tags and topic analysis (default: off)")
    display.add_argument("--bar-color", type=parse_bar_color, default="blue", metavar="COLOR",
                         help=f"color of the bars in reports: {', '.join(render.BAR_COLORS)}, none or a hex "
                              "RRGGBB like ff8800 (default: blue)")
    display.add_argument("--no-progress", action="store_true", help="hide progress messages")

    practice_notes = ap.add_argument_group("practice notes (`gitgud note` and `gitgud notes` work without these)")
    practice_notes.add_argument("--notes", action="store_true",
                                help="postmortem questions after `gitgud done` / `give-up`, "
                                     "and reminders to take notes")
    practice_notes.add_argument("--note-reminder", type=int, default=notes.DEFAULT_REMINDER_MINUTES, metavar="MIN",
                                help="with --notes, remind you to take notes once a problem has been open MIN "
                                     f"minutes without any (default: {notes.DEFAULT_REMINDER_MINUTES}, 0 = never)")

    cache = ap.add_argument_group("cache")
    cache.add_argument("--refresh-catalog", action="store_true", help="re-download the problem catalog now")
    cache.add_argument("--refresh-solved-cache", action="store_true",
                       help="re-read your full submission history")

    workspace = ap.add_argument_group("workspace (optional defaults for statements and local solution files)")
    workspace.add_argument("--code-dir", metavar="DIR",
                           help="directory where solution files named like 1817C.cpp live")
    workspace.add_argument("--code-file", metavar="PATH",
                           help="default active solution file (e.g. ~/cp/sol.cpp), never used for closed sessions")
    workspace.add_argument("--statement-inbox", metavar="DIR",
                           help="folder to auto-ingest gitgud-statement-*.json downloads from (e.g. ~/Downloads)")


def command_parser(command):
    command_list = "\n".join(f"  {name:<9} {text}" for name, text in COMMANDS.items())
    ap = argparse.ArgumentParser(
        prog="gitgud" if command == "next" else f"gitgud {command}",
        usage=None if command != "next" else "gitgud [COMMAND] [options]",
        description=(f"{COMMANDS[command]}." if command != "next" else
                     "Pick unsolved Codeforces problems and track your practice.\n\n"
                     f"commands (plain `gitgud` = next):\n{command_list}\n\n"
                     "`gitgud COMMAND --help` describes one command."),
        epilog=f"Options you always use (like --handle) can go in {core.CONFIG_FILE}; "
               "options given on the command line override them.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    if command == "config":
        ap.epilog = (f"Edits {core.CONFIG_FILE} using $VISUAL, then $EDITOR, then the system editor or vi. "
                     "Creates the file if needed. No handle required.")
        view = ap.add_mutually_exclusive_group()
        view.add_argument("--show", action="store_true", help="print the config file without editing it")
        view.add_argument("--path", action="store_true", help="print the config file path")
        return ap
    if command == "skill":
        ap.epilog = "Manages the canonical Agent Skill in skills/gitgud/. No handle required."
        ap.add_argument("action", nargs="?", choices=("install", "status", "uninstall", "snippet"), default="status",
                        help="install, status (default), uninstall, or snippet (global instructions snippet)")
        ap.add_argument("--target", metavar="TARGETS",
                        help=f"comma-separated targets ({', '.join(skill.TARGETS)}; default: {', '.join(skill.DEFAULT_TARGETS)})")
        ap.add_argument("--dir", dest="custom_dir", metavar="DIR", help="install/check/uninstall in a custom skills directory")
        ap.add_argument("--copy", action="store_true", help="copy files instead of symlinking")
        ap.add_argument("--force", action="store_true", help="also replace an unrelated skill in the way, or (install and uninstall) discard "
                                                                  "your own edits to an installed copy")
        ap.add_argument("--format", choices=AGENT_FORMATS, help="terminal, markdown or json")
        return ap
    if command == "receiver":
        ap.epilog = "Works with userscripts/gitgud-statement.user.js. No handle required."
        ap.add_argument("action", nargs="?", choices=("install", "status", "uninstall"), default="status",
                        help="install (prints the code to paste into the script), status (default), or uninstall")
        ap.add_argument("--new-key", action="store_true", help="install: replace the secret key, disconnecting the script")
        ap.add_argument("--format", choices=AGENT_FORMATS, help="terminal, markdown or json")
        return ap
    if command == "mashup":
        mashup.add_options(ap)
    elif command == "digest":
        ap.add_argument("--days", type=int, default=digest.DEFAULT_OVERVIEW_DAYS,
                        help=f"days of history for overview digest (default: {digest.DEFAULT_OVERVIEW_DAYS}, 0 = all)")
        ap.add_argument("--limit", type=int, default=digest.DEFAULT_LIMIT,
                        help=f"max recent items per section in overview (default: {digest.DEFAULT_LIMIT})")
        ap.add_argument("--current", action="store_true", help="focused context for the active individual problem")
        ap.add_argument("--mashup", dest="mashup_selector", metavar="SELECTOR",
                        help="mashup selector: latest, latest-generated, latest-started, latest-finished, upsolving, ID or gym:ID")
        ap.add_argument("--problem", metavar="REF|LETTER",
                        help="problem ref (e.g. 1817C), or mashup letter (e.g. D) when combined with --mashup")
        ap.add_argument("--session", dest="session_id", metavar="ID", help="focused context for one session ID")
        ap.add_argument("--vc", dest="vc_contest_id", type=parse_contest, metavar="CONTEST_ID",
                        help="focused context for a virtual contest report, or for the latest one (latest)")
        ap.add_argument("--live", dest="live_contest_id", type=parse_contest, metavar="CONTEST_ID",
                        help="focused context for a live contest report, or for the latest one (latest)")
        ap.add_argument("--include-code", action="store_true", help="include linked/snapshotted local source code")
        ap.add_argument("--include-statement", action="store_true", help="include locally captured problem statement")
        ap.add_argument("--benchmark", action=argparse.BooleanOptionalAction, default=True,
                        help="include original-round benchmark for finished mashups (default: on)")
        ap.add_argument("--coaching", action=argparse.BooleanOptionalAction, default=True,
                        help="include saved coaching reviews and objectives; --no-coaching gives only the training evidence, "
                             "to assess it before reading earlier interpretations (default: on)")
        ap.add_argument("--refresh", action="store_true",
                        help="explicit read-only sync with Codeforces before building the digest")
        ap.add_argument("--offline", action="store_true", help="use only locally cached data (default)")
        ap.add_argument("--format", choices=AGENT_FORMATS, help="terminal, markdown or json")
    elif command == "coach":
        ap.usage = "%(prog)s [ACTION ...] [options]"
        ap.add_argument("action", nargs="*", metavar="ACTION",
                        help="summary (default), history, show ID, objectives, patterns, review add, "
                             "objective add, objective evaluate ID, objective update ID, objective sessions ID")
        ap.add_argument("--json-stdin", action="store_true", help="read structured JSON payload from stdin")
        ap.add_argument("--json-file", metavar="FILE", help="read structured JSON payload from FILE")
        ap.add_argument("--days", type=int, default=0, help="filter history to last DAYS days (0 = all)")
        ap.add_argument("--limit", type=int, default=20, help="max items returned (default: 20, 0 = all)")
        ap.add_argument("--theme", help="filter reviews by theme/keyword")
        ap.add_argument("--problem", help="filter reviews by problem code (e.g. 1817C)")
        ap.add_argument("--mashup", dest="mashup_id", help="filter reviews by mashup local ID")
        ap.add_argument("--active", action="store_true", help="list active objectives only")
        ap.add_argument("--proposed", action="store_true", help="list proposed objectives only")
        ap.add_argument("--due", action="store_true", help="list objectives due for evaluation")
        ap.add_argument("--all", dest="all_objectives", action="store_true", help="list objectives in all statuses")
        ap.add_argument("--status", choices=coach.OBJECTIVE_STATUSES, help="objective status filter or update target")
        ap.add_argument("--summary", help="review or evaluation summary")
        ap.add_argument("--scope", choices=coach.REVIEW_SCOPES, help="review scope kind")
        ap.add_argument("--scope-label", help="human label for review scope")
        ap.add_argument("--fact", action="append", default=[], help="observed fact (repeatable)")
        ap.add_argument("--interpretation", action="append", default=[], help="coach interpretation/hypothesis (repeatable)")
        ap.add_argument("--recommendation", action="append", default=[], help="actionable recommendation (repeatable)")
        ap.add_argument("--title", help="objective title")
        ap.add_argument("--description", help="objective description/rationale")
        ap.add_argument("--intervention", help="concrete behavior/intervention to practice")
        ap.add_argument("--success-criteria", help="measurable success criteria")
        ap.add_argument("--origin-review", help="originating review ID")
        ap.add_argument("--horizon-mashups", type=int, metavar="N", help="evaluate after next N finished mashups")
        ap.add_argument("--horizon-sessions", type=int, metavar="N", help="evaluate after next N finished sessions")
        ap.add_argument("--horizon-days", type=int, metavar="N", help="evaluate after N days")
        ap.add_argument("--agree", action="store_true", help="explicit user agreement to activate an objective")
        ap.add_argument("--verdict", choices=coach.EVALUATION_VERDICTS, help="objective evaluation verdict")
        ap.add_argument("--reason", help="reason for status change")
        ap.add_argument("--conclusion", help="final conclusion on closing an objective")
        ap.add_argument("--follow-up", help="follow-up action after evaluation")
        ap.add_argument("--source-agent", help="agent name (optional provenance)")
        ap.add_argument("--source-model", help="model name (optional provenance)")
        ap.add_argument("--idempotency-key", help="deduplication key for safe retries")
        ap.add_argument("--format", choices=AGENT_FORMATS, help="terminal, markdown or json")
    elif command == "hint":
        ap.add_argument("action", nargs="?", choices=("record", "list", "show", "evaluate", "confirm-independent", "track"),
                        default="list", help="record, list (default), show ID, evaluate ID, confirm-independent, or track")
        ap.add_argument("hint_id", nargs="?", metavar="ID", help="hint ID for show / evaluate")
        ap.add_argument("--level", type=int, choices=tuple(hints.HINT_LEVELS), help="hint intensity 1-5")
        ap.add_argument("--type", dest="category", choices=hints.HINT_CATEGORIES, default="conceptual",
                        help="assistance category (default: conceptual)")
        ap.add_argument("--phase", choices=hints.HINT_PHASES, help="solving, upsolve, or post_solve (auto-inferred if omitted)")
        ap.add_argument("--text", help="hint content or concise summary")
        ap.add_argument("--stdin", action="store_true", help="read hint text from stdin")
        ap.add_argument("--json-stdin", action="store_true", help="read structured JSON payload from stdin")
        ap.add_argument("--json-file", metavar="FILE", help="read structured JSON payload from FILE")
        ap.add_argument("--problem", help="problem ref (e.g. 1817C), or letter when combined with --mashup")
        ap.add_argument("--mashup", dest="mashup_selector", help="mashup selector or local ID")
        ap.add_argument("--session", dest="session_id", help="session ID")
        ap.add_argument("--code-snapshot", help="associated code snapshot ID")
        ap.add_argument("--source-agent", help="agent name")
        ap.add_argument("--source-model", help="model name")
        ap.add_argument("--idempotency-key", help="deduplication key for safe retries")
        ap.add_argument("--days", type=int, default=0, help="filter list to last DAYS days (0 = all)")
        ev = ap.add_mutually_exclusive_group()
        ev.add_argument("--helpful", action="store_true", help="mark hint helpful")
        ev.add_argument("--unhelpful", action="store_true", help="mark hint unhelpful")
        ev.add_argument("--too-revealing", action="store_true", help="mark hint too revealing")
        ev.add_argument("--clear", action="store_true", help="clear hint evaluation")
        ap.add_argument("--note", dest="eval_note", help="optional note when evaluating a hint")
        ap.add_argument("--format", choices=AGENT_FORMATS, help="terminal, markdown or json")
    elif command == "statement":
        ap.add_argument("action", nargs="?", choices=("show", "save", "import", "list"), default="list",
                        help="show, save, import [FILE|DIR], or list (default)")
        ap.add_argument("path", nargs="?", metavar="PATH", help="file or directory for import/save")
        ap.add_argument("--problem", help="problem ref (e.g. 1817C), or letter with --mashup")
        ap.add_argument("--mashup", dest="mashup_selector", help="mashup selector or local ID")
        ap.add_argument("--session", dest="session_id", help="session ID")
        ap.add_argument("--file", dest="source_file", metavar="FILE", help="read statement JSON or markdown from FILE")
        ap.add_argument("--stdin", action="store_true", help="read statement JSON or markdown from stdin")
        ap.add_argument("--clipboard", action="store_true", help="read statement JSON or markdown from clipboard")
        ap.add_argument("--title", help="optional title when saving plain markdown")
        ap.add_argument("--format", choices=AGENT_FORMATS, help="terminal, markdown or json")
    elif command == "code":
        ap.add_argument("action", nargs="?", choices=("link", "snapshot", "show", "list"), default="list",
                        help="link FILE, snapshot [FILE], show, or list (default)")
        ap.add_argument("path", nargs="?", metavar="FILE", help="solution file path for link/snapshot")
        ap.add_argument("--problem", help="problem ref (e.g. 1817C), or letter with --mashup")
        ap.add_argument("--mashup", dest="mashup_selector", help="mashup selector or local ID")
        ap.add_argument("--session", dest="session_id", help="session ID")
        ap.add_argument("--label", default="discussion",
                        help="snapshot label (e.g. current, discussion, rejected, accepted, upsolve)")
        ap.add_argument("--phase", choices=hints.HINT_PHASES, default="solving", help="solving, upsolve, or post_solve")
        ap.add_argument("--submission-id", type=int, help="user-claimed submission ID (stored as unverified)")
        ap.add_argument("--snapshot", dest="snapshot_id", metavar="ID", help="show a specific snapshot ID")
        ap.add_argument("--format", choices=AGENT_FORMATS, help="terminal, markdown or json")
    elif command == "done":
        ap.add_argument("report", nargs="*", metavar="TIME|FEEL",
                        help="time you actually worked (45m, 1h30m, 90 = minutes) and/or how it felt: "
                             + ", ".join(training.FEELINGS) + "; either order")
    elif command == "start":
        ap.add_argument("problem", type=parse_problem_ref, metavar="PROBLEM",
                        help="the problem to work on, e.g. 1234D or its Codeforces URL")
    elif command == "log":
        ap.add_argument("problem", type=parse_problem_ref, metavar="PROBLEM",
                        help="the problem you solved, e.g. 1234C or its Codeforces URL")
        ap.add_argument("report", nargs="*", metavar="TIME|FEEL",
                        help="as for `gitgud done`: time you worked and/or how it felt, either order")
    elif command == "give-up":
        ap.add_argument("time", nargs="?", type=parse_duration, metavar="TIME",
                        help="time you actually worked on it (e.g. 2h)")
    elif command == "note":
        ap.usage = '%(prog)s ["TEXT" [CONFIDENCE]] [options]'
        ap.add_argument("note", nargs="*", metavar="TEXT",
                        help="your thought, in quotes, then optionally how sure you are that it's right (0-100); "
                             "without TEXT, gitgud asks for both")
    if command in ("stats", "solved", "notes"):
        ap.add_argument("--days", type=int, default=0, help="only the last DAYS days (default: 0 = all)")
    if command in REPORT_COMMANDS:
        ap.add_argument("--format", choices=REPORT_FORMATS + (("csv",) if command == "notes" else ()),
                        help="terminal: aligned and colored for reading; markdown: for saving or pasting"
                             + ("; csv: one row per attempt" if command == "notes" else "")
                             + " (default: terminal when printing to one, else markdown)")
    if command == "notes":
        ap.add_argument("--max-break", type=int, default=notes.DEFAULT_MAX_BREAK_MINUTES, metavar="MIN",
                        help="leave solves whose time open exceeds your reported working time by more than MIN "
                             f"minutes out of the timing statistics (default: {notes.DEFAULT_MAX_BREAK_MINUTES})")
    if command in CONTEST_COMMANDS:
        ap.usage = "%(prog)s [CONTEST_ID] [options]\n       %(prog)s ACTION [ARGS...] [options]"
        ap.description += "\n\nactions on your notes (all offline; nothing happens on Codeforces):\n" + "\n".join(
            f"  {f'{action} {arguments}':<42} {text}" for action, (arguments, text) in CONTEST_ACTIONS.items())
        ap.add_argument("words", nargs="*", metavar="CONTEST_ID | ACTION",
                        help=f"analyze your latest {CONTEST_COMMANDS[command]} participation in this contest (default: your recent ones); "
                             "or an action, see above")
        ap.add_argument("--limit", type=int, default=5, help=f"recent {CONTEST_COMMANDS[command]} contests to analyze (default: 5)")
        ap.add_argument("--list", action="store_true", help="list saved reports instead")
    add_common_options(ap)
    return ap


def parse_args(argv=None):
    """Parse `gitgud [COMMAND] [options]`. The command must come first; config-file options
    are put before the command-line ones so the latter override them."""
    argv = sys.argv[1:] if argv is None else list(argv)
    command = "next"
    if argv and not argv[0].startswith("-"):
        if argv[0] not in COMMANDS:
            command_parser("next").error(
                f"unknown command {argv[0]!r}; choose from {', '.join(COMMANDS)}")
        command, argv = argv[0], argv[1:]
    if command == "mashup" and mashup.wants_report_help(argv):
        mashup.report_help().print_help()
        sys.exit()
    ap = command_parser(command)
    ap.set_defaults(command=command)
    if command in ("config", "skill", "receiver"):
        return ap.parse_args(argv)  # No handle or valid config required.
    combined = config_args(ap, argv) + argv
    for token in combined:
        flag = token.split("=", 1)[0]
        if flag in RENAMED_FLAGS:
            ap.error(f"{flag} is gone; use `{RENAMED_FLAGS[flag]}` instead")
    args = ap.parse_args(combined)
    if command == "mashup":
        mashup.check_options(ap, args)
        if args.action == "note":
            named = f"{args.gym_id} " if args.gym_id is not None else ""
            args.text, args.confidence = parse_note(ap, args.values[1:], f"gitgud mashup note {named}{args.values[0].upper()}")
        elif args.action == "grade":
            args.grades = " ".join(args.values)  # note_grades checks them, knowing how many notes there are
    elif command == "digest":
        if args.refresh and args.offline:
            ap.error("--refresh and --offline can't be used together")
        scopes = sum(bool(x) for x in (args.current, args.mashup_selector, args.session_id, args.vc_contest_id is not None,
                                        args.live_contest_id is not None,
                                        args.problem is not None and not args.mashup_selector))
        if scopes > 1:
            ap.error("choose at most one scope: --current, --mashup, --problem, --session, --vc, or --live")
        if args.limit < 1:
            ap.error("--limit must be at least 1")
    elif command == "coach":
        if args.json_stdin and args.json_file:
            ap.error("use either --json-stdin or --json-file, not both")
        if args.limit < 0:
            ap.error("--limit must be nonnegative")
    elif command == "hint":
        if args.json_stdin and args.json_file:
            ap.error("use either --json-stdin or --json-file, not both")
        if args.action in ("show", "evaluate") and not args.hint_id:
            ap.error(f"usage: gitgud hint {args.action} HINT_ID")
        if args.action == "evaluate" and not (args.helpful or args.unhelpful or args.too_revealing or args.clear):
            ap.error("pass one of --helpful, --unhelpful, --too-revealing, or --clear")
    elif command == "code":
        if args.action == "link" and not args.path:
            ap.error("usage: gitgud code link FILE [target options]")
    if args.count < 1:
        ap.error("--count must be at least 1")
    if args.training_window < 0 or getattr(args, "days", 0) < 0:
        ap.error("--training-window and --days must be nonnegative")
    if command in CONTEST_COMMANDS:
        if args.limit < 1:
            ap.error("--limit must be positive")
        if args.list and args.words:
            ap.error("--list shows saved reports; it doesn't take a CONTEST_ID or an action")
        parse_contest_words(ap, args)
    if args.note_reminder < 0 or getattr(args, "max_break", 0) < 0:
        ap.error("--note-reminder and --max-break must be nonnegative")
    if command in ("done", "log"):
        args.spent, args.felt = parse_report(ap, args.report)
    elif command == "give-up":
        args.spent, args.felt = args.time, None
    elif command == "note":
        args.text, args.confidence = parse_note(ap, args.note)
    return args


def parse_note(ap, words, command="gitgud note"):
    """(text, confidence or None) from `gitgud note TEXT [CONFIDENCE]` (or the words after the
    letter of `gitgud mashup note`); (None, None) without words, so that gitgud asks for them.
    More words mean the note wasn't quoted: refuse rather than guess which word is the confidence."""
    if not words:
        return None, None
    quote = f'put the note in quotes, e.g. {command} "maybe greedy by deadline" 60'
    if len(words) > 2:
        ap.error(f"too many words: {quote}")
    text = notes.clean(words[0])
    if not text:
        ap.error("the note is empty")
    if len(words) == 1:
        return text, None
    try:
        return text, notes.parse_confidence(words[1])
    except ValueError as error:
        ap.error(f"{error}; if it's part of the note, {quote}")


def parse_contest_words(ap, args):
    """What `gitgud vc` / `gitgud live` is asked for: a report (args.action is None) on args.contest_id or on the recent
    contests, or one of CONTEST_ACTIONS with its arguments."""
    words = list(args.words)
    args.action = words.pop(0) if words and words[0] in CONTEST_ACTIONS else None
    args.contest_id = args.index = args.text = args.confidence = args.grades = args.moved_to = None
    command = f"gitgud {args.command}" + (f" {args.action}" if args.action else "")

    def contest(word):
        if not word.isascii() or not word.isdigit() or int(word) < 1:
            ap.error(f"{word!r} isn't a CONTEST_ID, the number in the contest's address"
                     + ("" if args.action else f", nor an action ({', '.join(CONTEST_ACTIONS)})"))
        return int(word)

    def problem(word):
        if not word.isascii() or not mashup.ORIGINAL_INDEX.fullmatch(word.upper()):
            ap.error(f"{word!r} isn't a problem of the contest: write only its letter, and its number if it has one, like C or D1")
        return word.upper()

    def expect(counts):
        if len(words) not in counts:
            ap.error(f"usage: {command} {CONTEST_ACTIONS[args.action][0] if args.action else '[CONTEST_ID]'}".rstrip())

    if args.action in ("note", "notes", "grade") and words:  # they can name a contest first
        together = re.fullmatch(r"([0-9]+)([A-Za-z].*)", words[0])
        if together and args.action != "grade":
            words[:1] = together.groups()  # 2229C is problem C of 2229
        if words[0].isdigit():
            args.contest_id = contest(words.pop(0))
    if args.action == "note":
        if not words:
            expect((1,))
        args.index = problem(words[0])
        named = f"{args.contest_id} " if args.contest_id else ""
        args.text, args.confidence = parse_note(ap, words[1:], f"{command} {named}{args.index}")
    elif args.action == "notes":
        if words:
            args.index = problem(words.pop(0))
        expect((0,))
    elif args.action == "grade":
        args.grades = " ".join(words)
        try:
            notes.parse_grades(args.grades, sys.maxsize)  # how many notes there are is only known later
        except ValueError as error:
            ap.error(str(error))
    elif args.action == "move":
        expect((2,))
        args.contest_id = contest(words[0])
        args.moved_to = ((CONTEST_COMMANDS[words[1]], args.contest_id) if words[1] in CONTEST_COMMANDS
                         else (CONTEST_COMMANDS[args.command], contest(words[1])))
    elif args.action in ("status", "finish"):
        expect((0,))
    else:
        expect((1,) if args.action == "start" else (0, 1))
        args.contest_id = contest(words[0]) if words else None


def parse_report(ap, words):
    """(seconds or None, feeling or None) from `gitgud done` arguments, in any order."""
    seconds = felt = None
    for word in words:
        if word.lower() in training.FEELINGS:
            if felt is not None:
                ap.error("give at most one feeling (easy, ok or hard)")
            felt = word.lower()
            continue
        if seconds is not None:
            ap.error(f"unexpected {word!r}: give at most one TIME and one FEEL (easy, ok or hard)")
        try:
            seconds = parse_duration(word)
        except argparse.ArgumentTypeError as error:
            ap.error(f"{word!r} is neither a feeling (easy, ok, hard) nor a time: {error}")
    return seconds, felt
