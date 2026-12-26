"""Install, verify and uninstall the canonical gitgud Agent Skill across local AI clients.

One canonical copy lives in `<repo>/skills/gitgud/`. By default, `gitgud skill install` installs
only the minimum non-redundant set of global discovery locations:
- `shared` (`~/.agents/skills/gitgud`): discovered by Codex CLI, Gemini CLI and Antigravity.
- `claude` (`~/.claude/skills/gitgud`): discovered by Claude Code.

Client-specific paths (`antigravity` -> `~/.gemini/config/skills/gitgud`, `gemini` ->
`~/.gemini/skills/gitgud`, `codex` -> `~/.codex/skills/gitgud`) are available explicitly via
`--target` without creating redundant copies by default.

Prefers symbolic links so updating the repo updates all agents immediately, verifying that
`SKILL.md` resolves through the link, with an automatic or explicit (`--copy`) copy fallback that
records a tree digest in `.gitgud-skill-meta.json`. That digest tells a copy that is merely older than
the repository (updated without asking) from one the user edited, which is only replaced or removed
with `--force`, like an unrelated skill in the way. The canonical source itself is never touched,
not even with `--force`, however a destination leads to it.
"""

import hashlib
import json
import os
import shutil
from pathlib import Path

from gitgud_render import Span, fields, heading, items, para, table, title
from gitgud_training import NotFoundError, ValidationError

SKILL_NAME = "gitgud"
META_FILE = ".gitgud-skill-meta.json"

TARGETS = {
    "shared": {
        "rel": (".agents", "skills", SKILL_NAME),
        "default": True,
        "clients": ["Codex CLI", "Gemini CLI", "Antigravity"],
        "reload": "Codex: start a new session (`/skills`); Gemini CLI: `/skills reload`; "
                  "Antigravity: new conversation (if a symlinked directory isn't listed, use `--copy` "
                  "or register the repo's `skills/` folder in `~/.gemini/config/skills.json`)",
    },
    "claude": {
        "rel": (".claude", "skills", SKILL_NAME),
        "default": True,
        "clients": ["Claude Code"],
        "reload": "Claude Code: start a new session (`/skills` to verify)",
    },
    "antigravity": {
        "rel": (".gemini", "config", "skills", SKILL_NAME),
        "default": False,
        "clients": ["Antigravity (global config, higher precedence than ~/.agents/skills)"],
        "reload": "Antigravity: new conversation (use `--copy` if directory symlinks aren't followed)",
    },
    "gemini": {
        "rel": (".gemini", "skills", SKILL_NAME),
        "default": False,
        "clients": ["Gemini CLI (client-specific path; redundant if `shared` is installed)"],
        "reload": "Gemini CLI: `/skills reload` or restart",
    },
    "codex": {
        "rel": (".codex", "skills", SKILL_NAME),
        "default": False,
        "clients": ["Codex CLI (legacy path; redundant if `shared` is installed)"],
        "reload": "Codex: start a new session",
    },
}
DEFAULT_TARGETS = tuple(name for name, info in TARGETS.items() if info["default"])

GLOBAL_SNIPPET = """## Competitive programming training (`gitgud`)
When I ask about my Codeforces practice, active problem, mashups, virtual contests,
hints, debugging a solution, postmortems, or training objectives/reviews, consult the
`gitgud` skill and retrieve fresh structured context via the `gitgud` CLI instead of
asking me to copy-paste training data."""


def canonical_source():
    """Canonical skill directory inside this repository."""
    return Path(__file__).resolve().parent / "skills" / SKILL_NAME


