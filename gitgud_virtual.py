"""Contest reports, for virtual and live rounds: score and estimated performance rating.

A virtual contest isn't in the official standings, so its score is reconstructed from the submissions. A live one
is: its report takes the official score, rank and rating change, and reconstructs only what was entered out of
competition. The two are separate categories (`KINDS`), with their own command, saved reports and digest scope,
because a live round has stakes that a virtual one lacks. Their performances come from the same model, so
live_vs_virtual can compare them. That is a gap, not a diagnosis: no output calls it anxiety.

A performance is shown only when it can be trusted: a solo, finished participation with nothing pending, scoring that
reproduces the official results and at least 20 rated opponents. Otherwise the report says why there is none.
"""

import json
import math
import statistics
import time
from collections import defaultdict
from pathlib import Path

from gitgud_render import Span, fields, para, table, title
from gitgud_training import DAY, NON_PENALIZED, attempt_summary, date_label, duration_label, save_json


SCORE_DECAY_STEP = 1800  # CF points decay as if the round lasted a whole number of these seconds
# Minutes per rejection under ICPC rules: 20 in ICPC mirrors, 10 in Educational, Div. 3 and Div. 4
# rounds. The API doesn't say which, so analyze_virtual uses the one the official results confirm.
ICPC_REJECTION_MINUTES = (20, 10)
# Official results can still change after the end (hacks, removed cheaters, rating updates), so those
# of a round that ended less than this ago aren't cached: they are asked for again on the next run.
SETTLE_SECONDS = 3 * DAY
# Category -> where its reports are saved, the participantTypes it has and its command.
KINDS = {"virtual": {"store": "virtual_reports", "modes": ("VIRTUAL",), "command": "gitgud vc"},
         "live": {"store": "live_reports", "modes": ("CONTESTANT", "OUT_OF_COMPETITION"), "command": "gitgud live"}}
COMPARISON_DAYS = 365            # live_vs_virtual only looks at contests this recent
COMPARISON_MIN = 3               # and needs this many of each kind


def saved_reports(data, kind):
    """The saved reports of a category, newest first."""
    return sorted(data.get(KINDS[kind]["store"], {}).values(), key=lambda r: r["started_at"], reverse=True)


def live_vs_virtual(data, now):
    """Median performance in live and in virtual contests, and their difference (live - virtual; None with fewer than
    COMPARISON_MIN of either). Live means rated: a round entered out of competition has no stakes, and
    often only one problem was tried. Virtual means on problems not seen before. Only saved reports count."""
    def side(kind, counts):
        found = [r["performance"]["rating"] for r in saved_reports(data, kind)
                 if r["started_at"] >= now - COMPARISON_DAYS * DAY and (r.get("performance") or {}).get("bound") == "~" and counts(r)]
        return {"contests": len(found), "median_performance": round(statistics.median(found)) if found else None}

    live = side("live", lambda r: r.get("rating_change"))
    fresh = side("virtual", lambda r: not r.get("prior_exposure"))
    enough = min(live["contests"], fresh["contests"]) >= COMPARISON_MIN
    return {"days": COMPARISON_DAYS, "live_rated": live, "virtual_fresh": fresh,
            "difference": live["median_performance"] - fresh["median_performance"] if enough else None}


def expected_rank(rating, field_ratings):
    return 1 + sum(1 / (1 + 10 ** ((rating - opponent) / 400)) for opponent in field_ratings)


def estimate_performance(rank, field_ratings):
    """Invert Elo expected rank; this is not Codeforces' rating-change algorithm."""
    if len(field_ratings) < 20:
        return None
    if rank <= expected_rank(4000, field_ratings):
        return {"rating": 4000, "bound": ">="}
    if rank >= expected_rank(0, field_ratings):
        return {"rating": 0, "bound": "<="}
    lo, hi = 0.0, 4000.0
    for _ in range(40):
        mid = (lo + hi) / 2
        if expected_rank(mid, field_ratings) > rank:
            lo = mid
        else:
            hi = mid
    return {"rating": int(round((lo + hi) / 20) * 10), "bound": "~"}


