"""Virtual contest reports: reconstructed scores and estimated performance ratings."""

import json
import math
import statistics
from collections import defaultdict
from pathlib import Path

from gitgud_training import NON_PENALIZED, attempt_summary, date_label, duration_label, save_json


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
    # Standard CF scoring: decay is floored before subtraction, not afterward.
    decay = math.floor(base * 120 * (elapsed_seconds // 60) * 60 / (250 * duration_seconds))
    return max(.3 * base, base - decay - 50 * rejected)


def scoring_is_standard(standings):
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
                penalty = sum(r["bestSubmissionTimeSeconds"] // 60 + 20 * r.get("rejectedAttemptCount", 0)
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

    def load(self, contest_id, method):
        path = self.directory / f"{contest_id}-{method}.json"
        try:
            data = json.loads(path.read_text())
            if data:
                return data
        except (FileNotFoundError, json.JSONDecodeError):
            pass
        # Public regular standings now accept only contestId, with no handle or
        # showUnofficial filters. Virtual scores are reconstructed locally.
        data = self.get_json(f"contest.{method}", {"contestId": contest_id}, verbose=self.verbose)
        if data and (method != "standings" or data["contest"].get("phase") == "FINISHED"):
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


def analyze_virtual(tracker, contest_id, start, submissions, standings, changes, handle):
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
        "finished": tracker.now >= end, "problems": [], "score": 0, "penalty": 0,
        "performance": None, "notes": [],
    }
    prior = {
        tracker.identify(s["problem"])
        for s in tracker.data["submissions"].values()
        if s["creationTimeSeconds"] < start
    }
    report["prior_exposure"] = []
    pending = False
    for p in standings["problems"]:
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
            rejected = sum(s.get("verdict") not in NON_PENALIZED for s in ordered[:position])
            solved_elapsed = accepted["creationTimeSeconds"] - start
            if contest["type"] == "CF" and p.get("points"):
                points = cf_score(p["points"], solved_elapsed, rejected, duration)
            elif contest["type"] == "ICPC":
                points = 1
                penalty = solved_elapsed // 60 + 20 * rejected
        report["score"] += points
        report["penalty"] += penalty
        report["problems"].append({
            "problem": p, **summary, "solved_elapsed_seconds": solved_elapsed,
            "status": "solved" if ac else ("attempted, unsolved" if ordered else "unattempted"),
            "points": points,
        })
    if not report["finished"]:
        report["notes"].append("Virtual contest is still in progress; performance is not estimated yet.")
    if pending:
        report["notes"].append("Some submissions are still being judged; sync again for performance.")
    standard = scoring_is_standard(standings)
    report["scoring_validated"] = standard
    report["partial_data"] = pending
    if not standard:
        report["notes"].append("Scoring could not be validated against official results; performance unavailable.")
    ratings = {c["handle"].casefold(): c["oldRating"] for c in changes if c.get("oldRating", 0) > 0}
    field = []
    for row in standings["rows"]:
        party = row["party"]
        members = party.get("members", [])
        if party.get("participantType") != "CONTESTANT" or party.get("teamId") or len(members) != 1:
            continue
        opponent = members[0]["handle"].casefold()
        if opponent == handle.casefold() or opponent not in ratings:
            continue
        field.append((row, ratings[opponent]))
    if standard and report["finished"] and not pending:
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


def print_virtual_report(report, baseline, show_topics=False, show_details=False):
    print(f"Virtual contest {report['contestId']}: {report['name']}")
    print(f"  started: {date_label(report['started_at'])}; {'finished' if report['finished'] else 'in progress'}")
    solved = sum(p["status"] == "solved" for p in report["problems"])
    if report.get("scoring_validated"):
        score_label = f"{report['score']:g}; penalty: {report['penalty']}"
        if report.get("partial_data"):
            score_label += " (partial)"
    else:
        score_label = "unavailable (scoring not validated)"
    print(f"  solved: {solved}/{len(report['problems'])}; reconstructed score: {score_label}")
    perf = report.get("performance")
    if perf:
        print(f"  performance estimate: {perf['bound']}{perf['rating']} "
              f"(Elo expected-rank model; rank {report['rank']:g} in a field of {report['field_size']} rated opponents)")
        current = baseline.get("current_rating")
        if current is not None:
            print(f"  current CF rating: {current}")
        recent = [p["rating"] for p in baseline.get("recent_performances", []) if p["bound"] == "~"]
        if recent:
            median = statistics.median(recent)
            print(f"  recent official performance: ~{median:.0f} (median of {len(recent)} rated rounds, same model)")
            if not report["prior_exposure"] and perf["bound"] == "~":
                delta = perf["rating"] - median
                label = "above" if delta > 100 else ("below" if delta < -100 else "near")
                print(f"  this VC was {label} your recent level ({delta:+.0f} points)")
        history = [c for c in baseline.get("rating_history", []) if c["ratingUpdateTimeSeconds"] <= report["started_at"]]
        if history:
            print(f"  CF rating at virtual start: {history[-1]['newRating']}")
    else:
        print("  performance estimate: unavailable")
    for result in report["problems"]:
        p = result["problem"]
        line = f"  {p['index']}: {result['status']}; submissions={result['attempts']}"
        if result["solved_elapsed_seconds"] is not None:
            line += f"; accepted at +{duration_label(result['solved_elapsed_seconds'])}"
        elif result["first_submission_at"] is not None:
            line += f"; first attempt at +{duration_label(result['first_submission_at'] - report['started_at'])}"
        if show_details:
            line += f"; rating={p.get('rating', 'unknown')}"
        if show_topics:
            line += "; topics=" + (", ".join(p.get("tags", [])) or "unknown")
        print(line)
    attempted = [r for r in report["problems"] if r["status"] == "attempted, unsolved"]
    if attempted:
        hardest = max(attempted, key=lambda r: r["attempts"])
        print(f"  Review {hardest['problem']['index']}: {hardest['attempts']} submissions without an AC during the VC.")
    else:
        solved_attempts = [r for r in report["problems"] if r.get("submission_span_seconds")]
        if solved_attempts:
            longest = max(solved_attempts, key=lambda r: r["submission_span_seconds"])
            print(f"  Longest submission-to-AC gap: {longest['problem']['index']} "
                  f"({duration_label(longest['submission_span_seconds'])}; thinking before the first submission is unknown).")
    for note in report["notes"]:
        print(f"  Note: {note}")
    for error in baseline.get("errors", []):
        print(f"  Baseline incomplete: {error}")
    if not show_topics:
        print("  Add --show-topics to reveal topic analysis.")


def sync_virtuals(tracker, handle, get_json, cache_directory, contest_id=None, limit=5, verbose=False):
    groups = [
        (cid, start, submissions)
        for (cid, start, mode), submissions in tracker.contest_groups().items()
        if mode == "VIRTUAL" and (contest_id is None or cid == contest_id)
    ]
    groups.sort(key=lambda item: item[1], reverse=True)
    groups = groups[:1 if contest_id is not None else limit]
    if not groups:
        print("No solo virtual sessions found for this selection. Sync after submitting during a public CF virtual contest.")
        return []
    contest_data = ContestData(cache_directory, get_json, verbose)
    try:
        sync_baseline(tracker.data, handle, get_json, contest_data, verbose)
    except Exception as error:
        tracker.data["baseline"] = {"errors": [f"user rating history: {error}"]}
    reports = []
    for cid, start, submissions in groups:
        try:
            standings = contest_data.load(cid, "standings")
            try:
                changes = contest_data.load(cid, "ratingChanges")
            except Exception as error:
                changes = []
                rating_error = str(error)
            else:
                rating_error = None
            report = analyze_virtual(tracker, cid, start, submissions, standings, changes, handle)
            if rating_error:
                report["notes"].append(f"Rating changes unavailable: {rating_error}")
            tracker.data["virtual_reports"][f"{cid}:{start}"] = report
            reports.append(report)
        except Exception as error:
            print(f"Unable to analyze virtual contest {cid}: {error}")
    return reports


def print_virtual_history(data):
    reports = sorted(data.get("virtual_reports", {}).values(), key=lambda r: r["started_at"], reverse=True)
    print(f"Tracked virtual contests: {len(reports)}")
    for report in reports:
        perf = report.get("performance")
        label = f"{perf['bound']}{perf['rating']}" if perf else "unavailable"
        print(f"  {report['contestId']} | {date_label(report['started_at'])} | performance {label}")
    if not reports:
        print("  Run `gitgud vc` or `gitgud vc CONTEST_ID` after a virtual contest.")
