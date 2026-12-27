# Longitudinal Training Analysis & Recommendations

## 1. Gather Multi-Window Evidence

Start compact and expand only where patterns warrant deeper inspection:
1. `gitgud digest --days 30 --no-coaching --format json` (add `--refresh` if the user mentions recent contests/solves). Form your own reading of it before step 2, including what is going well.
2. `gitgud coach objectives --all --format json` and `gitgud coach patterns --format json`: earlier hypotheses, the evidence cited for and against each, and the interventions already tried. When the request is about an objective itself, start here.
3. For any objective due for evaluation (`is_due: true`), inspect `gitgud coach objective sessions ID --format json` and retrieve specific sessions/mashups (`gitgud digest --mashup ID --format json` or `gitgud digest --session ID --format json`) rather than guessing from aggregates.

## 2. Analytical Rigor & Confound Control

Avoid superficial pattern-matching. Before asserting any trend or weakness, check:

1. **Sample size and opportunities:** Do not generalize from 1–2 incidents. Label small-sample signals explicitly as `confidence: low` hypotheses. Count how often the behavior *could* have occurred, not only how often it did: three mistakes in four opportunities are very different from three in forty. Put the denominator in the fact (*"stayed >30m on a stuck problem in 3 of the 4 times a later letter was still open"*).
2. **Difficulty & format shifts:** A lower completion rate or slower median time may reflect moving from `2000–2200` to `2300–2500`, switching from `trio` to `four` mashups, or shifting from Educational rounds to Div. 1/Combined rounds. Compare like with like.
3. **Prior exposure:** Virtual contests with `prior_exposure` are not fresh-contest benchmarks.
4. **Assistance status (4 states):** Check `practice.assistance` carefully:
   - `independent` (explicitly confirmed),
   - `no_recorded_assistance` (tracked era without logged hints—absence of a record is not proof of independence),
   - `assisted` (check `by_max_level`, `by_category`, and `median_seconds_from_first_hint_to_solve`),
   - `unknown` (historical solves before hint tracking).
   An apparent jump in solve rate driven by L3–L4 hints is very different from an independent solve rate jump.
5. **Time open vs. reported time:** Never treat `elapsed_open_seconds` (which includes breaks) as focused working time. Use `spent_seconds` when available, and check `away_minutes` before interpreting note-to-submission intervals.
6. **Correlation vs. causation & disconfirming evidence:** Actively look for counter-evidence to prior coaching hypotheses (e.g., *"earlier review hypothesized greedy overconfidence, but in the last 4 mashups 3 of 4 WAs were implementation bugs on proved DP solutions"*). Good decisions in unremarkable sessions count: switching away from a stuck problem in time is evidence against "poor triage" even if nobody would have written it up.
7. **Alternative explanations:** Before attributing something to a habit or a cognitive tendency, rule out the simpler ones: the problem was hard for its position, every other letter was already solved, a long implementation, a break, a known problem.
8. **Absence of evidence vs. evidence of absence:** No notes about a proof doesn't mean that there was no proof, and no triage mistakes in sessions with a single problem says nothing about triage. Only sessions where the behavior could have shown itself count for or against a hypothesis.
9. **Repeated discussion vs. repeated observation:** `reviews` on a theme counts mentions; `events` and the evidence of each hypothesis count observations. Reviews of the same contest, and agents quoting each other, are one observation.
10. **Is it still true?** Compare `last_event_at` with recent practice. If the recent opportunities went well, say that the weakness looks corrected and mark it `outdated` instead of repeating the advice.

## 3. Evaluating Recurring Bottlenecks

Look across three orthogonal axes typical of WF-level / high-CF competitors:
- **Calibration & decision-making:** Compare `confidence_calibration` buckets against actual accuracy; check whether high-confidence conjectures (`70–89%`, `90–100%`) are failing before coding or in contest WAs. `contest_calibration` has the same for ideas in virtual contests, live rounds, mashups and upsolves. Give the counts, and the `ungraded` ones: with many of them, or fewer than about 20 `graded` in a bucket, there is no conclusion yet.
- **Execution reliability:** First-submission AC rate, `submission_to_ac_minutes`, WA clusters in mashup timelines, repeated bug classes in `lesson`/`blocker` entries.
- **Problem-solving ceiling & breadth:** `--smart` topic priorities (`smart_topics`, `null` unless the user agrees to see tags with `--show-topics`), mashup benchmark gaps (`faster_than_solvers` vs `ahead_of_everyone` across rating bands), upsolve conversion rate, and recurring categories of hints needed (`conceptual` vs `proof` vs `counterexample`).

## 4. Concrete Training Recommendations

When the user asks *"what should I train today?"* or *"plan this week"*:
- If the evidence shows no problem worth an intervention, say so: continuing as before is a valid recommendation.
- Anchor recommendations to **current active objectives**, recent workload, available time, and upcoming contests—never recycle generic boilerplate (*"do more DP and upsolve"*).
- Respect existing `gitgud` profiles, mashup presets (`trio`, `four`, custom presets), and `--smart` / `--preserve-unseen` preferences.
- **Never spoil unseen problems** (do not fetch or list ratings/tags of unseen candidates to pick by hand—recommend exact `gitgud` commands or profile/filter settings instead).
- Explain *why* the recommended session specifically tests or trains the targeted bottleneck, and how you will know afterward whether it worked.