def cf_score(base, elapsed_seconds, rejected, duration_seconds):
    """Standard CF scoring. A round extended past the half hour (2h15m, 2h25m, 3h15m) decays at the
    rate of the last full one (2h, 2h, 3h) until its end, as official standings show;
    scoring_is_standard still checks this against every official result."""
    duration = duration_seconds // SCORE_DECAY_STEP * SCORE_DECAY_STEP or duration_seconds
    # The decay is floored before subtraction, not afterward.
    decay = math.floor(base * 120 * (elapsed_seconds // 60) * 60 / (250 * duration))
    return max(.3 * base, base - decay - 50 * rejected)


def penalized(submission):
    """Whether a submission before the AC costs points or time. A failure on the first test is free,
    in CF and ICPC rounds alike (checked against official standings). Unknown test counts cost."""
    return submission.get("verdict") not in NON_PENALIZED and submission.get("passedTestCount") != 0


def scoring_is_standard(standings, rejection_minutes=ICPC_REJECTION_MINUTES[0]):
    """Whether our scoring reproduces the official results. `rejection_minutes` is for ICPC rules."""
    contest, problems = standings["contest"], standings["problems"]
    checks = []
    for row in standings["rows"]:
        if row.get("party", {}).get("participantType") != "CONTESTANT":
            continue
        if contest["type"] == "CF":
            for p, result in zip(problems, row["problemResults"]):
                if result.get("points", 0) > 0 and result.get("bestSubmissionTimeSeconds") is not None:
                    if not p.get("points"):
                        return False
                    predicted = cf_score(p["points"], result["bestSubmissionTimeSeconds"],
                                         result.get("rejectedAttemptCount", 0), contest["durationSeconds"])
                    checks.append(abs(predicted - result["points"]) < .01)
        elif contest["type"] == "ICPC":
            solved = [r for r in row["problemResults"] if r.get("points", 0) > 0]
            if solved and all(r.get("bestSubmissionTimeSeconds") is not None for r in solved):
                penalty = sum(r["bestSubmissionTimeSeconds"] // 60 + rejection_minutes * r.get("rejectedAttemptCount", 0)
                              for r in solved)
                checks.append(row["points"] == len(solved) and row["penalty"] == penalty)
        else:
            return False
    return len(checks) >= 20 and sum(checks) / len(checks) >= .98


class ContestData:
    """Disk cache for public, finished contests; fresh user history is fetched separately."""
    def __init__(self, directory, get_json, verbose=False):
        self.directory = Path(directory) / "contest_analysis"
        self.get_json = get_json
        self.verbose = verbose
        self.unsettled = {}

    def load(self, contest_id, method, settled=False):
        """`settled`: an empty answer is final (an old unrated round has no rating changes and never
        will), so save it too instead of asking again on every run."""
        path = self.directory / f"{contest_id}-{method}.json"
        if path in self.unsettled:
            return self.unsettled[path]
        try:
            data = json.loads(path.read_text())
            if data or settled:
                return data
        except (FileNotFoundError, json.JSONDecodeError):
            pass
        # Public regular standings now accept only contestId, with no handle or
        # showUnofficial filters. Virtual scores are reconstructed locally.
        data = self.get_json(f"contest.{method}", {"contestId": contest_id}, verbose=self.verbose)
        if settled or data and (method != "standings" or data["contest"].get("phase") == "FINISHED"):
            contest = data["contest"] if method == "standings" else {}
            changed_at = (contest.get("startTimeSeconds", 0) + contest.get("durationSeconds", 0) if contest
                          else max((c.get("ratingUpdateTimeSeconds", 0) for c in data), default=0))
            if time.time() - changed_at < SETTLE_SECONDS:
                self.unsettled[path] = data
            else:
                save_json(path, data)
        return data


def real_performance(change, changes, handle):
    others = [c for c in changes if c["handle"].casefold() != handle.casefold() and c.get("oldRating", 0) > 0]
    rank = 1 + sum(c["rank"] < change["rank"] for c in others) + .5 * sum(c["rank"] == change["rank"] for c in others)
    return estimate_performance(rank, [c["oldRating"] for c in others])


def sync_baseline(data, handle, get_json, contests, verbose=False):
    history = get_json("user.rating", {"handle": handle}, verbose=verbose)
    history = sorted(history, key=lambda c: c["ratingUpdateTimeSeconds"])
    baseline = {"rating_history": history, "recent_performances": [], "errors": []}
    for change in history[-3:]:
        try:
            changes = contests.load(change["contestId"], "ratingChanges")
            perf = real_performance(change, changes, handle)
            if perf:
                baseline["recent_performances"].append({"contestId": change["contestId"], **perf})
        except Exception as error:
            baseline["errors"].append(f"contest {change['contestId']}: {error}")
    baseline["current_rating"] = history[-1]["newRating"] if history else None
    data["baseline"] = baseline
    return baseline


def official_row(standings, handle):
    """The user's own line in the official standings, or None."""
    return next((row for row in standings["rows"]
                 if row["party"].get("participantType") == "CONTESTANT" and not row["party"].get("teamId")
                 and [m["handle"].casefold() for m in row["party"].get("members", [])] == [handle.casefold()]), None)


def analyze_virtual(tracker, contest_id, start, submissions, standings, changes, handle, mode="VIRTUAL"):
    """The report of one participation, live or virtual (`mode`, a participantType). The official result, which
    also counts hacks, replaces the reconstruction whenever there is one."""
    live = mode != "VIRTUAL"
    contest = standings["contest"]
    duration = contest["durationSeconds"]
    end = start + duration
    attempts = defaultdict(list)
    for s in submissions:
        if 0 <= s["creationTimeSeconds"] - start < duration:
            attempts[s["problem"]["index"]].append(s)
    report = {
        "contestId": contest_id, "name": contest["name"], "started_at": start,
        "duration_seconds": duration, "synced_at": tracker.now,
        "finished": tracker.now >= end and (not live or contest.get("phase") == "FINISHED"),
        "problems": [], "score": 0, "penalty": 0,
        "performance": None, "notes": [], "mode": mode, "official": False,
    }
    row = official_row(standings, handle) if mode == "CONTESTANT" and report["finished"] else None
    prior = {
        tracker.identify(s["problem"])
        for s in tracker.submissions.values()
        if s["creationTimeSeconds"] < start
    }
    report["prior_exposure"] = []
    rejection_minutes = next((m for m in ICPC_REJECTION_MINUTES if scoring_is_standard(standings, m)), None)
    standard = rejection_minutes is not None
    pending = False
    for position_in_round, p in enumerate(standings["problems"]):
        p = tracker.enrich(p)
        if tracker.identify(p) in prior:
            report["prior_exposure"].append(p["index"])
        ordered = sorted(attempts[p["index"]], key=lambda s: (s["creationTimeSeconds"], s.get("id", 0)))
        summary = attempt_summary(ordered)
        summary["attempts"] = len(ordered)
        pending |= summary["pending"]
        ac = [s for s in ordered if s.get("verdict") == "OK"]
        points, penalty, solved_elapsed = 0, 0, None
        if ac:
            accepted = ac[-1] if contest["type"] == "CF" else ac[0]
            position = ordered.index(accepted)
            rejected = sum(map(penalized, ordered[:position]))
            solved_elapsed = accepted["creationTimeSeconds"] - start
            if contest["type"] == "CF" and p.get("points"):
                points = cf_score(p["points"], solved_elapsed, rejected, duration)
            elif contest["type"] == "ICPC":
                points = 1
                penalty = solved_elapsed // 60 + (rejection_minutes or ICPC_REJECTION_MINUTES[0]) * rejected
        if row:
            points = row["problemResults"][position_in_round].get("points", 0)
        report["score"] += points
        report["penalty"] += penalty
        report["problems"].append({
            "problem": p, **summary, "solved_elapsed_seconds": solved_elapsed,
            "status": "solved" if ac else ("attempted, unsolved" if ordered else "unattempted"),
            "points": points,
        })
    if row:
        change = next((c for c in changes if c["handle"].casefold() == handle.casefold()), None)
        report.update(official=True, score=row["points"], penalty=row.get("penalty", 0),
                      official_rank=change["rank"] if change else row.get("rank"))
        if change and "newRating" in change:
            report["rating_change"] = {"old": change.get("oldRating", 0), "new": change["newRating"]}
        pending = False
    elif mode == "CONTESTANT" and report["finished"]:
        report["notes"].append("You aren't in the official standings, so the score is reconstructed from your submissions.")
    if not report["finished"]:
        report["notes"].append("The round is still running or being judged; performance is not estimated yet." if live else
                               "Virtual contest is still in progress; performance is not estimated yet.")
    if pending:
        report["notes"].append("Some submissions are still being judged; sync again for performance.")
    report["scoring_validated"] = standard
    report["partial_data"] = pending
    if not standard and not row:
        report["notes"].append("Scoring could not be validated against official results; performance unavailable.")
    ratings = {c["handle"].casefold(): c["oldRating"] for c in changes if c.get("oldRating", 0) > 0}
    field = []
    for other in standings["rows"]:
        party = other["party"]
        members = party.get("members", [])
        if party.get("participantType") != "CONTESTANT" or party.get("teamId") or len(members) != 1:
            continue
        opponent = members[0]["handle"].casefold()
        if opponent == handle.casefold() or opponent not in ratings:
            continue
        field.append((other, ratings[opponent]))
    if (standard or row) and report["finished"] and not pending:
        score_key = (report["score"], -report["penalty"] if contest["type"] == "ICPC" else 0)
        scores = [(r["points"], -r["penalty"] if contest["type"] == "ICPC" else 0) for r, _ in field]
        rank = 1 + sum(score > score_key for score in scores) + .5 * sum(score == score_key for score in scores)
        report["rank"] = rank
        report["field_size"] = len(field)
        report["performance"] = estimate_performance(rank, [rating for _, rating in field])
        if not report["performance"]:
            report["notes"].append("Fewer than 20 opponents with published prior ratings; performance unavailable.")
    if report["prior_exposure"]:
        report["notes"].append("Prior submissions exist for " + ", ".join(report["prior_exposure"]) +
                               "; this is a practice comparison, not a fresh-contest result.")
    return report


def clock(seconds):
    """h:mm:ss from the start, as in `mashup report`."""
    seconds = max(0, round(seconds))
    return f"{seconds // 3600}:{seconds // 60 % 60:02}:{seconds % 60:02}"


RESULT_STYLES = {"solved": "good", "attempted, unsolved": "bad", "unattempted": "dim"}


def report_document(report, baseline, show_topics=False, show_details=False, terminal=False, comparison=None):
    """A contest report as a gitgud_render document. The performance appears only when
    analyze_virtual found it trustworthy; ratings and topics only when asked (no spoilers). `comparison`:
    live_vs_virtual, for a rated live round."""
    live = report.get("mode", "VIRTUAL") != "VIRTUAL"
    name = f"Live contest{' (unofficial)' if report.get('mode') == 'OUT_OF_COMPETITION' else ''}" if live else "Virtual contest"
    solved = sum(p["status"] == "solved" for p in report["problems"])
    if report.get("official"):
        score = (f"official score {report['score']:g}" + (f" · penalty {report['penalty']}" if report["penalty"] else "")
                 + (f" · rank {report['official_rank']}" if report.get("official_rank") else ""))
    elif report.get("scoring_validated"):
        score = f"reconstructed score {report['score']:g} · penalty {report['penalty']}" + (" (partial)" if report.get("partial_data") else "")
    else:
        score = "reconstructed score unavailable (scoring not validated)"
    doc = [title(f"{name} {report['contestId']} · {report['name']}"),
           para(f"Started {date_label(report['started_at'])} · {'finished' if report['finished'] else 'in progress'}",
                f"Solved {solved}/{len(report['problems'])} · {score}")]
    perf = report.get("performance")
    if perf:
        facts = [("Performance", f"{performance_label(report)} (Elo expected-rank model; rank {report['rank']:g} "
                                 f"in a field of {report['field_size']} rated opponents)")]
        change = report.get("rating_change")
        if change:
            facts.append(("Rating change", rating_label(live_fields(report))))
        if baseline.get("current_rating") is not None:
            facts.append(("Current rating", str(baseline["current_rating"])))
        # A live round is among the rated rounds: comparing it with a level that includes itself would hide the difference.
        recent = [p["rating"] for p in baseline.get("recent_performances", [])
                  if p["bound"] == "~" and not (live and p.get("contestId") == report["contestId"])]
        if recent:
            median = statistics.median(recent)
            rounds = "1 rated round" if len(recent) == 1 else f"{len(recent)} rated rounds"
            facts.append(("Recent level", f"~{median:.0f} (median of {rounds}, same model)"))
            if not report["prior_exposure"] and perf["bound"] == "~":
                delta = perf["rating"] - median
                label = "above" if delta > 100 else ("below" if delta < -100 else "near")
                facts.append(("This round" if live else "This VC", f"{label} your recent level ({delta:+.0f} points)"))
        fresh = (comparison or {}).get("virtual_fresh", {})
        if change and fresh.get("contests", 0) >= COMPARISON_MIN:
            facts.append(("Recent VCs", f"~{fresh['median_performance']} (median of {fresh['contests']} on unseen problems, same model)"))
        history = [c for c in baseline.get("rating_history", []) if c["ratingUpdateTimeSeconds"] <= report["started_at"]]
        if history and not change:
            facts.append(("Rating at start", str(history[-1]["newRating"])))
    else:
        facts = [("Performance", "unavailable")]
    doc.append(fields(facts))

    rows = []
    for result in report["problems"]:
        p = result["problem"]
        first = result["first_submission_at"]
        rows.append([p["index"], Span(result["status"], RESULT_STYLES.get(result["status"])),
                     clock(first - report["started_at"]) if first is not None else "—",
                     clock(result["solved_elapsed_seconds"]) if result["solved_elapsed_seconds"] is not None else "—",
                     str(result["attempts"]),
                     *([str(p.get("rating", "unknown"))] if show_details else []),
                     *([", ".join(p.get("tags", [])) or "unknown"] if show_topics else [])])
    doc.append(table([("Problem", "<"), ("Result", "<"), ("First sub." if terminal else "First submission", ">"),
                      ("AC", ">"), ("Subs" if terminal else "Submissions", ">"),
                      *([("Rating", ">")] if show_details else []), *([("Topics", "<")] if show_topics else [])], rows))

    attempted = [r for r in report["problems"] if r["status"] == "attempted, unsolved"]
    remarks = []
    if attempted:
        hardest = max(attempted, key=lambda r: r["attempts"])
        remarks.append(f"Review {hardest['problem']['index']}: {hardest['attempts']} submissions without an AC during the {'round' if live else 'VC'}.")
    else:
        solved_attempts = [r for r in report["problems"] if r.get("submission_span_seconds")]
        if solved_attempts:
            longest = max(solved_attempts, key=lambda r: r["submission_span_seconds"])
            remarks.append(f"Longest submission-to-AC gap: {longest['problem']['index']} "
                           f"({duration_label(longest['submission_span_seconds'])}; thinking before the first "
                           "submission is unknown).")
    remarks += [Span(note, "warn") for note in report["notes"]]
    remarks += [Span(f"Baseline incomplete: {error}", "warn") for error in baseline.get("errors", [])]
    if not show_topics:
        remarks.append([Span("Add ", "dim"), Span("--show-topics", "code"), Span(" to reveal topic analysis.", "dim")])
    return doc + ([para(*remarks)] if remarks else [])


def participations(tracker, kind, contest_id=None):
    """The user's solo participations of a category as (contest ID, start, mode, submissions), newest first."""
    found = [(cid, start, mode, submissions) for (cid, start, mode), submissions in tracker.contest_groups(unofficial=True).items()
             if mode in KINDS[kind]["modes"] and contest_id in (None, cid)]
    return sorted(found, key=lambda item: item[1], reverse=True)


def sync_contests(tracker, handle, get_json, cache_directory, kind, contest_id=None, limit=5, verbose=False, say=None):
    """Analyze and save the latest solo participations of a category, or the latest one in `contest_id`. `say` gets
    a sentence about each one that couldn't be analyzed, or that there are none (default: it is printed)."""
    say = say or print
    groups = participations(tracker, kind, contest_id)[:1 if contest_id is not None else limit]
    if not groups:
        other = next((k for k in KINDS if k != kind and participations(tracker, k, contest_id)), None)
        if contest_id is not None and other:
            say(f"Your participation in {contest_id} was {other}: run `{KINDS[other]['command']} {contest_id}`.")
        else:
            say(f"No solo {kind} contests found for this selection. Sync after submitting during a public CF "
                f"{'virtual contest' if kind == 'virtual' else 'round'}.")
        return []
    contest_data = ContestData(cache_directory, get_json, verbose)
    try:
        sync_baseline(tracker.data, handle, get_json, contest_data, verbose)
    except Exception as error:
        tracker.data["baseline"] = {"errors": [f"user rating history: {error}"]}
    reports = []
    for cid, start, mode, submissions in groups:
        try:
            standings = contest_data.load(cid, "standings")
            try:
                changes = contest_data.load(cid, "ratingChanges")
            except Exception as error:
                changes = []
                rating_error = str(error)
            else:
                rating_error = None
            report = analyze_virtual(tracker, cid, start, submissions, standings, changes, handle, mode)
            if rating_error:
                report["notes"].append(f"Rating changes unavailable: {rating_error}")
            store = tracker.data[KINDS[kind]["store"]]
            if kind == "live":  # played only once: a report with another start is from before Codeforces delayed the round
                for key in [key for key, saved in store.items() if saved["contestId"] == cid]:
                    del store[key]
            store[f"{cid}:{start}"] = report
            reports.append(report)
        except Exception as error:
            say(f"Unable to analyze {kind} contest {cid}: {error}")
    return reports


def live_fields(report):
    """What only a live round has. One entered out of competition (`unofficial`), or without a rating change, had no
    rating at stake, so it says little about performing under pressure."""
    return {"unofficial": report.get("mode") == "OUT_OF_COMPETITION", "official_result": report.get("official", False),
            "official_rank": report.get("official_rank"), "rating_change": report.get("rating_change")}


def performance_label(report):
    """e.g. "~2150", "" without an estimate."""
    perf = report.get("performance")
    return f"{perf['bound']}{perf['rating']}" if perf else ""


def rating_label(fields_of_live):
    change = fields_of_live["rating_change"]
    if change:
        return f"{change['old']} → {change['new']} ({change['new'] - change['old']:+d})"
    return "unofficial" if fields_of_live["unofficial"] else "—"


def history_document(data, kind="virtual", now=0):
    """`gitgud vc --list` / `gitgud live --list`: the saved reports, newest first. The live list ends with how
    those rounds compare with the virtual contests."""
    reports, live, command = saved_reports(data, kind), kind == "live", KINDS[kind]["command"]
    doc = [title(f"Tracked {kind} contests: {len(reports)}")]
    if not reports:
        return doc + [para(["Run ", Span(command, "code"), " or ", Span(f"{command} CONTEST_ID", "code"),
                            f" after a {kind} contest."])]
    rows = []
    for report in reports:
        rows.append([str(report["contestId"]), date_label(report["started_at"]),
                     performance_label(report) or Span("unavailable", "dim"), *([rating_label(live_fields(report))] if live else []), report["name"]])
    doc.append(table([("Contest", ">"), ("Started", "<"), ("Performance", ">"), *([("Rating", "<")] if live else []), ("Round", "<")], rows))
    return doc + (comparison_blocks(live_vs_virtual(data, now)) if live else [])


def comparison_blocks(comparison):
    """live_vs_virtual in words. It says what was counted, because the gap has more causes than pressure."""
    live, fresh = comparison["live_rated"], comparison["virtual_fresh"]
    if comparison["difference"] is None:
        text = (f"Comparing live rounds with virtual contests needs {COMPARISON_MIN} saved reports of each from the last {comparison['days']} days "
                f"(rated: {live['contests']}, virtual on unseen problems: {fresh['contests']}). `gitgud live --limit 10` and `gitgud vc --limit 10` add more.")
        return [para(text, style="dim")]
    gap = comparison["difference"]
    return [fields([("Live, rated", f"~{live['median_performance']} (median of {live['contests']})"),
                    ("Virtual, unseen problems", f"~{fresh['median_performance']} (median of {fresh['contests']})"),
                    ("Difference", f"{gap:+d} live")]),
            para(f"Saved reports from the last {comparison['days']} days, same performance model.", style="dim")]
