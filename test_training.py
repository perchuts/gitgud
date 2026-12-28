import copy
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import gitgud_core
import gitgud_render as render
import gitgud_training as training
import gitgud_virtual as virtual


START = 1700000000


def make_problem(index="A", tags=None, rating=2300, contest_id=100):
    return {"contestId": contest_id, "index": index, "name": f"Task {index}",
            "type": "PROGRAMMING", "rating": rating, "tags": tags or ["graphs"], "points": 1000}


def make_submission(identifier, elapsed, verdict="OK", p=None, mode="VIRTUAL", start=START):
    return {"id": identifier, "creationTimeSeconds": start + elapsed, "relativeTimeSeconds": elapsed,
            "verdict": verdict, "problem": p or make_problem(),
            "author": {"participantType": mode, "startTimeSeconds": start, "members": [{"handle": "tester"}]}}


def make_tracker():
    contests = gitgud_core.index_contests([
        {"id": 100, "name": "Codeforces Round 100 (Div. 1)", "startTimeSeconds": START - 100000,
         "durationSeconds": 7200, "type": "CF", "phase": "FINISHED"},
        {"id": 101, "name": "Codeforces Round 100 (Div. 2)", "startTimeSeconds": START - 100000,
         "durationSeconds": 7200, "type": "CF", "phase": "FINISHED"},
    ])
    return training.Tracker({}, [make_problem(), make_problem("B"), make_problem("C")],
                            contests, lambda p: gitgud_core.problem_identity(p, contests), START + 10000)


def make_standings(contest_type="CF"):
    tracker = make_tracker()
    contest = {**tracker.contests[100], "type": contest_type}
    problems = [make_problem(), make_problem("B"), make_problem("C")]
    rows, changes = [], []
    for i in range(40):
        handle = f"opponent{i}"
        points = 960 if contest_type == "CF" else 1
        rows.append({
            "party": {"participantType": "CONTESTANT", "members": [{"handle": handle}]},
            "points": points, "penalty": 0 if contest_type == "CF" else 10,
            "problemResults": [
                {"points": points, "bestSubmissionTimeSeconds": 600, "rejectedAttemptCount": 0, "type": "FINAL"},
                {"points": 0, "rejectedAttemptCount": 0, "type": "FINAL"},
                {"points": 0, "rejectedAttemptCount": 0, "type": "FINAL"},
            ],
        })
        changes.append({"handle": handle, "oldRating": 2000, "rank": 1})
    return {"contest": contest, "problems": problems, "rows": rows}, changes


