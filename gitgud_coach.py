"""Persistent coaching memory: reviews and training objectives that outlive any AI conversation.

An external agent (see skills/gitgud) reads the training data with `gitgud digest`, talks with the
user, and saves what is worth keeping here, so that a different agent days later can pick up
where the last one stopped. Two kinds of records, kept in `coaching.json` next to notes.json
(durable, versioned, written under a file lock, never silently replaced when unreadable):

- a *review*: observed `facts`, the agent's `interpretations` (always tagged as such, with a kind
  and a confidence: a hypothesis stays a hypothesis until a later review says otherwise),
  recommendations, and references that carry enough identifying data to stay useful after the
  caches are deleted. Reviews are never edited: a later one can revise a whole review (`revises`), or
  say what new evidence means for one earlier interpretation (`hypothesis`, its ID "REVIEW_ID#N");
- an *objective*: a concrete behavior to practice for a horizon ("the next 3 mashups"). It starts
  `proposed`; only the user can make it `active` (`agreed_by_user`, checked here, not left to the
  agent's good manners). Status changes and evaluations are only ever appended.

How often agents repeated a diagnosis says nothing about whether it is right, so `recurring_patterns`
keeps apart how much a theme was discussed, on how many training events that rests, and what the
evidence cited for each hypothesis says. It only uses what a record states: nothing is guessed from its
wording, and evidence nobody classified is reported as such.

Everything here works on plain dicts and knows nothing of argparse or printing, so the CLI, tests or
any future adapter use the same functions. The documents at the end render the same dicts.
"""

import json
import re
import secrets
from collections import defaultdict

from gitgud_render import Span, fields, heading, items, para, table, title
from gitgud_training import (DAY, GitgudError, NotFoundError, ValidationError, date_label, update_json_file)

STORE_VERSION = 1
REVIEW_SCOPES = ("problem", "session", "mashup", "vc", "live", "period", "general")
INTERPRETATION_KINDS = ("strength", "weakness", "pattern", "hypothesis", "note")
CONFIDENCE_LEVELS = ("low", "medium", "high")
# What an interpretation says about the hypothesis it names: "refuted" was never right, "outdated" was but no
# longer is (a weakness since corrected). "revised" is never stored: every review stating it was revised.
HYPOTHESIS_STATUSES = ("open", "refuted", "outdated")
EVIDENCE_FIELDS = {"supporting": "supporting_refs", "contradicting": "contradicting_refs", "inconclusive": "inconclusive_refs"}
EVENT_KINDS = ("mashup", "session", "vc", "live", "problem")
MIN_ID_PREFIX = 6               # a shorter prefix of a mashup or session ID isn't taken for it
OBJECTIVE_STATUSES = ("proposed", "active", "completed", "abandoned", "superseded")
CLOSED_STATUSES = ("completed", "abandoned", "superseded")
HORIZON_KINDS = ("mashups", "sessions", "days", "date")
EVALUATION_VERDICTS = ("improving", "mixed", "no_change", "regressed", "inconclusive", "achieved")
DUPLICATE_WINDOW_SECONDS = 300  # an identical review within this window is a retry, not a new review
SUMMARY_REVIEWS = 5             # `gitgud coach` lists this many recent reviews
SUMMARY_PATTERNS = 5
SUMMARY_HYPOTHESES = 3          # per theme there; `gitgud coach patterns` lists them all


# --- Storage -------------------------------------------------------------------