def tree_digest(directory):
    """Deterministic SHA-256 over all skill files (excluding our copy metadata)."""
    root = Path(directory)
    if not root.is_dir():
        raise NotFoundError(f"canonical skill directory not found at {root}")
    h = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file() and p.name != META_FILE):
        rel = path.relative_to(root).as_posix()
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(path.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def resolve_targets(names=None, custom_dir=None, home=None):
    """Return list of (name, destination Path, clients, reload_note)."""
    base = Path(home).expanduser() if home else Path.home()
    out = []
    if custom_dir:
        dest = Path(custom_dir).expanduser()
        if dest.name != SKILL_NAME:
            dest = dest / SKILL_NAME
        out.append(("custom", dest, ["Custom directory"], "Restart or reload your client as needed"))
        if not names:
            return out
    chosen = list(DEFAULT_TARGETS) if not names else list(names)
    for name in chosen:
        if name not in TARGETS:
            raise ValidationError(f"unknown skill target {name!r}; choose from {', '.join(TARGETS)}")
        info = TARGETS[name]
        out.append((name, base.joinpath(*info["rel"]), info["clients"], info["reload"]))
    return out


def inspect_target(dest, source, expected_hash):
    """Inspect one installation path without modifying it. "protected" marks a place where installing or
    uninstalling would delete or write into the canonical source (or the repository around it)."""
    dest = Path(dest)
    source_resolved = Path(source).resolve()
    place = dest.parent.resolve() / dest.name  # where it really is: a parent folder may be a link into the repo
    if place == source_resolved:
        return {"status": "linked", "mode": "source", "managed": False, "protected": True,
                "points_to": str(source_resolved), "symlink_readable": (dest / "SKILL.md").is_file(),
                "reason": "this path is the canonical skill itself, so there is nothing to install or remove"}
    if source_resolved in place.parents or (place in source_resolved.parents and not dest.is_symlink()):
        return {"status": "conflict", "mode": "directory", "managed": False, "protected": True,
                "reason": f"it overlaps the canonical skill in {source_resolved}; --force won't override this, "
                          "choose another folder"}
    if dest.is_symlink():
        try:
            resolved = dest.resolve(strict=True)
        except OSError:
            return {"status": "broken_link", "mode": "symlink", "managed": True,
                    "points_to": os.readlink(dest), "symlink_readable": False}
        if resolved == source_resolved:
            readable = (dest / "SKILL.md").is_file()
            return {"status": "linked" if readable else "broken_link", "mode": "symlink",
                    "managed": True, "points_to": str(resolved), "symlink_readable": readable}
        return {"status": "conflict", "mode": "symlink", "managed": False,
                "points_to": str(resolved), "symlink_readable": (dest / "SKILL.md").is_file(),
                "reason": f"symlink points to {resolved}, not {source_resolved}; --force replaces the link"}
    if not dest.exists():
        return {"status": "missing", "mode": None, "managed": False}
    if not dest.is_dir():
        return {"status": "conflict", "mode": "file", "managed": False,
                "reason": "a regular file exists at this path; --force replaces it"}
    meta_path = dest / META_FILE
    if not meta_path.is_file():
        return {"status": "conflict", "mode": "directory", "managed": False,
                "reason": "unrelated directory without gitgud skill metadata; refusing to overwrite without --force"}
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"status": "conflict", "mode": "directory", "managed": False,
                "reason": "corrupted skill metadata; inspect or pass --force"}
    if meta.get("skill") != SKILL_NAME:
        return {"status": "conflict", "mode": "directory", "managed": False,
                "reason": "directory belongs to a different skill"}
    current_hash = tree_digest(dest)
    found = {"mode": "copy", "managed": True, "source": meta.get("source"), "installed_hash": current_hash}
    if current_hash == expected_hash:
        return {"status": "copied_current", **found}
    if current_hash == meta.get("tree_sha256"):  # as it was installed: only the repository moved on
        return {"status": "copied_outdated", **found}
    return {"status": "copied_modified", **found,
            "reason": "files in this copy were edited or added since it was installed; save them elsewhere, "
                      "then pass --force to discard them"}


