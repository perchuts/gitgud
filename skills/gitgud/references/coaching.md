# Persistent Coaching Memory Protocol

`gitgud coach` keeps longitudinal coaching memory independent of any single model, chat window, or provider. Treat it as a clinical engineering log, not a journal or transcript archive.

## 1. Read Before Diagnosing

Before giving longitudinal feedback or closing a review:
1. Run `gitgud coach --format json` (or read the `coaching` block in `gitgud digest --format json`).
2. Inspect `active_objectives`, `due_objective_ids`, `proposed_objectives`, `recent_reviews`, and `recurring_patterns`.
3. If an objective is due (`is_due: true`), inspect the concrete evidence since activation (`gitgud coach objective sessions ID --format json`) before evaluating. If it is `null`, part of the practice log is gone: say so and ask the user how the trial went instead of assuming that it isn't due.

## 2. Strict Epistemic Separation

Every coaching record has three distinct layers—never blur them:
- **Facts (`facts`):** Directly verifiable from `gitgud` outputs (verdicts, timestamps, note confidence/grades, rejection counts, benchmark percentiles, recorded hints). Quote specific session/mashup IDs.
- **Interpretations (`interpretations`):** Your causal hypotheses, suspected strengths/weaknesses, or candidate patterns. Always assign an honest `kind` (`strength`, `weakness`, `pattern`, `hypothesis`) and `confidence` (`low`, `medium`, `high`). A single bad contest is `low` confidence, never an established weakness.
- **Agreed Objectives (`objectives` with `status: active`):** Concrete behavioral interventions the user has explicitly agreed to practice over a defined horizon.

## 3. Anti-Confirmation-Bias Rule

A later conversation may read an interpretation written by an earlier AI agent.
- **Do not treat earlier AI interpretations as ground truth.** Check whether subsequent evidence actually supports or contradicts them.
- When new data contradicts an earlier diagnosis, explicitly record a revising review (`"revises": "rev_..."`) or an evaluation explaining what changed and why.
- Preserve history: never erase earlier reasoning—append evaluations and status transitions so the trajectory of understanding remains visible.

## 4. Objective Lifecycle Discipline

- **Do not create a new objective after every conversation.** Too many concurrent active objectives dilute focus (typically 1–3 active objectives at a time is optimal).
- **Never activate an objective silently.** Creating an objective defaults to `status: proposed`. Only pass `--agree` / `status: active` after the user explicitly confirms they want to adopt it. Reopening a closed objective needs a new confirmation, and its evidence starts over.
- **Write falsifiable interventions:** Bad objective: *"get better at DP."* Good objective: *"In the next 3 mashups, before coding any greedy or DP transition on B/C, test it on n<=5 brute force or write down the invariant; target 0 WAs from false transitions."*
- **Retire or revise promptly:** When an evaluation horizon is reached (`--due`), evaluate honestly (`improving`, `mixed`, `no_change`, `regressed`, `inconclusive`, `achieved`). Close achieved or obsolete objectives (`completed` / `abandoned` / `superseded`) with a clear `conclusion`.

## 5. When to Save a Review

Save a review (`gitgud coach review add --json-stdin`) when:
- Finishing a substantive mashup, virtual contest, or multi-week training review with clear evidence, OR
- The user asks to remember a conclusion, lesson, or pattern, OR
- Evaluating a due objective.

Do **not** dump full conversation transcripts into `analysis_markdown`. Keep summaries sharp, self-contained (retain problem codes/labels in `refs` so the review remains intelligible even if disposable caches are cleared; for a mashup letter that is still open, the mashup ID and the letter, never its original code or title), and include an `idempotency_key` so retries never duplicate records. A correction is a new review: use a new key and `"revises": "rev_..."`.