def load_store(path):
    """The whole file ({"version", "handles"}); an empty store only if the file doesn't exist. An
    unreadable or unknown file raises: starting over would overwrite what can't be rebuilt."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {"version": STORE_VERSION, "handles": {}}
    except (OSError, ValueError) as error:
        raise GitgudError(f"can't read your coaching data in {path} ({error}); "
                          "fix or move that file (gitgud won't overwrite it)") from error
    if (not isinstance(data, dict) or data.get("version") != STORE_VERSION
            or not isinstance(data.get("handles"), dict)):
        raise GitgudError(f"{path} isn't coaching data this gitgud understands (expected version {STORE_VERSION}); "
                          "fix or move that file (gitgud won't overwrite it)")
    return data


def mine(store, handle):
    """The records of one handle, created empty on first use."""
    record = store["handles"].setdefault(handle.lower(), {})
    record.setdefault("reviews", [])
    record.setdefault("objectives", [])
    return record


def new_id(prefix, size=6):
    return f"{prefix}_{secrets.token_hex(size)}"


# --- Validation ----------------------------------------------------------------

def text_field(payload, name, required=False, limit=20000):
    value = payload.get(name)
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise ValidationError(f"{name!r} is required")
        return None
    if not isinstance(value, str):
        raise ValidationError(f"{name!r} must be text")
    if len(value) > limit:
        raise ValidationError(f"{name!r} is too long (at most {limit} characters)")
    return value.strip()


def choice(value, allowed, name, default=None):
    if value is None:
        return default
    if value not in allowed:
        raise ValidationError(f"{name!r} must be one of {', '.join(allowed)} (got {value!r})")
    return value


def text_list(payload, name):
    value = payload.get(name)
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ValidationError(f"{name!r} must be a list of non-empty text")
    return [v.strip() for v in value]


def dict_field(payload, name):
    value = payload.get(name)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValidationError(f"{name!r} must be an object")
    return value


def source_field(payload):
    """Which agent wrote this: free text, so another agent can weigh it (and not just trust it)."""
    source = dict_field(payload, "source")
    return {k: str(source[k]) for k in ("agent", "model", "conversation") if source.get(k)}


def key_field(payload):
    key = payload.get("idempotency_key")
    if key is not None and (not isinstance(key, str) or not key.strip() or len(key) > 200):
        raise ValidationError("'idempotency_key' must be short text")
    return key.strip() if key else None


def refs_field(payload, name="refs"):
    """References to training records: {"kind", "id"} plus whatever identifies them even if the
    caches are gone (a problem code and title, a mashup's local ID, the evidence quoted)."""
    value = payload.get(name)
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValidationError(f"{name!r} must be a list of objects with a kind and an id")
    refs = []
    for ref in value:
        if not isinstance(ref, dict) or not isinstance(ref.get("kind"), str) or not ref.get("id"):
            raise ValidationError(f"every item of {name!r} needs a text 'kind' and an 'id'")
        refs.append({**ref, "id": str(ref["id"])})
    return refs


def scope_field(payload):
    scope = payload.get("scope")
    if isinstance(scope, str):
        scope = {"kind": scope}
    if not isinstance(scope, dict):
        raise ValidationError("'scope' is required: an object with a 'kind' (" + ", ".join(REVIEW_SCOPES) + ")")
    kind = choice(scope.get("kind"), REVIEW_SCOPES, "scope.kind")
    if kind is None:
        raise ValidationError("'scope.kind' is required")
    return {**scope, "kind": kind}


def normalized(text):
    return re.sub(r"\s+", " ", text.casefold()).strip()


# --- Reviews ---------------------------------------------------------------------

def parse_facts(payload):
    value = payload.get("facts")
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValidationError("'facts' must be a list")
    facts = []
    for fact in value:
        if isinstance(fact, str) and fact.strip():
            facts.append({"text": fact.strip(), "evidence": None})
        elif isinstance(fact, dict) and isinstance(fact.get("text"), str) and fact["text"].strip():
            facts.append({"text": fact["text"].strip(), "evidence": fact.get("evidence")})
        else:
            raise ValidationError("every fact is text or an object with 'text' and optional 'evidence'")
    return facts


def parse_interpretations(payload):
    """Interpretations are never facts: the default is a low-confidence hypothesis. The optional `hypothesis`,
    `status` and evidence refs say what it means for an earlier one; without them, that stays unknown."""
    value = payload.get("interpretations")
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValidationError("'interpretations' must be a list")
    result = []
    for item in value:
        if isinstance(item, str):
            item = {"text": item}
        if not isinstance(item, dict) or not isinstance(item.get("text"), str) or not item["text"].strip():
            raise ValidationError("every interpretation is text or an object with 'text'")
        tags = item.get("tags", [])
        if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
            raise ValidationError("'tags' of an interpretation must be a list of text")
        hypothesis = text_field(item, "hypothesis", limit=100)
        status = choice(item.get("status"), HYPOTHESIS_STATUSES, "interpretation.status")
        if status in ("refuted", "outdated") and not hypothesis:
            raise ValidationError(f"'status': {status!r} closes an earlier interpretation: name it in 'hypothesis' "
                                  "(\"REVIEW_ID#N\", see `gitgud coach patterns`)")
        result.append({"text": item["text"].strip(),
                       "kind": choice(item.get("kind"), INTERPRETATION_KINDS, "interpretation.kind", "hypothesis"),
                       "confidence": choice(item.get("confidence"), CONFIDENCE_LEVELS, "interpretation.confidence", "low"),
                       "tags": [normalized(t) for t in tags if t.strip()],
                       "hypothesis": hypothesis, "status": status,
                       **{field: refs_field(item, field) for field in EVIDENCE_FIELDS.values()}})
    return result


def add_review(path, handle, payload, now):
    """Save a review. Returns (review, duplicate): a retry returns the saved review, writing nothing. The
    idempotency_key decides when there is one. Without it, only a review with the same content in every
    field within DUPLICATE_WINDOW_SECONDS is a retry, and never one that revises another."""
    if not isinstance(payload, dict):
        raise ValidationError("a review is a JSON object")
    review = {"summary": text_field(payload, "summary", required=True, limit=2000),
              "scope": scope_field(payload), "refs": refs_field(payload), "facts": parse_facts(payload),
              "interpretations": parse_interpretations(payload),
              "recommendations": text_list(payload, "recommendations"),
              "objective_ids": text_list(payload, "objective_ids"),
              "analysis_markdown": text_field(payload, "analysis_markdown", limit=100000),
              "revises": text_field(payload, "revises", limit=100),
              "source": source_field(payload), "idempotency_key": key_field(payload)}

    def mutate(store):
        records = mine(store, handle)
        for old in records["reviews"]:
            same_key = review["idempotency_key"] and old.get("idempotency_key") == review["idempotency_key"]
            same_review = (now - old["created_at"] <= DUPLICATE_WINDOW_SECONDS and not review["revises"]
                           and all(old.get(f) == value for f, value in review.items() if f != "source"))
            if same_key or same_review:
                return old, True
        # objective_ids may name objectives saved right after (they point back with origin_review_id).
        if review["revises"] and review["revises"] not in {r["id"] for r in records["reviews"]}:
            raise NotFoundError(f"no review {review['revises']!r} to revise (see `gitgud coach history`)")
        known = {identifier for r in records["reviews"] for identifier, _ in numbered(r)}
        for interpretation in review["interpretations"]:
            if interpretation["hypothesis"] and interpretation["hypothesis"] not in known:
                raise NotFoundError(f"no interpretation {interpretation['hypothesis']!r} (REVIEW_ID#N, see `gitgud coach patterns`)")
        saved = {"id": new_id("rev"), "created_at": now, **review}
        records["reviews"].append(saved)
        return saved, False

    return update_json_file(path, load_store, mutate)


# --- Objectives ------------------------------------------------------------------

def parse_horizon(value):
    """How long the objective runs: the next N mashups or sessions, N days, or until a date."""
    if value is None:
        return None
    if isinstance(value, str):
        raise ValidationError("'horizon' is an object: {\"kind\": \"mashups\", \"target_count\": 3}")
    kind = choice(value.get("kind"), HORIZON_KINDS, "horizon.kind")
    if kind is None:
        raise ValidationError("'horizon.kind' is required")
    horizon = {"kind": kind, "label": value.get("label")}
    field = {"mashups": "target_count", "sessions": "target_count", "days": "target_days", "date": "due_at"}[kind]
    number = value.get(field)
    if type(number) is not int or number < 1:
        raise ValidationError(f"'horizon.{field}' must be a positive whole number (a timestamp for due_at)")
    horizon[field] = number
    return horizon


def record_status(objective, status, now, reason=None, agreed=False):
    """The one way an objective changes status: appended to its history. Activating it (again) starts its
    evidence over: what was practiced before this agreement doesn't count toward the horizon."""
    if status == objective["status"]:
        return
    objective["status_history"].append({"at": now, "from": objective["status"], "to": status,
                                        "reason": reason, "agreed_by_user": agreed})
    objective["status"] = status
    if status == "active":
        objective.update(agreed_by_user=True, activated_at=now)
        for field in ("closed_at", "horizon_anchor_at"):
            objective.pop(field, None)
    if status in CLOSED_STATUSES:
        objective["closed_at"] = now


def require_agreement(status, current, agreed):
    """An agent can propose an objective, never switch one on by itself. Neither can it reopen one the
    user closed: agreeing once isn't agreeing to take it up again."""
    if status == "active" and current != "active" and not agreed:
        raise ValidationError("activating an objective requires the user's explicit agreement "
                              "(ask them, then pass agreed_by_user / --agree)")


def add_objective(path, handle, payload, now):
    """Save an objective, `proposed` unless the user agreed. Returns (objective, duplicate)."""
    if not isinstance(payload, dict):
        raise ValidationError("an objective is a JSON object")
    status = choice(payload.get("status"), OBJECTIVE_STATUSES, "status", "proposed")
    agreed = payload.get("agreed_by_user") is True
    require_agreement(status, None, agreed)
    objective = {"title": text_field(payload, "title", required=True, limit=300),
                 "description": text_field(payload, "description", limit=5000),
                 "intervention": text_field(payload, "intervention", required=True, limit=5000),
                 "origin_review_id": text_field(payload, "origin_review_id", limit=100),
                 "evidence": text_list(payload, "evidence"), "baseline": payload.get("baseline"),
                 "success_criteria": text_field(payload, "success_criteria", limit=2000),
                 "horizon": parse_horizon(payload.get("horizon")), "relevant_refs": refs_field(payload, "relevant_refs"),
                 "source": source_field(payload), "idempotency_key": key_field(payload)}

    def mutate(store):
        records = mine(store, handle)
        for old in records["objectives"]:
            same_key = objective["idempotency_key"] and old.get("idempotency_key") == objective["idempotency_key"]
            same_text = (old["status"] not in CLOSED_STATUSES and old["title"] == objective["title"]
                         and old["intervention"] == objective["intervention"])
            if same_key or same_text:
                return old, True
        origin = objective["origin_review_id"]
        if origin and origin not in {r["id"] for r in records["reviews"]}:
            raise NotFoundError(f"no review {origin!r} (see `gitgud coach history`)")
        saved = {"id": new_id("obj"), "created_at": now, "updated_at": now, **objective, "status": "proposed",
                 "agreed_by_user": False, "status_history": [{"at": now, "from": None, "to": "proposed",
                                                               "reason": "created", "agreed_by_user": False}],
                 "evaluations": [], "conclusion": None}
        record_status(saved, status, now, "created", agreed)
        records["objectives"].append(saved)
        return saved, False

    return update_json_file(path, load_store, mutate)


def find_objective(records, objective_id):
    for objective in records["objectives"]:
        if objective["id"] == objective_id:
            return objective
    raise NotFoundError(f"no objective {objective_id!r} (see `gitgud coach objectives --all`)")


def update_objective(path, handle, objective_id, updates, now):
    """Edit an objective or change its status. Returns the objective. Changing the horizon restarts
    its count from now (`horizon_anchor_at`), which is how an evaluation extends a trial."""
    if not isinstance(updates, dict):
        raise ValidationError("the update is a JSON object")
    status = choice(updates.get("status"), OBJECTIVE_STATUSES, "status")
    agreed = updates.get("agreed_by_user") is True

    def mutate(store):
        objective = find_objective(mine(store, handle), objective_id)
        if status:
            require_agreement(status, objective["status"], agreed)
            if status == "proposed" and objective["status"] != "proposed":
                raise ValidationError("an objective can't go back to proposed; abandon or supersede it")
            record_status(objective, status, now, text_field(updates, "reason", limit=2000), agreed)
        for name, limit in (("title", 300), ("description", 5000), ("intervention", 5000),
                            ("success_criteria", 2000), ("conclusion", 5000), ("superseded_by", 100)):
            if name in updates:
                objective[name] = text_field(updates, name, required=name in ("title", "intervention"), limit=limit)
        if "baseline" in updates:
            objective["baseline"] = updates["baseline"]
        if "horizon" in updates:
            objective["horizon"] = parse_horizon(updates["horizon"])
            if objective["status"] == "active":  # before that, nothing counts yet
                objective["horizon_anchor_at"] = now
        objective["updated_at"] = now
        return objective

    return update_json_file(path, load_store, mutate)


def evaluate_objective(path, handle, objective_id, payload, now):
    """Append an evaluation (never edited later; a newer one revises it). Returns (evaluation,
    duplicate). An objective nobody agreed to can't be evaluated: that would activate it by the back door."""
    if not isinstance(payload, dict):
        raise ValidationError("an evaluation is a JSON object")
    evaluation = {"verdict": choice(payload.get("verdict"), EVALUATION_VERDICTS, "verdict"),
                  "summary": text_field(payload, "summary", required=True, limit=5000),
                  "facts": parse_facts(payload),
                  "interpretation": text_field(payload, "interpretation", limit=5000),
                  "session_refs": text_list(payload, "session_refs"), "mashup_refs": text_list(payload, "mashup_refs"),
                  "review_id": text_field(payload, "review_id", limit=100),
                  "follow_up": text_field(payload, "follow_up", limit=2000), "source": source_field(payload),
                  "idempotency_key": key_field(payload)}
    if evaluation["verdict"] is None:
        raise ValidationError("'verdict' is required: " + ", ".join(EVALUATION_VERDICTS))
    new_status = choice(payload.get("new_status"), OBJECTIVE_STATUSES, "new_status")
    agreed = payload.get("agreed_by_user") is True

    def mutate(store):
        records = mine(store, handle)
        objective = find_objective(records, objective_id)
        if objective["status"] == "proposed":
            raise ValidationError(f"{objective_id} is only proposed; the user has to agree before it is evaluated "
                                  "(`gitgud coach objective update ID --status active --agree`)")
        for old in objective["evaluations"]:
            if evaluation["idempotency_key"] and old.get("idempotency_key") == evaluation["idempotency_key"]:
                return old, True
        review = evaluation["review_id"]
        if review and review not in {r["id"] for r in records["reviews"]}:
            raise NotFoundError(f"no review {review!r} (see `gitgud coach history`)")
        if new_status:
            require_agreement(new_status, objective["status"], agreed)
            record_status(objective, new_status, now, "evaluation", agreed)
        if "conclusion" in payload:
            objective["conclusion"] = text_field(payload, "conclusion", limit=5000)
        saved = {"id": new_id("eval", 4), "at": now, **evaluation}
        objective["evaluations"].append(saved)
        objective["updated_at"] = now
        for ref in saved["session_refs"]:
            if {"kind": "session", "id": ref} not in objective["relevant_refs"]:
                objective["relevant_refs"].append({"kind": "session", "id": ref})
        for ref in saved["mashup_refs"]:
            if {"kind": "mashup", "id": ref} not in objective["relevant_refs"]:
                objective["relevant_refs"].append({"kind": "mashup", "id": ref})
        return saved, False

    return update_json_file(path, load_store, mutate)


# --- Evidence since an objective began ----------------------------------------------

def finished_sessions(sessions):
    """Practice sessions that ended in a solve or a give-up (what an objective on sessions counts)."""
    return sorted(({"id": s["id"], "at": s["ended_at"], "status": s["status"],
                    "problem": f"{s['problem']['contestId']}{s['problem']['index']}"}
                   for s in sessions if s.get("status") in ("solved", "given_up") and s.get("ended_at")),
                  key=lambda s: s["at"])


def finished_mashups(records, handle):
    """Mashups the handle played to the end (a final report), by start time."""
    done = []
    for record in records:
        report = record.get("reports", {}).get(handle.lower())
        if report and report.get("finished"):
            done.append({"id": record["manifest"]["id"], "at": report["started_at"], "status": "finished",
                         "contest_id": record.get("contest_id")})
    return sorted(done, key=lambda m: m["at"])


def played_contests(reports):
    """The virtual (or live) contests with a saved report, by start time."""
    return sorted(({"id": str(r["contestId"]), "at": r["started_at"]} for r in reports), key=lambda c: c["at"])


class Events:
    """Which training event a reference means: a mashup, a practice session, a virtual or a live contest, else a
    problem. Several reviews of one contest, or evidence from two of its problems, are one event, so counting
    events (and not reviews) is what tells repeated observation from repeated discussion.

    The arguments are the dicts of finished_sessions, finished_mashups and played_contests. They only add
    dates and complete short IDs: an event they don't have (a cleared cache) still counts, undated.
    """

    def __init__(self, sessions=(), mashups=(), contests=(), live=()):
        self.dates = {(kind, e["id"]): e["at"] for kind, found in
                      (("mashup", mashups), ("session", sessions), ("vc", contests), ("live", live)) for e in found}
        self.problems = {s["id"]: s["problem"] for s in sessions}

    def named(self, ref):
        """(kind, id) of the event a review's scope or a reference names, or None."""
        kind = ref.get("kind")
        for owner in ("mashup", "session"):
            identifier = ref.get(owner + "_id") or (ref.get("id") if kind == owner else None)
            if identifier:
                identifier = str(identifier)
                full = [i for k, i in self.dates if k == owner and i.startswith(identifier)]
                return owner, full[0] if len(full) == 1 and len(identifier) >= MIN_ID_PREFIX else identifier
        contest = ("contest_id", "contestId", "id")
        names = {"vc": contest, "live": contest, "problem": ("problem", "id")}.get(kind, ())
        identifier = next((str(ref[name]) for name in names if ref.get(name)), None)
        return (kind, identifier) if identifier else None

    def of_review(self, review):
        """What a review is about: the event in its scope, else (a period, say) those it refers to."""
        scope = self.named(review["scope"])
        return [scope] if scope else [e for e in map(self.named, review["refs"]) if e]

    def cited(self, refs, review):
        """The events some evidence comes from. A problem, a submission or a note is evidence from the contest
        or session that the review is about; without one, it stands for itself."""
        scope = self.named(review["scope"])
        found = []
        for ref in refs:
            event = self.named(ref)
            if scope and (event is None or event[0] == "problem" and scope[0] != "problem"):
                event = scope
            found.append(event or (ref["kind"], ref["id"]))
        return found

    def evidence(self, review, interpretation):
        """{"supporting", "contradicting", "inconclusive", "unclassified"} -> events. Without evidence cited, all it
        says is what the review was about: that is unclassified, never support."""
        found = {name: self.cited(interpretation.get(field) or [], review) for name, field in EVIDENCE_FIELDS.items()}
        return {**found, "unclassified": [] if any(found.values()) else self.of_review(review)}

    def distinct(self, events):
        """Each event once. A problem and the session on it are the same practice."""
        events = dict.fromkeys(events)
        practiced = {self.problems.get(identifier) for kind, identifier in events if kind == "session"}
        return [e for e in events if e[0] != "problem" or e[1] not in practiced]


def objective_progress(objective, sessions, mashups, now, log_since=None):
    """What happened since the objective began, and whether its evaluation is due.

    `sessions` / `mashups` come from finished_sessions / finished_mashups. The count starts when the
    user agreed (or when the horizon was last changed) and an evaluation is due once the horizon is
    reached and nothing evaluated it since: after a "mixed" verdict, a new horizon starts the next trial.

    Sessions live in a cache the user may delete, while objectives don't. `log_since` is when the practice
    log began: if that is after the objective did, sessions may be missing (`evidence_incomplete`), and a
    horizon on sessions that the remaining ones don't reach is neither due nor not due (`is_due` None).
    """
    anchor = objective.get("activated_at")
    if anchor is not None:
        anchor = max(anchor, objective.get("horizon_anchor_at") or 0)
    horizon = objective.get("horizon")
    last = objective["evaluations"][-1]["at"] if objective["evaluations"] else None
    progress = {"anchor_at": anchor, "horizon": horizon, "last_evaluated_at": last, "is_due": False,
                "due_reason": None, "reached_at": None, "since_anchor_sessions": [], "since_anchor_mashups": [],
                "evidence_incomplete": False}
    if objective["status"] != "active" or anchor is None:
        return progress
    progress["since_anchor_sessions"] = [s for s in sessions if s["at"] >= anchor]
    progress["since_anchor_mashups"] = [m for m in mashups if m["at"] >= anchor]
    progress["evidence_incomplete"] = log_since is not None and log_since > anchor
    if horizon is None:
        progress["due_reason"] = "no horizon set"
        return progress
    kind = horizon["kind"]
    if kind in ("mashups", "sessions"):
        counted = progress["since_anchor_" + kind]
        progress["target"] = {"count": len(counted), "of": horizon["target_count"]}
        if len(counted) >= horizon["target_count"]:
            progress["reached_at"] = counted[horizon["target_count"] - 1]["at"]
    else:
        due = anchor + horizon["target_days"] * DAY if kind == "days" else horizon["due_at"]
        if now >= due:
            progress["reached_at"] = due
        progress["target"] = {"due_at": due}
    reached = progress["reached_at"]
    if reached is not None and (last is None or last < reached):
        progress["is_due"] = True
        progress["due_reason"] = f"horizon reached ({kind}) and not evaluated since"
    elif (kind == "sessions" and reached is None and progress["evidence_incomplete"]
          and (last is None or last < log_since)):
        progress["is_due"] = None
        progress["due_reason"] = (f"unknown: the practice log starts on {date_label(log_since)}, after this objective "
                                  "began, so earlier sessions can't be counted; ask the user")
    return progress


# --- Queries -----------------------------------------------------------------------

def numbered(review):
    """[(ID, interpretation)] of a review. The ID is its position, "REVIEW_ID#1" for the first: reviews are never
    edited, so it is stable, and those saved before IDs existed have one, too."""
    return [(f"{review['id']}#{n}", i) for n, i in enumerate(review["interpretations"], 1)]


def revisions(reviews):
    """Review ID -> IDs of the reviews that revise it. The older record itself stays as it was written."""
    found = defaultdict(list)
    for review in reviews:
        if review.get("revises"):
            found[review["revises"]].append(review["id"])
    return found


def find_item(store, handle, item_id):
    """(kind, record) of a review (rev_..., also by the ID of one of its interpretations), objective (obj_...)
    or evaluation (eval_...)."""
    records = mine(store, handle)
    for review in records["reviews"]:
        if review["id"] == item_id.split("#")[0]:
            return "review", {**review, "revised_by": revisions(records["reviews"]).get(review["id"], [])}
    for objective in records["objectives"]:
        if objective["id"] == item_id:
            return "objective", objective
        for evaluation in objective["evaluations"]:
            if evaluation["id"] == item_id:
                return "evaluation", {**evaluation, "objective_id": objective["id"]}
    raise NotFoundError(f"nothing with the ID {item_id!r} (see `gitgud coach history`)")


def evidence_refs(record):
    """The references inside a review's interpretations, next to those of the review itself (`refs`)."""
    return [ref for i in record.get("interpretations", []) for field in EVIDENCE_FIELDS.values() for ref in i.get(field) or []]


def mentions(review, theme=None, problem=None, mashup_id=None, session_id=None, vc_id=None, live_id=None):
    """Whether a review is about a theme (a tag, or a word of its text), a problem, a mashup, a session or a virtual
    or live contest (also when only its text has the contest's number, unless it says it means the other kind)."""
    haystack = json.dumps([review["summary"], review["facts"], review["interpretations"]], ensure_ascii=False).casefold()
    scope = review["scope"]
    refs = [r for r in [*review["refs"], *evidence_refs(review)] if isinstance(r, dict)]
    if theme and normalized(theme) not in haystack:
        return False
    if problem and not (str(scope.get("problem", "")).upper() == problem.upper()
                        or any(str(r.get("id")).upper() == problem.upper() for r in refs)):
        return False
    if mashup_id and not (scope.get("mashup_id") == mashup_id
                          or any(r.get("kind") == "mashup" and r.get("id") == mashup_id for r in refs)):
        return False
    if session_id and not (scope.get("session_id") == session_id
                           or any(r.get("kind") == "session" and r.get("id") == session_id for r in refs)):
        return False
    named = [Events().named(ref) for ref in [scope, *refs]]
    for kind, other, contest in (("vc", "live", vc_id), ("live", "vc", live_id)):
        if contest and (kind, str(contest)) not in named and (str(contest) not in haystack or (other, str(contest)) in named):
            return False
    return True


def list_reviews(store, handle, days=0, limit=20, now=None, **filters):
    """Reviews, newest first, bounded by `limit` (0 = all). `revised_by` marks those a later one revises, also
    when that one isn't in the list."""
    saved = mine(store, handle)["reviews"]
    revised = revisions(saved)
    reviews = [{**r, "revised_by": revised.get(r["id"], [])} for r in reversed(saved)  # the later of two in one second first
               if (not days or r["created_at"] >= now - days * DAY) and mentions(r, **filters)]
    reviews.sort(key=lambda r: r["created_at"], reverse=True)
    return reviews[:limit] if limit else reviews


def list_objectives(store, handle, sessions=(), mashups=(), now=0, status=None, due_only=False, log_since=None):
    """Objectives (oldest first) with their `progress`; `status` is a name or "all". Without a status,
    the ones still open: proposed and active. `due_only` keeps those that may be due but can't be counted."""
    result = []
    for objective in mine(store, handle)["objectives"]:
        wanted = (objective["status"] in ("proposed", "active") if status is None
                  else status == "all" or objective["status"] == status)
        progress = objective_progress(objective, list(sessions), list(mashups), now, log_since)
        if wanted and (not due_only or progress["is_due"] is not False):
            result.append({**objective, "progress": progress})
    return result


def linked_interpretations(reviews):
    """{ID of a hypothesis: [(review, interpretation)]}, oldest first: the interpretation that stated it and the
    later ones that name it. Two that don't name each other are two hypotheses, however alike they sound."""
    groups, origin = {}, {}
    for review in reviews:
        for identifier, interpretation in numbered(review):
            origin[identifier] = origin.get(interpretation.get("hypothesis"), identifier)
            groups.setdefault(origin[identifier], []).append((review, interpretation))
    return groups


def describe_hypothesis(identifier, found, revised, events):
    """What the reviews that still stand say about one hypothesis: its status, and each kind of evidence as a list
    of distinct events. If all of them were revised, what they said is shown, with the status "revised"."""
    standing = [(r, i) for r, i in found if r["id"] not in revised]
    evidence = defaultdict(list)
    for review, interpretation in standing or found:
        for name, cited in events.evidence(review, interpretation).items():
            evidence[name] += cited
    classified = {e for name in EVIDENCE_FIELDS for e in evidence[name]}
    evidence["unclassified"] = [e for e in evidence["unclassified"] if e not in classified]
    status = next((i["status"] for _, i in reversed(standing) if i.get("status")), "open") if standing else "revised"
    (first, claim), (last, latest) = found[0], (standing or found)[-1]
    dates = [events.dates[e] for cited in evidence.values() for e in cited if e in events.dates]
    return {"id": identifier, "text": claim["text"], "kind": claim["kind"], "confidence": claim["confidence"], "status": status,
            "review_ids": list(dict.fromkeys(r["id"] for r, _ in found)),
            "first_seen": first["created_at"], "last_seen": found[-1][0]["created_at"],
            "latest": None if latest is claim else {"review_id": last["id"], "at": last["created_at"], "text": latest["text"],
                                                    "kind": latest["kind"], "confidence": latest["confidence"]},
            **{name: [{"kind": e[0], "id": e[1], "at": events.dates.get(e)} for e in events.distinct(evidence[name])]
               for name in (*EVIDENCE_FIELDS, "unclassified")},
            "last_event_at": max(dates, default=None)}


def recurring_patterns(store, handle, limit=20, events=None):
    """The themes of the interpretations (their tags, or their words when untagged), each with its hypotheses.

    A theme isn't a claim: "triage" can hold two that contradict each other. `reviews` says how often it was
    discussed; `events`, on how many distinct training events the reviews that weren't revised rest; and only
    `hypotheses` say what the evidence supports. `first_seen` / `last_seen` are dates of reviews, `last_event_at`
    of the newest event with a known date. Themes with a hypothesis still open come first, then by events: how
    often agents repeated something doesn't rank it. One seen once is listed, too."""
    events = events or Events()
    reviews = mine(store, handle)["reviews"]
    revised = revisions(reviews)
    order = {review["id"]: n for n, review in enumerate(reviews)}
    themes = defaultdict(list)
    for identifier, found in linked_interpretations(reviews).items():
        tags = dict.fromkeys(tag for _, i in found for tag in i["tags"])
        for theme in tags or [normalized(found[0][1]["text"])[:80]]:
            themes[theme].append((identifier, found))
    patterns = []
    for theme, claims in themes.items():
        found = sorted((pair for _, pairs in claims for pair in pairs), key=lambda pair: order[pair[0]["id"]])
        ids = list(dict.fromkeys(r["id"] for r, _ in found))
        rests_on = events.distinct(e for r, i in found if r["id"] not in revised
                                   for cited in events.evidence(r, i).values() for e in cited)
        hypotheses = [describe_hypothesis(identifier, pairs, revised, events) for identifier, pairs in claims]
        hypotheses.sort(key=lambda h: (h["status"] != "open", -order[h["review_ids"][-1]]))
        patterns.append({"theme": theme, "reviews": len(ids), "review_ids": ids, "revised_review_ids": [i for i in ids if i in revised],
                         "events": sum(kind in EVENT_KINDS for kind, _ in rests_on),
                         "first_seen": min(r["created_at"] for r, _ in found), "last_seen": max(r["created_at"] for r, _ in found),
                         "last_event_at": max((events.dates[e] for e in rests_on if e in events.dates), default=None),
                         "kinds": sorted({i["kind"] for _, i in found}), "confidences": sorted({i["confidence"] for _, i in found}),
                         "latest_text": found[-1][1]["text"], "hypothesis_count": len(hypotheses), "hypotheses": hypotheses})
    patterns.sort(key=lambda p: (p["hypotheses"][0]["status"] != "open", -p["events"], -p["last_seen"], p["theme"]))
    return patterns[:limit] if limit else patterns


def coaching_summary(store, handle, sessions, mashups, now, log_since=None, contests=(), live=()):
    """A compact view of the coaching context. An agent reviewing new practice looks at the practice first."""
    objectives = list_objectives(store, handle, sessions, mashups, now, log_since=log_since)
    return {"active_objectives": [o for o in objectives if o["status"] == "active"],
            "proposed_objectives": [o for o in objectives if o["status"] == "proposed"],
            "due_objective_ids": [o["id"] for o in objectives if o["progress"]["is_due"]],
            "due_unknown_objective_ids": [o["id"] for o in objectives if o["progress"]["is_due"] is None],
            "recent_reviews": [brief_review(r) for r in list_reviews(store, handle, limit=SUMMARY_REVIEWS, now=now)],
            "recurring_patterns": [{**p, "hypotheses": p["hypotheses"][:SUMMARY_HYPOTHESES]} for p in recurring_patterns(
                store, handle, SUMMARY_PATTERNS, Events(sessions, mashups, contests, live))],
            "review_count": len(mine(store, handle)["reviews"])}


def brief_review(review):
    return {"id": review["id"], "created_at": review["created_at"], "scope": review["scope"],
            "summary": review["summary"], "objective_ids": review["objective_ids"], "source": review["source"],
            "revises": review.get("revises"), "revised_by": review["revised_by"]}


# --- Documents (the same dicts, for people) ------------------------------------------

def horizon_label(horizon):
    if not horizon:
        return "none"
    if horizon.get("label"):
        return horizon["label"]
    kind = horizon["kind"]
    return {"mashups": f"next {horizon.get('target_count')} mashups", "sessions": f"next {horizon.get('target_count')} sessions",
            "days": f"{horizon.get('target_days')} days", "date": f"until {date_label(horizon.get('due_at', 0))}"}[kind]


def objective_lines(objective):
    progress = objective.get("progress") or {}
    facts = [("Status", Span(objective["status"], {"active": "good", "proposed": "warn"}.get(objective["status"], "dim"))
              if not progress.get("is_due") else Span(objective["status"] + ", evaluation due", "warn")),
             ("Intervention", objective["intervention"])]
    if objective.get("success_criteria"):
        facts.append(("Success", objective["success_criteria"]))
    facts.append(("Horizon", horizon_label(objective.get("horizon"))))
    if progress.get("target", {}).get("of"):
        facts.append(("Progress", f"{progress['target']['count']} of {progress['target']['of']}"))
    if progress.get("is_due", False) is None:
        facts.append(("Evaluation due", Span(progress["due_reason"], "warn")))
    if objective["evaluations"]:
        last = objective["evaluations"][-1]
        facts.append(("Last evaluation", f"{last['verdict']} ({date_label(last['at'])}): {last['summary']}"))
    return facts


def objectives_document(objectives):
    doc = [title(f"Training objectives: {len(objectives)}")]
    for objective in objectives:
        doc += [heading(f"{objective['id']} · {objective['title']}", 3), fields(objective_lines(objective))]
    if not objectives:
        doc.append(para("None."))
    return doc


def summary_document(summary):
    doc = [title("Coaching context"),
           para(f"{summary['review_count']} reviews saved. Facts are observations; interpretations are an agent's "
                "hypotheses until they are confirmed; only objectives the user agreed to are active.", style="dim")]
    for name, label in (("active_objectives", "Active objectives"), ("proposed_objectives", "Proposed, not agreed yet")):
        if summary[name]:
            doc.append(heading(label))
            for objective in summary[name]:
                doc += [heading(f"{objective['id']} · {objective['title']}", 3), fields(objective_lines(objective))]
    if summary["due_objective_ids"]:
        doc.append(para("Evaluation due: " + ", ".join(summary["due_objective_ids"])))
    if summary["recent_reviews"]:
        doc += [heading("Recent reviews"), reviews_table(summary["recent_reviews"])]
    if summary["recurring_patterns"]:
        doc += [heading("Themes across reviews"), *pattern_blocks(summary["recurring_patterns"])]
    return doc


def reviews_table(reviews):
    return table([("ID", "<"), ("Date", "<"), ("Scope", "<"), ("Summary", "<")],
                 [[r["id"], date_label(r["created_at"]).split()[0], r["scope"].get("label") or r["scope"]["kind"],
                   (f"[revised by {', '.join(r['revised_by'])}] " if r["revised_by"] else "") + r["summary"]] for r in reviews])


def evidence_label(hypothesis):
    """"2 for, 1 against", in training events. What nobody classified is said to be so, not counted as support."""
    names = {"supporting": "for", "contradicting": "against", "inconclusive": "inconclusive", "unclassified": "not classified"}
    found = [f"{len(hypothesis[name])} {label}" for name, label in names.items() if hypothesis[name]]
    last = hypothesis["last_event_at"]
    return (", ".join(found) or "no evidence cited") + (f", last {date_label(last).split()[0]}" if last else "")


def pattern_blocks(patterns):
    doc = []
    for p in patterns:
        doc.append(heading(f"{p['theme']} · discussed in {p['reviews']} review{'s' * (p['reviews'] != 1)}, "
                           f"{p['events']} training event{'s' * (p['events'] != 1)}", 3))
        lines = []
        for h in p["hypotheses"]:
            line = [Span(h["status"], "warn" if h["status"] == "open" else "dim"), f" · {h['text']} ",
                    Span(f"({h['kind']}, {h['confidence']} confidence)", "dim")]
            if h["latest"]:
                line += [f" \u2192 {date_label(h['latest']['at']).split()[0]}: {h['latest']['text']} ",
                         Span(f"({h['latest']['confidence']} confidence)", "dim")]
            lines.append([*line, Span(f" · evidence: {evidence_label(h)} · {h['id']}", "dim")])
        if p["hypothesis_count"] > len(lines):
            lines.append(Span(f"{p['hypothesis_count'] - len(lines)} more: see `gitgud coach patterns`", "dim"))
        doc.append(items(lines))
    return doc


def reviews_document(reviews):
    doc = [title(f"Coaching reviews: {len(reviews)}")]
    return doc + ([reviews_table(reviews)] if reviews else [para("None.")])


def patterns_document(patterns):
    doc = [title("Themes across reviews")]
    if not patterns:
        return doc + [para("None yet.")]
    return doc + [para("Being discussed often isn't evidence. A training event (a contest, a session) counts once, however "
                       "many reviews are about it.", style="dim"), *pattern_blocks(patterns)]


def interpretation_details(interpretation):
    """The hypothesis and the evidence that an interpretation names, if any."""
    parts = []
    if interpretation.get("hypothesis"):
        parts.append(f"on {interpretation['hypothesis']}" + (f", now {interpretation['status']}" if interpretation.get("status") else ""))
    parts += [f"{name}: " + ", ".join(f"{r['kind']} {r['id']}" for r in interpretation[field])
              for name, field in EVIDENCE_FIELDS.items() if interpretation.get(field)]
    return f" ({'; '.join(parts)})" if parts else ""


def item_document(kind, record):
    """`gitgud coach show ID`: everything saved about a review, an objective or an evaluation."""
    if kind == "objective":
        doc = [title(f"Objective {record['id']} · {record['title']}"), fields(objective_lines(record))]
        if record.get("description"):
            doc.append(para(record["description"]))
        doc.append(heading("History"))
        doc.append(items([f"{date_label(h['at'])}: {h['from'] or 'new'} \u2192 {h['to']}"
                          + (f" ({h['reason']})" if h.get("reason") else "") for h in record["status_history"]]))
        for e in record["evaluations"]:
            doc += [heading(f"Evaluation {e['id']} · {e['verdict']} · {date_label(e['at'])}", 3), para(e["summary"])]
            if e["facts"]:
                doc.append(items([f["text"] for f in e["facts"]]))
            if e["interpretation"]:
                doc.append(para("Interpretation: " + e["interpretation"]))
        if record.get("conclusion"):
            doc.append(para("Conclusion: " + record["conclusion"]))
        return doc
    if kind == "evaluation":
        return [title(f"Evaluation {record['id']} of {record['objective_id']} · {record['verdict']}"), para(record["summary"])]
    doc = [title(f"Review {record['id']} · {date_label(record['created_at'])}"), para(record["summary"]),
           fields([("Scope", record["scope"].get("label") or record["scope"]["kind"]),
                   *([("Revised by", Span(", ".join(record["revised_by"]), "warn"))] if record.get("revised_by") else []),
                   *([("Revises", record["revises"])] if record.get("revises") else []),
                   *([("Source", ", ".join(f"{k}: {v}" for k, v in record["source"].items()))] if record["source"] else [])])]
    if record["facts"]:
        doc += [heading("Facts", 3), items([f["text"] + (f" ({f['evidence']})" if f.get("evidence") else "") for f in record["facts"]])]
    if record["interpretations"]:
        doc += [heading("Interpretations (not facts)", 3),
                items([f"#{n} [{i['kind']}, {i['confidence']}] {i['text']}{interpretation_details(i)}"
                       for n, i in enumerate(record["interpretations"], 1)])]
    if record["recommendations"]:
        doc += [heading("Recommendations", 3), items(record["recommendations"])]
    if record["objective_ids"]:
        doc.append(para("Objectives: " + ", ".join(record["objective_ids"])))
    if record["analysis_markdown"]:
        doc += [heading("Analysis", 3), para(record["analysis_markdown"])]
    return doc


def evidence_document(objective):
    """`gitgud coach objective sessions ID`: the practice since the objective began."""
    progress = objective["progress"]
    doc = [title(f"Evidence for {objective['id']} · {objective['title']}")]
    if progress["anchor_at"] is None:
        return doc + [para("Not active yet: nothing is counted before the user agrees.")]
    doc.append(para(f"Counted from {date_label(progress['anchor_at'])}."))
    if progress["evidence_incomplete"]:
        doc.append(para("The practice log starts later than this objective (was the cache cleared?), so sessions from "
                        "before it are missing here.", style="warn"))
    if progress["since_anchor_mashups"]:
        doc += [heading("Mashups"), table([("ID", "<"), ("Started", "<")],
                                          [[m["id"], date_label(m["at"])] for m in progress["since_anchor_mashups"]])]
    if progress["since_anchor_sessions"]:
        doc += [heading("Practice sessions"), table([("Session", "<"), ("Problem", "<"), ("Result", "<"), ("Ended", "<")],
                [[s["id"], s["problem"], s["status"], date_label(s["at"])] for s in progress["since_anchor_sessions"]])]
    return doc