def copy_skill(source, dest, expected_hash):
    dest = Path(dest)
    if dest.is_symlink() or dest.is_file():
        dest.unlink()
    elif dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, dest)
    (dest / META_FILE).write_text(json.dumps({
        "skill": SKILL_NAME, "source": str(Path(source).resolve()), "tree_sha256": expected_hash
    }, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def status(targets=None, custom_dir=None, source=None, home=None):
    src = Path(source) if source else canonical_source()
    expected_hash = tree_digest(src)
    # Inspect all default targets plus any explicitly requested/existing optional targets
    if targets or custom_dir:
        resolved = resolve_targets(targets, custom_dir, home)
    else:
        resolved = resolve_targets(list(TARGETS.keys()), None, home)
    entries = []
    for name, dest, clients, reload_note in resolved:
        info = inspect_target(dest, src, expected_hash)
        is_default = TARGETS.get(name, {}).get("default", True)
        # In default status view, always show default targets and any optional target that is present/conflicting
        if not targets and not custom_dir and not is_default and info["status"] == "missing":
            continue
        entries.append({"target": name, "path": str(dest), "default": is_default,
                        "clients": clients, "reload": reload_note, **info})
    return {
        "skill": SKILL_NAME,
        "canonical_source": str(src.resolve()),
        "tree_sha256": expected_hash,
        "targets": entries,
        "notes": [
            "Local CLI/desktop agents with shell access discover installed skills automatically; "
            "cloud-hosted ChatGPT/web sessions cannot read local ~/.agents/skills/ or execute local gitgud.",
            "Antigravity caveat: if a symlinked skill directory under ~/.agents/skills/ is not listed, "
            "reinstall with `gitgud skill install --target shared --copy` or add the repo's `skills/` "
            "directory to `~/.gemini/config/skills.json`.",
        ],
    }


def install(targets=None, custom_dir=None, copy=False, force=False, source=None, home=None):
    src = Path(source) if source else canonical_source()
    if not (src / "SKILL.md").is_file():
        raise NotFoundError(f"canonical SKILL.md not found in {src}")
    expected_hash = tree_digest(src)
    resolved = resolve_targets(targets, custom_dir, home)
    results = []
    conflicts = []
    for name, dest, clients, reload_note in resolved:
        current = inspect_target(dest, src, expected_hash)
        if current["status"] in ("conflict", "copied_modified") and (not force or current.get("protected")):
            conflicts.append(f"{name} ({dest}): {current.get('reason', 'conflict')}")
            results.append({"target": name, "path": str(dest), "action": "conflict",
                            "clients": clients, "reload": reload_note, **current})
            continue
        if current["status"] == "linked" and (not copy or current.get("protected")):
            results.append({"target": name, "path": str(dest), "action": "up_to_date",
                            "clients": clients, "reload": reload_note, **current})
            continue
        if copy and current["status"] == "copied_current":
            results.append({"target": name, "path": str(dest), "action": "up_to_date",
                            "clients": clients, "reload": reload_note, **current})
            continue
        # Remove existing target before installing
        if dest.is_symlink() or dest.is_file():
            dest.unlink()
        elif dest.exists():
            shutil.rmtree(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        used_mode = "symlink"
        fallback_reason = None
        if copy:
            copy_skill(src, dest, expected_hash)
            used_mode = "copy"
        else:
            try:
                dest.symlink_to(src.resolve(), target_is_directory=True)
                if not (dest / "SKILL.md").is_file():
                    raise OSError("SKILL.md did not resolve through symlink")
            except OSError as error:
                if dest.is_symlink():
                    dest.unlink()
                copy_skill(src, dest, expected_hash)
                used_mode = "copy"
                fallback_reason = str(error)
        after = inspect_target(dest, src, expected_hash)
        action = "updated" if current["status"] in ("copied_outdated", "copied_modified", "broken_link", "linked", "copied_current") else "installed"
        results.append({"target": name, "path": str(dest), "action": action, "mode": used_mode,
                        "clients": clients, "reload": reload_note,
                        **({"fallback_reason": fallback_reason} if fallback_reason else {}), **after})
    payload = {
        "skill": SKILL_NAME,
        "canonical_source": str(src.resolve()),
        "tree_sha256": expected_hash,
        "results": results,
        "conflicts": conflicts,
    }
    return payload


def uninstall(targets=None, custom_dir=None, source=None, home=None, force=False):
    """Remove gitgud's installations: the named targets and/or `custom_dir`, or everywhere it could be when
    neither is given. `force` only discards the user's edits to a copy; unrelated skills always stay."""
    src = Path(source) if source else canonical_source()
    expected_hash = tree_digest(src) if src.is_dir() else ""
    resolved = resolve_targets(targets or (None if custom_dir else list(TARGETS)), custom_dir, home)
    results = []
    skipped_conflicts, skipped_modified = [], []
    for name, dest, clients, _ in resolved:
        current = inspect_target(dest, src, expected_hash)
        if current["status"] == "missing":
            if targets or custom_dir:
                results.append({"target": name, "path": str(dest), "action": "not_installed"})
            continue
        if not current["managed"]:
            skipped_conflicts.append(f"{name} ({dest}): {current.get('reason', 'unmanaged')}")
            results.append({"target": name, "path": str(dest), "action": "skipped_unmanaged", **current})
            continue
        if current["status"] == "copied_modified" and not force:
            skipped_modified.append(f"{name} ({dest}): {current['reason']}")
            results.append({"target": name, "path": str(dest), "action": "skipped_modified", **current})
            continue
        if dest.is_symlink():
            dest.unlink()
        else:
            shutil.rmtree(dest)
        results.append({"target": name, "path": str(dest), "action": "removed", "mode": current["mode"]})
    return {"skill": SKILL_NAME, "results": results, "skipped_unmanaged": skipped_conflicts,
            "skipped_modified": skipped_modified}


def snippet():
    return GLOBAL_SNIPPET


def status_document(data):
    doc = [title(f"gitgud Agent Skill · {data['skill']}"),
           fields([("Canonical source", data["canonical_source"]), ("Digest", data["tree_sha256"][:12])])]
    rows = []
    for t in data["targets"]:
        st = t["status"]
        style = "good" if st in ("linked", "copied_current") else ("bad" if st in ("conflict", "broken_link") else "warn")
        rows.append([t["target"], Span(st, style), t["mode"] or "—", t["path"], ", ".join(t["clients"])])
    doc.append(table([("Target", "<"), ("Status", "<"), ("Mode", "<"), ("Path", "<"), ("Clients", "<")], rows))
    doc += [heading("Reload & environment notes", 3),
            items([t["reload"] for t in data["targets"]] + data["notes"], style="dim")]
    return doc


def install_document(data):
    doc = [title(f"gitgud skill install · {data['skill']}"),
           fields([("Canonical source", data["canonical_source"])])]
    rows = []
    for r in data["results"]:
        style = "bad" if r["action"] == "conflict" else "good"
        rows.append([r["target"], Span(r["action"], style), r.get("mode") or "—", r["path"]])
    doc.append(table([("Target", "<"), ("Result", "<"), ("Mode", "<"), ("Path", "<")], rows))
    if data["conflicts"]:
        doc += [heading("Conflicts (not overwritten)", 3), items(data["conflicts"], style="bad")]
    return doc


def uninstall_document(data):
    doc = [title(f"gitgud skill uninstall · {data['skill']}")]
    if not data["results"]:
        return doc + [para("No managed gitgud skill installations found.")]
    rows = [[r["target"], r["action"], r["path"]] for r in data["results"]]
    doc.append(table([("Target", "<"), ("Result", "<"), ("Path", "<")], rows))
    kept = data["skipped_unmanaged"] + data["skipped_modified"]
    return doc + ([heading("Kept", 3), items(kept, style="warn")] if kept else [])
