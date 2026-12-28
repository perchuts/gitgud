# Training Analysis and Recommendations

## 1. Gather the evidence

1. `gitgud digest --days 30 --no-coaching --format json` (with `--refresh` if the user mentions something recent). Form your own reading, including what is going well.
2. `gitgud coach objectives --all --format json` and `gitgud coach patterns --format json`: earlier hypotheses with their evidence, and what was already tried. If the request is about an objective, start here.
3. Open the sessions and mashups that matter (`gitgud digest --mashup ID --format json`, `gitgud digest --session ID --format json`) instead of guessing from totals. For a due objective, `gitgud coach objective sessions ID --format json` lists them.

## 2. Before you claim a trend

1. **Opportunities, not only incidents.** Three mistakes in four chances isn't three in forty. Put the denominator in the fact: *"stayed >30m on a stuck problem in 3 of the 4 times a later letter was still open"*. One or two incidents are a `low` confidence hypothesis.
2. **Like with like.** Harder ratings, another preset or round type, or problems seen before (`prior_exposure`) explain many changes.
3. **Help.** Solves with L3-L4 hints aren't independent ones (`practice.assistance`), and `unknown` or `no_recorded_assistance` isn't `independent`.
4. **Time.** `elapsed_open_seconds` includes breaks. Use `spent_seconds`, and check `away_minutes` before reading the time between a note and a submission.
5. **Simpler explanations first:** a hard problem for its position, every other letter already solved, a long implementation, a break, a known problem.
6. **Counterexamples.** Good decisions in ordinary sessions count: leaving a stuck problem in time is evidence against "poor triage", though nobody would have written it up.
7. **Silence isn't evidence.** No note about a proof doesn't mean that there was none, and a session with a single problem says nothing about triage.
8. **Repeated discussion isn't repeated observation** ([coaching.md](coaching.md), section 3).
9. **Is it still true?** If the recent opportunities went well, say that the weakness looks corrected and mark it `outdated`.

## 3. Where to look

- **Calibration and decisions:** `confidence_calibration` (practice) and `contest_calibration` (virtual, live, mashups, upsolving). Do ideas at 70-100% fail? Give the counts and the `ungraded` ones: with many of those, or fewer than about 20 `graded` in a bucket, there is no conclusion yet.
- **Execution:** first submissions accepted, `submission_to_ac_minutes`, clusters of WAs, repeated bugs in `lesson` and `blocker`.
- **Ceiling and breadth:** benchmark gaps (`faster_than_solvers` with `ahead_of_everyone`), upsolves, kinds of hints needed, and `smart_topics` (`null` unless the user agrees to see tags with `--show-topics`).

## 4. Recommending what to train

- If nothing needs an intervention, say so: going on as before is a valid recommendation.
- Start from the active objectives, the recent workload, the time available and the next contests. Never boilerplate (*"do more DP and upsolve"*).
- Respect the user's profiles, mashup presets (`trio`, `four`, their own) and `--smart` / `--preserve-unseen` settings.
- To practice without spending rounds they keep for virtual contests: `gitgud mashup --preserve-divs 1,combined` (a preference) and `gitgud mashup --reserve-contests 1,combined:10` (a hard limit). `gitgud mashup --contiguous` takes consecutive problems of one round, without its easy start. If no mashup is possible, suggest wider years or divisions or another preset. Lowering the reserve is the user's decision.
- **Don't pick unseen problems by hand** or list their ratings or tags. Recommend exact `gitgud` commands or settings.
- Say what the session tests or trains, and how you will both know afterwards whether it worked.