class PracticeTests(unittest.TestCase):
    def test_interrupted_cache_write_preserves_previous_data(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cache.json"
            training.save_json(path, {"sessions": [1]})
            original = path.read_bytes()
            with patch.object(training.os, "replace", side_effect=OSError("interrupted")):
                with self.assertRaises(OSError):
                    training.save_json(path, {"sessions": [1, 2]})
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_solve_time_uses_first_ac_and_shared_problem_identity(self):
        tracker = make_tracker()
        active = {**make_problem(), "picked_at": START}
        tracker.ensure_session(active)
        alternate = {**make_problem("E", contest_id=101), "name": "Task A"}
        attempts = [make_submission(1, 100, "WRONG_ANSWER", alternate),
                    make_submission(2, 200, "OK", alternate), make_submission(3, 300, "OK", alternate)]
        tracker.observe(attempts)
        tracker.observe(attempts)
        tracker.update_active(active, already_solved=True)
        tracker.update_active(active, already_solved=True)
        self.assertEqual(len(tracker.data["submissions"]), 3)
        self.assertEqual(len(tracker.data["sessions"]), 1)
        session = tracker.data["sessions"][0]
        self.assertEqual(session["status"], "solved")
        self.assertEqual(session["elapsed_seconds"], 200)
        self.assertEqual(session["submission_span_seconds"], 100)
        self.assertEqual(session["attempts"], 2)

    def test_first_accepts_merge_shared_copies_and_keep_earliest(self):
        tracker = make_tracker()
        alternate = {**make_problem("E", contest_id=101), "name": "Task A"}
        tracker.observe([make_submission(1, 300, "OK"), make_submission(2, 200, "OK", alternate),
                         make_submission(3, 100, "WRONG_ANSWER", make_problem("B"))])
        first = tracker.first_accepts()
        self.assertEqual(len(first), 1)
        self.assertEqual(next(iter(first.values()))["id"], 2)

    def test_old_solve_is_not_negative_time_and_missing_solve_time_not_invented(self):
        tracker = make_tracker()
        active = {**make_problem(), "picked_at": START}
        tracker.observe([make_submission(1, -100)])
        tracker.update_active(active, already_solved=True)
        session = tracker.data["sessions"][0]
        self.assertEqual(session["status"], "already_solved")
        self.assertNotIn("elapsed_seconds", session)

    def test_give_up_and_replace_preserve_outcomes_after_later_solve(self):
        for status in ("given_up", "replaced"):
            with self.subTest(status=status):
                tracker = make_tracker()
                active = {**make_problem(), "picked_at": START}
                tracker.update_active(active, close_as=status)
                tracker.observe([make_submission(1, 11000)])
                tracker.now = START + 12000
                tracker.update_active(active, already_solved=True)
                self.assertEqual(tracker.data["sessions"][0]["status"], status)

    def test_team_acceptance_is_not_used_as_personal_solve_time(self):
        tracker = make_tracker()
        s = make_submission(1, 100)
        s["author"]["teamId"] = 77
        tracker.observe([s])
        tracker.update_active({**make_problem(), "picked_at": START})
        self.assertEqual(tracker.data["sessions"][0]["status"], "active")

    def test_training_stats_hide_rating_and_label_elapsed_time(self):
        tracker = make_tracker()
        tracker.observe([make_submission(1, 120)])
        tracker.update_active({**make_problem(), "picked_at": START})
        text = render.markdown(tracker.stats_document())
        self.assertIn("| Time open | 2m 0s | 2m 0s | 2m 0s | 1 |", text)
        self.assertIn("including breaks", text)
        self.assertNotIn("2300", text)
        self.assertIn("- Completion rate: 100%", text)
        self.assertIn("| 2300 |", render.markdown(tracker.stats_document(show_details=True)))

    def test_spent_goes_to_the_last_finished_problem_and_is_capped_by_wall_clock(self):
        tracker = make_tracker()
        self.assertIn("No solved or given-up problem", tracker.record_report(600))
        first = {**make_problem(), "picked_at": START}
        tracker.observe([make_submission(1, 5000)])
        tracker.update_active(first)
        second = {**make_problem("B"), "picked_at": START + 6000}
        tracker.update_active(second, close_as="given_up")
        tracker.ensure_session({**make_problem("C"), "picked_at": START + 9000})
        self.assertIn("1h 0m of work on 100B", tracker.record_report(3600))
        self.assertIn("Not recorded", tracker.record_report(5000))
        solved, given_up, active = tracker.data["sessions"]
        self.assertEqual(given_up["spent_seconds"], 3600)
        self.assertNotIn("spent_seconds", solved)
        self.assertNotIn("spent_seconds", active)

    def test_training_stats_separate_reported_time_from_wall_clock(self):
        tracker = make_tracker()
        for index, elapsed in (("A", 3600), ("B", 7200)):
            tracker.observe([make_submission(elapsed, elapsed, p=make_problem(index))])
            tracker.update_active({**make_problem(index), "picked_at": START})
            if index == "A":
                tracker.record_report(1800)
        text = render.markdown(tracker.stats_document())
        self.assertIn("| You reported | 30m 0s | 30m 0s | 30m 0s | 1 of 2 |", text)
        self.assertIn("| Time open | 1h 30m | 1h 30m | 1h 0m | 2 |", text)
        self.assertIn("| 100A | solved | 1h 0m | 30m 0s |", text)
        self.assertIn("| 100B | solved | 2h 0m | — |", text)
        self.assertNotIn("wall clock", text)

    def test_smart_profile_favors_failures_at_similar_difficulty(self):
        tracker = make_tracker()
        for i in range(6):
            for tag, verdict in (("graphs", "WRONG_ANSWER"), ("math", "OK")):
                p = make_problem(f"{tag}{i}", tags=[tag])
                tracker.observe([make_submission(i * 2 + (tag == "math"), 600, verdict, p)])
        profile = tracker.topic_profile(2200, 2400)
        self.assertGreater(profile["graphs"]["priority"], profile["math"]["priority"])
        candidates = [make_problem("G", ["graphs"]), make_problem("M", ["math"])]
        random.seed(7)
        picks = [tracker.choose(candidates, 1, profile, [])[0]["index"] for _ in range(300)]
        self.assertGreater(picks.count("G"), picks.count("M"))
        self.assertGreater(picks.count("M"), 30, "exploration should remain possible")
        random.seed(9)
        first = tracker.choose(candidates, 2, profile, [])
        random.seed(9)
        self.assertEqual(first, tracker.choose(candidates, 2, profile, []))
        self.assertEqual(len({p["index"] for p in first}), 2)

    def test_smart_profile_counts_a_lone_failure_above_the_usual_rating(self):
        tracker = make_tracker()
        tracker.now = START + 100 * 3600
        for i, (tag, rating, close_as) in enumerate((("math", 2200, None), ("dp", 2200, None), ("flows", 2400, "given_up"))):
            p = make_problem(tag, [tag], rating)
            if not close_as:
                tracker.observe([make_submission(i, 600, p=p, mode="PRACTICE")])
            tracker.update_active({**p, "picked_at": START}, close_as=close_as)
        profile = tracker.topic_profile(2000, 2500)
        self.assertGreater(profile["flows"]["priority"], .75, "nothing else is rated 2400, but it did go worse")
        self.assertLess(profile["math"]["priority"], training.NEUTRAL_PRIORITY)
        # With nothing to compare it with, a failure says nothing about its topic.
        self.assertEqual(tracker.topic_profile(2400, 2500)["flows"]["priority"], training.NEUTRAL_PRIORITY)

    def test_rating_average_weighs_similar_ratings_and_leaves_one_sample_out(self):
        average = training.RatingAverage([(2000, 0.0, 6.0), (2300, 1.0, 1.0), (2400, 1.0, 1.0)])
        self.assertAlmostEqual(average.at(2300, 9), (1.5 + 2 * .25) / (1.5 + 2))
        self.assertAlmostEqual(average.at(2300, 9, (1.0, 1.0)), (.5 + 2 / 7) / (.5 + 2))
        self.assertAlmostEqual(average.at(3000, 9), .25, msg="nothing near: the overall average")
        self.assertEqual(training.RatingAverage([(2000, 1.0, .3)]).at(2000, 9, (1.0, .3)), 9)

    def test_skips_count_against_a_topic_only_after_a_wrong_submission(self):
        tracker = make_tracker()
        tracker.observe([make_submission(1, 600, p=make_problem("M", ["math"]), mode="PRACTICE"),
                         make_submission(2, 700, "WRONG_ANSWER", make_problem("T", ["trees"]), mode="PRACTICE")])
        tracker.update_active({**make_problem("M", ["math"]), "picked_at": START})
        for index, tag in (("T", "trees"), ("G", "games")):
            tracker.update_active({**make_problem(index, [tag]), "picked_at": START}, close_as="replaced")
        profile = tracker.topic_profile(2200, 2400)
        self.assertEqual(set(profile), {"math", "trees"})
        self.assertGreater(profile["trees"]["priority"], training.NEUTRAL_PRIORITY)
        text = render.markdown(tracker.stats_document())
        self.assertIn("(1 solved, 0 given up, 2 skipped", text)
        self.assertIn("- Completion rate: 100% of solved and given-up sessions", text)

    def test_problem_started_before_it_was_rated_and_tagged_gets_both_from_the_catalog(self):
        tracker = make_tracker()
        new = {k: v for k, v in make_problem().items() if k != "rating"}
        tracker.catalog = {}  # the round has just ended
        tracker.update_active({**new, "tags": [], "picked_at": START}, close_as="given_up")
        self.assertEqual(tracker.topic_profile(2200, 2400), {})
        tracker.catalog = make_tracker().catalog
        self.assertEqual(set(tracker.topic_profile(2200, 2400)), {"graphs"})

    def test_smart_profile_counts_slow_reported_solves_and_treats_unreported_as_average(self):
        tracker = make_tracker()
        tracker.now = START + 100 * 3600
        reports = (("graphs", 3 * 3600), ("math", 600), ("dp", None))
        for i in range(2):
            for j, (tag, spent) in enumerate(reports):
                p = make_problem(f"{tag}{i}", tags=[tag])
                picked = START + (i * 3 + j) * 4 * 3600
                tracker.observe([make_submission(f"{tag}{i}", 4 * 3600 - 60, p=p, mode="PRACTICE", start=picked)])
                tracker.update_active({**p, "picked_at": picked})
                if spent:
                    tracker.record_report(spent)
        profile = tracker.topic_profile(2200, 2400)
        self.assertGreater(profile["graphs"]["priority"], profile["dp"]["priority"])
        self.assertGreater(profile["dp"]["priority"], profile["math"]["priority"])
        self.assertAlmostEqual(profile["dp"]["priority"], training.NEUTRAL_PRIORITY, delta=1e-3)

    def test_smart_profile_counts_felt_hard_and_treats_unreported_feeling_as_average(self):
        tracker = make_tracker()
        tracker.now = START + 100 * 3600
        reports = (("graphs", "hard"), ("math", "easy"), ("dp", None))
        for i in range(2):
            for j, (tag, felt) in enumerate(reports):
                p = make_problem(f"{tag}{i}", tags=[tag])
                picked = START + (i * 3 + j) * 4 * 3600
                tracker.observe([make_submission(f"{tag}{i}", 600, p=p, mode="PRACTICE", start=picked)])
                tracker.update_active({**p, "picked_at": picked})
                if felt:
                    self.assertIn(f"felt {felt}", tracker.record_report(felt=felt))
        profile = tracker.topic_profile(2200, 2400)
        self.assertGreater(profile["graphs"]["priority"], profile["dp"]["priority"])
        self.assertGreater(profile["dp"]["priority"], profile["math"]["priority"])
        self.assertAlmostEqual(profile["dp"]["priority"], training.NEUTRAL_PRIORITY, delta=1e-3)

    def test_closing_messages_name_the_problem_and_say_time_includes_breaks(self):
        tracker = make_tracker()
        tracker.observe([make_submission(1, 120)])
        active = {**make_problem(), "picked_at": START}
        session = tracker.update_active(active)
        message = training.closing_message(session)
        self.assertIn("Solved 100A after 2m 0s open (including breaks)", message)
        self.assertIn("gitgud done", message)
        self.assertNotIn("2300", message)
        self.assertIsNone(tracker.update_active(active), "closed only once")

    def test_slowness_is_capped_and_solves_stay_below_unsolved(self):
        self.assertEqual(training.slowness(10 * training.SLOW_SOLVE_SECONDS), 1.0)
        worst_solve = training.attempt_loss(True, 100, training.slowness(10 ** 9), training.FELT_LOSS["hard"])
        self.assertLess(worst_solve, training.attempt_loss(False, 0))
        self.assertEqual(training.attempt_loss(True, 1), training.FAILED_ATTEMPT_LOSS)

    def test_practice_upsolves_late_submissions_and_pending_are_not_contest_successes(self):
        tracker = make_tracker()
        tracker.observe([
            make_submission(1, 100, "WRONG_ANSWER"),
            make_submission(2, 7200, "OK"),  # Exactly at the exclusive end.
            make_submission(3, 8000, "OK", mode="PRACTICE"),
            make_submission(4, 200, "TESTING", make_problem("B", ["math"])),
        ])
        groups = tracker.contest_groups()
        self.assertEqual(sum(map(len, groups.values())), 2)
        profile = tracker.topic_profile(2200, 2400)
        self.assertEqual(profile["graphs"]["evidence"], 1)
        self.assertNotIn("math", profile)
        self.assertEqual(tracker.topic_profile(800, 1200), {})
        tracker.now += 181 * training.DAY
        self.assertEqual(tracker.topic_profile(2200, 2400), {})


    def test_logged_solve_needs_a_solo_practice_ac_and_reports_overwrite(self):
        tracker = make_tracker()
        self.assertIn("no submissions to 100A", tracker.log_solve(100, "A"))
        tracker.observe([make_submission(1, 100, "WRONG_ANSWER", mode="PRACTICE")])
        self.assertIn("no Accepted", tracker.log_solve(100, "A"))
        team = make_submission(2, 200, mode="PRACTICE")
        team["author"]["teamId"] = 7
        tracker.observe([team])
        self.assertIn("no Accepted", tracker.log_solve(100, "A"), "team ACs are not personal solves")
        tracker.observe([make_submission(3, 300, mode="PRACTICE"), make_submission(4, 400, mode="PRACTICE")])
        message = tracker.log_solve(100, "A", 5 * 3600, "hard")
        self.assertIn("Logged 100A (Task A, logged): 1 wrong submission(s) before AC, 5h 0m of work, felt hard",
                      message)
        self.assertNotIn("2300", message)
        tracker.log_solve(100, "A", felt="ok")  # logging again overwrites, keeping the earlier time
        [session] = tracker.data["sessions"]
        self.assertEqual((session["status"], session["felt"], session["spent_seconds"]), ("logged", "ok", 5 * 3600))
        self.assertEqual((session["started_at"], session["ended_at"]), (START + 100, START + 300))
        self.assertNotIn("elapsed_seconds", session, "a logged solve has no time open")
        self.assertIn("No solved or given-up problem", tracker.record_report(600), "`done` ignores logged solves")

    def test_logged_solve_uses_problem_identity_and_refuses_tracked_or_contest_problems(self):
        tracker = make_tracker()
        div2_copy = {**make_problem("E", contest_id=101), "name": "Task A"}
        tracker.observe([make_submission(1, 100, p=div2_copy, mode="PRACTICE")])
        tracker.update_active({**make_problem(), "picked_at": START})
        self.assertIn("already a gitgud session", tracker.log_solve(101, "E"))
        tracker.observe([make_submission(2, 100, p=make_problem("B"))])  # in a virtual contest
        self.assertIn("contest or virtual contest", tracker.log_solve(100, "B"))
        self.assertEqual(len(tracker.data["sessions"]), 1)

    def test_logged_solves_feed_the_smart_profile_and_stay_out_of_session_stats(self):
        tracker = make_tracker()
        tracker.now = START + 100 * 3600
        for i in range(2):
            for tag, felt in (("graphs", "hard"), ("math", "easy")):
                p = make_problem(f"{tag}{i}", tags=[tag])
                tracker.observe([make_submission(f"{tag}{i}", 600, p=p, mode="PRACTICE")])
                tracker.log_solve(100, p["index"], 3600, felt)
        profile = tracker.topic_profile(2200, 2400)
        self.assertGreater(profile["graphs"]["priority"], profile["math"]["priority"])
        text = render.markdown(tracker.stats_document())
        self.assertIn("(0 solved,", text)
        self.assertIn("- Logged solves: 4 from outside gitgud (`gitgud log`), not in the rate or times", text)
        self.assertIn("| 100graphs0 | logged | not timed | 1h 0m |", text)
        self.assertNotIn("Completion rate", text)


class VirtualTests(unittest.TestCase):
    def report(self, submissions, contest_type="CF"):
        tracker = make_tracker()
        tracker.observe(submissions)
        standings, changes = make_standings(contest_type)
        return virtual.analyze_virtual(tracker, 100, START, submissions, standings, changes, "tester")

    def test_equal_score_ties_get_middle_rank_and_expected_performance(self):
        report = self.report([make_submission(1, 600)])
        self.assertEqual(report["score"], 960)
        self.assertEqual(report["rank"], 21)
        self.assertEqual(report["performance"], {"rating": 2000, "bound": "~"})

    def test_cf_score_uses_floor_on_decay_and_ce_has_no_penalty(self):
        self.assertEqual(virtual.cf_score(1250, 6749, 4, 10800), 677)
        report = self.report([make_submission(1, 60, "COMPILATION_ERROR"), make_submission(2, 600)])
        self.assertEqual(report["score"], 960)
        report = self.report([make_submission(1, 60, "WRONG_ANSWER"), make_submission(2, 600)])
        self.assertEqual(report["score"], 910)

    def test_extended_rounds_decay_like_the_last_full_half_hour(self):
        # Official results: 1726A (2h15m), 1740A (2h45m) and 2150A (3h15m) lose 2, 1.6 and 4/3 points a minute.
        for minutes, left in ((135, 494), (165, 496), (195, 496), (120, 494), (150, 496)):
            with self.subTest(minutes=minutes):
                self.assertEqual(virtual.cf_score(500, 183, 0, minutes * 60), left)
        self.assertEqual(virtual.cf_score(500, 0, 0, 600), 500, "shorter than half an hour")

    def test_failures_on_the_first_test_are_free(self):
        first, second = ({**make_submission(i, 60 * i, "WRONG_ANSWER"), "passedTestCount": passed}
                         for i, passed in ((1, 0), (2, 3)))
        self.assertEqual(self.report([first, make_submission(3, 600)])["score"], 960)
        self.assertEqual(self.report([first, second, make_submission(3, 600)])["score"], 910)
        self.assertEqual(self.report([first, make_submission(3, 600)], "ICPC")["penalty"], 10)
        self.assertEqual(self.report([first, second, make_submission(3, 600)], "ICPC")["penalty"], 30)
        tracker = make_tracker()
        tracker.observe([first])
        self.assertEqual(tracker.data["submissions"]["1"]["passedTestCount"], 0, "the cache keeps it")

    def test_icpc_rejection_penalty_is_the_one_official_results_confirm(self):
        for minutes, confirmed in ((10, True), (20, True), (15, False)):
            with self.subTest(minutes=minutes):
                standings, changes = make_standings("ICPC")
                for r in standings["rows"]:
                    solved = next(p for p in r["problemResults"] if p["points"])
                    solved["rejectedAttemptCount"] = 1
                    r["penalty"] += minutes
                submissions = [make_submission(1, 60, "WRONG_ANSWER"), make_submission(2, 600)]
                report = virtual.analyze_virtual(make_tracker(), 100, START, submissions, standings, changes, "tester")
                self.assertEqual(report["scoring_validated"], confirmed)
                if confirmed:
                    self.assertEqual((report["penalty"], report["rank"]), (10 + minutes, 21))

    def test_recent_level_counts_one_round_in_the_singular(self):
        report = self.report([make_submission(1, 600)])
        for count, text in ((1, "median of 1 rated round,"), (2, "median of 2 rated rounds,")):
            baseline = {"recent_performances": [{"rating": 2000, "bound": "~"}] * count}
            self.assertIn(text, render.markdown(virtual.report_document(report, baseline)))

    def test_cf_resubmission_uses_last_accepted_and_icpc_uses_first(self):
        submissions = [make_submission(1, 600), make_submission(2, 1200)]
        self.assertEqual(self.report(submissions)["score"], 870)
        report = self.report(submissions, "ICPC")
        self.assertEqual((report["score"], report["penalty"]), (1, 10))
        report = self.report([make_submission(1, 60, "WRONG_ANSWER"), make_submission(2, 600)], "ICPC")
        self.assertEqual(report["penalty"], 30)

    def test_upsolves_do_not_turn_virtual_failures_into_solves(self):
        report = self.report([make_submission(1, 600, "WRONG_ANSWER"), make_submission(2, 7300)])
        self.assertEqual(report["score"], 0)
        self.assertEqual(report["problems"][0]["status"], "attempted, unsolved")
        self.assertEqual(report["problems"][1]["status"], "unattempted")

    def test_pending_and_nonstandard_scoring_suppress_performance(self):
        report = self.report([make_submission(1, 600), make_submission(2, 700, "TESTING", make_problem("B"))])
        self.assertIsNone(report["performance"])
        tracker = make_tracker()
        standings, changes = make_standings()
        for row in standings["rows"]:
            row["problemResults"][0]["points"] = 123
        report = virtual.analyze_virtual(tracker, 100, START, [make_submission(1, 600)], standings, changes, "tester")
        self.assertIsNone(report["performance"])
        self.assertTrue(any("Scoring" in note for note in report["notes"]))

    def test_live_virtual_and_unrated_contests_do_not_invent_performance(self):
        tracker = make_tracker()
        tracker.now = START + 1000
        standings, changes = make_standings()
        report = virtual.analyze_virtual(tracker, 100, START, [make_submission(1, 600)], standings, changes, "tester")
        self.assertFalse(report["finished"])
        self.assertIsNone(report["performance"])
        tracker.now = START + 10000
        report = virtual.analyze_virtual(tracker, 100, START, [make_submission(1, 600)], standings, [], "tester")
        self.assertIsNone(report["performance"])

    def test_prior_exposure_is_flagged_and_topics_are_opt_in(self):
        tracker = make_tracker()
        tracker.observe([make_submission(1, -1000, mode="PRACTICE")])
        standings, changes = make_standings()
        report = virtual.analyze_virtual(tracker, 100, START, [make_submission(2, 600)], standings, changes, "tester")
        self.assertEqual(report["prior_exposure"], ["A"])
        for show_topics in (False, True):
            for terminal in (False, True):
                doc = virtual.report_document(report, {}, show_topics=show_topics, terminal=terminal)
                text = render.terminal(doc, 100, False) if terminal else render.markdown(doc)
                self.assertEqual("graphs" in text, show_topics)
                self.assertNotIn("2300", text)
                self.assertIn("Prior submissions exist for A", text)

    def test_multiple_virtual_starts_and_team_sessions_are_distinguished(self):
        tracker = make_tracker()
        submissions = [make_submission(1, 600), make_submission(2, 600, start=START + 100000)]
        team = make_submission(3, 600, start=START + 200000)
        team["author"]["teamId"] = 77
        tracker.observe(submissions + [team])
        self.assertEqual(len(tracker.contest_groups()), 2)

    def test_performance_is_monotonic_and_extremes_are_bounds(self):
        ratings = [2000] * 40
        values = [virtual.estimate_performance(rank, ratings) for rank in (1, 10, 21, 30, 41)]
        self.assertEqual(values[0]["bound"], ">=")
        self.assertEqual(values[-1]["bound"], "<=")
        self.assertEqual([p["rating"] for p in values], sorted([p["rating"] for p in values], reverse=True))
        self.assertIsNone(virtual.estimate_performance(10, [2000] * 19))

    def test_real_performance_uses_same_model_and_excludes_self(self):
        changes = [{"handle": f"u{i}", "oldRating": 2000, "rank": 1} for i in range(41)]
        self.assertEqual(virtual.real_performance(changes[0], changes, "U0"), {"rating": 2000, "bound": "~"})

    def test_public_standings_request_and_repeated_sync_are_cached_and_idempotent(self):
        tracker = make_tracker()
        tracker.observe([make_submission(1, 600)])
        standings, changes = make_standings()
        def response(method, params=None, verbose=False):
            if method == "user.rating":
                return []
            self.assertEqual(params, {"contestId": 100})
            if method == "contest.standings":
                return standings
            if method == "contest.ratingChanges":
                return changes
            self.fail(method)
        api = Mock(side_effect=response)
        with tempfile.TemporaryDirectory() as directory:
            for _ in range(2):
                reports = virtual.sync_contests(tracker, "tester", api, directory, "virtual", contest_id=100)
                self.assertEqual(len(reports), 1)
        self.assertEqual(len(tracker.data["virtual_reports"]), 1)
        self.assertEqual(sum(c.args[0] == "contest.standings" for c in api.call_args_list), 1)

    # --- live rounds ---

    def live(self, mode="CONTESTANT", own=True, rated=True, phase="FINISHED", ended_ago=10 ** 8, directory=None):
        """(reports, API calls, tracker) of two runs of `gitgud live` after a round where the user solved A at 10:00, as everyone
        did, and hacked twice. Another start than the VC's shows that the round's own is used."""
        tracker = make_tracker()
        start = tracker.contests[100]["startTimeSeconds"]
        tracker.observe([make_submission(1, 600, mode=mode, start=start), make_submission(2, 8000, p=make_problem("B"), mode="PRACTICE", start=start)])
        standings, changes = make_standings()
        standings["contest"]["phase"] = phase
        changes = [{**c, "newRating": 2000, "ratingUpdateTimeSeconds": start + 9000} for c in changes]
        if own:
            standings["rows"].insert(0, {
                "party": {"participantType": "CONTESTANT", "members": [{"handle": "Tester"}]}, "rank": 1, "points": 1160, "penalty": 0,
                "problemResults": [{"points": 960, "bestSubmissionTimeSeconds": 600, "rejectedAttemptCount": 0}, {"points": 0}, {"points": 0}]})
            if rated:
                changes.insert(0, {"handle": "Tester", "oldRating": 2100, "newRating": 2175, "rank": 1, "ratingUpdateTimeSeconds": start + 9000})
        def response(method, params=None, verbose=False):
            if method == "user.rating":
                return [{"contestId": 100, "oldRating": 2100, "newRating": 2175, "ratingUpdateTimeSeconds": start + 9000}] if rated and own else []
            return {"contest.standings": standings, "contest.ratingChanges": changes}[method]
        api = Mock(side_effect=response)
        with tempfile.TemporaryDirectory() as temporary, patch.object(virtual.time, "time", return_value=start + 9000 + ended_ago):
            reports = [virtual.sync_contests(tracker, "tester", api, directory or temporary, "live")[0] for _ in range(2)]
        return reports, [c.args[0] for c in api.call_args_list], tracker

    def test_a_live_round_reports_the_official_result(self):
        (report, _), calls, tracker = self.live()
        self.assertEqual((report["mode"], report["official"], report["score"], report["official_rank"]), ("CONTESTANT", True, 1160, 1), "hacks count")
        self.assertEqual([p["status"] for p in report["problems"]], ["solved", "unattempted", "unattempted"], "an upsolve stays out")
        self.assertEqual(report["rating_change"], {"old": 2100, "new": 2175})
        self.assertEqual((report["rank"], report["field_size"], report["performance"]["bound"]), (1, 40, ">="))
        text = render.markdown(virtual.report_document(report, tracker.data["baseline"]))
        self.assertIn("Live contest 100", text)
        self.assertIn("official score 1160 · rank 1", text)
        self.assertIn("2100 → 2175 (+75)", text)
        self.assertNotIn("Recent level", text, "the round isn't compared with itself")
        for absent in ("reconstructed", "Virtual", "VC", "2300", "graphs"):
            self.assertNotIn(absent, text)
        self.assertIn("2100 → 2175 (+75)", render.markdown(virtual.history_document(tracker.data, "live", tracker.now)))
        self.assertEqual((len(tracker.data["live_reports"]), tracker.data["virtual_reports"]), (1, {}), "a category of its own")
        self.assertEqual(calls.count("contest.standings"), 1, "an old round is read once")

    def test_a_live_round_out_of_competition_is_reconstructed_and_stays_out_of_smart(self):
        (report, _), _, tracker = self.live("OUT_OF_COMPETITION", own=False)
        self.assertEqual((report["official"], report["score"], report["rank"], report["performance"]), (False, 960, 21, {"rating": 2000, "bound": "~"}))
        text = render.markdown(virtual.report_document(report, {}))
        self.assertIn("Live contest (unofficial) 100", text)
        self.assertIn("reconstructed score 960", text)
        self.assertEqual(dict(tracker.contest_groups()), {}, "--smart learns from what it did before")
        self.assertIn("| unofficial |", render.markdown(virtual.history_document(tracker.data, "live", tracker.now)))

    def test_a_live_round_without_final_results_claims_nothing(self):
        (report, _), _, _ = self.live(phase="SYSTEM_TEST")
        self.assertEqual((report["finished"], report["official"], report["performance"]), (False, False, None))
        self.assertIn("being judged", " ".join(report["notes"]))
        (report, _), _, _ = self.live(own=False)
        self.assertFalse(report["official"])
        self.assertIn("aren't in the official standings", " ".join(report["notes"]))
        (report, _), _, _ = self.live(rated=False)
        self.assertEqual((report["official"], "rating_change" in report, report["official_rank"]), (True, False, 1))

    def test_results_that_can_still_change_are_asked_for_again(self):
        with tempfile.TemporaryDirectory() as directory:
            _, calls, _ = self.live(ended_ago=3600, directory=directory)
            self.assertEqual(calls.count("contest.standings"), 2, "once per run")
            self.assertEqual(calls.count("contest.ratingChanges"), 2, "the baseline and the report share one answer")
            self.assertEqual(list(Path(directory).rglob("*.json")), [])
            self.live(directory=directory)
            self.assertEqual(len(list(Path(directory).rglob("*.json"))), 2)

    def test_reports_saved_before_live_rounds_are_virtual(self):
        report = self.report([make_submission(1, 600)])
        for field in ("mode", "official"):
            del report[field]
        self.assertIn("Virtual contest 100", render.markdown(virtual.report_document(report, {})))
        self.assertIn("| 100 |", render.markdown(virtual.history_document({"virtual_reports": {"x": report}})))

    def test_each_command_points_to_the_other_for_a_contest_of_the_other_kind(self):
        tracker = make_tracker()
        tracker.observe([make_submission(1, 600)])
        with patch("builtins.print") as shown:
            self.assertEqual(virtual.sync_contests(tracker, "tester", Mock(), "/nowhere", "live", contest_id=100), [])
        self.assertIn("run `gitgud vc 100`", shown.call_args.args[0])

    def test_live_and_virtual_are_compared_only_on_rated_rounds_and_unseen_problems(self):
        now = START + 400 * training.DAY
        def report(rating, days_ago=10, bound="~", **fields):
            return {"contestId": 1, "name": "R", "started_at": now - days_ago * training.DAY, "performance": {"rating": rating, "bound": bound}, **fields}
        rated = {"mode": "CONTESTANT", "rating_change": {"old": 1, "new": 2}}
        data = {"live_reports": dict(enumerate([
                    report(2000, **rated), report(2100, **rated), report(440, mode="OUT_OF_COMPETITION"),
                    report(100, mode="CONTESTANT"), report(100, days_ago=390, **rated), report(4000, bound=">=", **rated)])),
                "virtual_reports": dict(enumerate([report(2300), report(2200), report(2250), report(3500, prior_exposure=["A"])]))}
        found = virtual.live_vs_virtual(data, now)
        self.assertEqual((found["live_rated"], found["virtual_fresh"], found["difference"]),
                         ({"contests": 2, "median_performance": 2050}, {"contests": 3, "median_performance": 2250}, None), "two rounds are too few")
        self.assertIn("needs 3 saved reports", render.markdown(virtual.history_document(data, "live", now)))
        data["live_reports"]["more"] = report(2060, **rated)
        self.assertEqual(virtual.live_vs_virtual(data, now)["difference"], -190)
        self.assertIn("-190 live", render.markdown(virtual.history_document(data, "live", now)))

class MergeTests(unittest.TestCase):
    """merge_changes: what a run saves when another gitgud saved the same file meanwhile."""

    def test_only_what_this_process_changed_is_applied(self):
        base = {"tester": {"active": {"session_id": "a", "index": "A"}, "suggestions": [{"index": "A"}],
                           "training": {"sessions": [{"id": "a", "status": "active"}], "submissions": {}}},
                "other": {"last_checked": 1}}
        mine, disk = copy.deepcopy(base), copy.deepcopy(base)
        mine["tester"]["training"]["submissions"]["1"] = {"id": 1, "verdict": "OK"}
        mine["tester"]["suggestions"].append({"index": "B"})
        disk["tester"]["active"] = None
        disk["tester"]["training"]["sessions"][0]["status"] = "given_up"
        disk["tester"]["training"]["sessions"].append({"id": "b", "status": "logged"})
        disk["tester"]["suggestions"].append({"index": "C"})
        disk["other"]["last_checked"] = 2
        merged = training.merge_changes(base, mine, disk)
        self.assertIsNone(merged["tester"]["active"])
        self.assertEqual([(s["id"], s["status"]) for s in merged["tester"]["training"]["sessions"]],
                         [("a", "given_up"), ("b", "logged")])
        self.assertEqual(merged["tester"]["training"]["submissions"], {"1": {"id": 1, "verdict": "OK"}})
        self.assertEqual([s["index"] for s in merged["tester"]["suggestions"]], ["A", "C", "B"])
        self.assertEqual(merged["other"]["last_checked"], 2)

    def test_deletions_conflicts_and_different_records(self):
        merge = training.merge_changes
        self.assertEqual(merge({"a": 1, "b": 2}, {"b": 2}, {"a": 1, "b": 3}), {"b": 3}, "a deleted here, b changed there")
        self.assertEqual(merge({"a": 1}, {"a": 2}, {"a": 3}), {"a": 2}, "a real conflict: this process wins")
        mine, disk = {"active": {"session_id": "x"}}, {"active": {"session_id": "y", "chosen": True}}
        self.assertEqual(merge({"active": None}, mine, disk), mine, "two problems are never blended into one")
        older, newer = {"synced_at": 5, "score": 1}, {"synced_at": 9, "score": 3}
        self.assertEqual(merge({}, {"r": older}, {"r": newer}), {"r": newer}, "the newer sync of a report stays")


if __name__ == "__main__":
    unittest.main()
