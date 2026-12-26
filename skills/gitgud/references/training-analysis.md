# Longitudinal Training Analysis & Recommendations

## 1. Gather Multi-Window Evidence

Start compact and expand only where patterns warrant deeper inspection:
1. `gitgud digest --days 30 --format json` (add `--refresh` if the user mentions recent contests/solves).
2. `gitgud coach objectives --all --format json` and `gitgud coach patterns --format json`.
3. For any objective due for evaluation (`is_due: true`), inspect `gitgud coach objective sessions ID --format json` and retrieve specific sessions/mashups (`gitgud digest --mashup ID --format json` or `gitgud digest --session ID --format json`) rather than guessing from aggregates.

## 2. Analytical Rigor & Confound Control

Avoid superficial pattern-matching. Before asserting any trend or weakness, check:

1. **Sample size:** Do not generalize from 1–2 incidents. Label small-sample signals explicitly as `confidence: low` hypotheses.
2. **Difficulty & format shifts:** A lower completion rate or slower median time may reflect moving from `2000–2200` to `2300–2500`, switching from `trio` to `four` mashups, or shifting from Educational rounds to Div. 1/Combined rounds. Compare like with like.
3. **Prior exposure:** Virtual contests with `prior_exposure` are not fresh-contest benchmarks.
4. **Assistance status (4 states):** Check `practice.assistance` carefully:
   - `independent` (explicitly confirmed),
   - `no_recorded_assistance` (tracked era without logged hints—absence of a record is not proof of independence),
   - `assisted` (check `by_max_level`, `by_category`, and `median_seconds_from_first_hint_to_solve`),
   - `unknown` (historical solves before hint tracking).
   An apparent jump in solve rate driven by L3–L4 hints is very different from an independent solve rate jump.
5. **Time open vs. reported time:** Never treat `elapsed_open_seconds` (which includes breaks) as focused working time. Use `spent_seconds` when available, and check `away_minutes` before interpreting note-to-submission intervals.
6. **Correlation vs. causation & disconfirming evidence:** Actively look for counter-evidence to prior coaching hypotheses (e.g., *"earlier review hypothesized greedy overconfidence, but in the last 4 mashups 3 of 4 WAs were implementation bugs on proved DP solutions"*).

## 3. Evaluating Recurring Bottlenecks

Look across three orthogonal axes typical of WF-level / high-CF competitors:
- **Calibration & decision-making:** Compare `confidence_calibration` buckets against actual accuracy; check whether high-confidence conjectures (`70–89%`, `90–100%`) are failing before coding or in contest WAs.
- **Execution reliability:** First-submission AC rate, `submission_to_ac_minutes`, WA clusters in mashup timelines, repeated bug classes in `lesson`/`blocker` entries.
- **Problem-solving ceiling & breadth:** `--smart` topic priorities (`smart_topics`, `null` unless the user agrees to see tags with `--show-topics`), mashup benchmark gaps (`faster_than_solvers` vs `ahead_of_everyone` across rating bands), upsolve conversion rate, and recurring categories of hints needed (`conceptual` vs `proof` vs `counterexample`).

## 4. Concrete Training Recommendations

When the user asks *"what should I train today?"* or *"plan this week"*:
- Anchor recommendations to **current active objectives**, recent workload, available time, and upcoming contests—never recycle generic boilerplate (*"do more DP and upsolve"*).
- Respect existing `gitgud` profiles, mashup presets (`trio`, `four`, custom presets), and `--smart` / `--preserve-unseen` preferences.
- **Never spoil unseen problems** (do not fetch or list ratings/tags of unseen candidates to pick by hand—recommend exact `gitgud` commands or profile/filter settings instead).
- Explain *why* the recommended session specifically tests or trains the targeted bottleneck, and how you will know afterward whether it worked.
