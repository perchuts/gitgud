# Persistent Coaching Memory Protocol

`gitgud coach` keeps longitudinal coaching memory independent of any single model, chat window, or provider. Treat it as a clinical engineering log, not a journal or transcript archive.

## 1. When and What to Read

For a postmortem or training review, look at the evidence first (`--no-coaching`) and read this memory second; to evaluate an objective or plan training, read it first (see SKILL.md, section 3).

1. Run `gitgud coach --format json` (or read the `coaching` block of a digest without `--no-coaching`).
2. Inspect `active_objectives`, `due_objective_ids`, `proposed_objectives`, `recent_reviews`, and `recurring_patterns`. A review with a non-empty `revised_by` was corrected later: read the one that revises it instead.
3. If an objective is due (`is_due: true`), inspect the concrete evidence since activation (`gitgud coach objective sessions ID --format json`) before evaluating. If it is `null`, part of the practice log is gone: say so and ask the user how the trial went instead of assuming that it isn't due.

## 2. Strict Epistemic Separation

Every coaching record has three distinct layers—never blur them:
- **Facts (`facts`):** Directly verifiable from `gitgud` outputs (verdicts, timestamps, note confidence/grades, rejection counts, benchmark percentiles, recorded hints). Quote specific session/mashup IDs.
- **Interpretations (`interpretations`):** Your causal hypotheses, suspected strengths/weaknesses, or candidate patterns. Always assign an honest `kind` (`strength`, `weakness`, `pattern`, `hypothesis`) and `confidence` (`low`, `medium`, `high`). A single bad contest is `low` confidence, never an established weakness. Confidence comes from distinct events and opportunities, never from how many reviews say the same.
- **Agreed Objectives (`objectives` with `status: active`):** Concrete behavioral interventions the user has explicitly agreed to practice over a defined horizon.

## 3. Reading Themes and Hypotheses

`recurring_patterns` (all of them: `gitgud coach patterns --format json`) groups interpretations by tag. A theme such as `triage` is a topic, not a claim: it can hold several hypotheses, even opposite ones.

- `reviews`: how often agents discussed it. This is **not** evidence.
- `events`: on how many distinct training events the reviews that weren't revised rest. Three reviews of one mashup are one event.
- `hypotheses`: each claim with its `id` (`rev_...#1`), its `status`, and the events cited for and against it:
  - `supporting`, `contradicting`, `inconclusive`: what an agent explicitly said that the event shows.
  - `unclassified`: the review was about that event but never said what it shows. That is unknown, not support. Most older records are like this; go back to the event (`gitgud digest --mashup ID --no-coaching --format json`) if it matters.
  - All four empty: no evidence on record.
- `status`: `open`, `refuted` (it was never right), `outdated` (it was right, but no longer is) or `revised` (the reviews that stated it were revised). Don't build advice on anything that isn't `open`.
- `last_event_at`: when the newest dated event took place; `last_seen` is only when somebody last wrote about it. An open weakness whose evidence is months old may be corrected by now: check recent practice before repeating it.

gitgud never compares wordings, so two agents stating the same claim appear as two hypotheses unless the later one names the earlier.

## 4. Testing Earlier Interpretations

Look for counterexamples as hard as for confirmation, and record what the evidence says about a hypothesis where the next agent will find it:

| The evidence shows that... | Save a review with... |
|---|---|
| an earlier review misread *the same* evidence | `"revises": "rev_..."`. It replaces that whole review, so restate the parts that still hold |
| another event supports, contradicts or doesn't settle an earlier hypothesis | an interpretation with `"hypothesis": "rev_...#1"` and the event in `supporting_refs`, `contradicting_refs` or `inconclusive_refs` |
| the hypothesis was wrong | the same, plus `"status": "refuted"` |
| it was right, but the weakness is now corrected | the same, plus `"status": "outdated"` (`"open"` if it comes back) |
| something different is going on in the same theme | a new interpretation with the same tag and no `hypothesis` |
| nothing about it | nothing |

- **Give the event, not only the detail:** refs of kind `mashup` or `session` (local ID), `vc` or `live` (contest ID) identify the training event. The virtual and the live participation in one contest are different events. Two problems of one contest are one event.
- **Classify only what you checked.** An event where the behavior had no chance to occur belongs in none of the lists; one where it did but you can't tell is `inconclusive`.
- **One counterexample doesn't refute a tendency**, just as one failure doesn't establish it. Refute or retire it when the balance over the opportunities says so, and say why in `text`.
- **Success is evidence too.** If an ordinary session contradicts an open hypothesis, that is worth one short review even if nothing else is. Failures get written up by themselves; without this, the memory only ever accumulates weaknesses.
- Don't force a new observation into an existing hypothesis or theme because one is at hand.
- Preserve history: never try to erase earlier reasoning. A wrong diagnosis that is marked as such keeps the next agent from making it again.

## 5. Objective Lifecycle Discipline

- **Do not create a new objective after every conversation.** Too many concurrent active objectives dilute focus (typically 1–3 active objectives at a time is optimal).
- **Never activate an objective silently.** Creating an objective defaults to `status: proposed`. Only pass `--agree` / `status: active` after the user explicitly confirms they want to adopt it. Reopening a closed objective needs a new confirmation, and its evidence starts over.
- **Write falsifiable interventions:** Bad objective: *"get better at DP."* Good objective: *"In the next 3 mashups, before coding any greedy or DP transition on B/C, test it on n<=5 brute force or write down the invariant; target 0 WAs from false transitions."*
- **Don't prescribe again what didn't work:** before proposing an intervention, check `gitgud coach objectives --all --format json`. If a similar one ended in `no_change` or `regressed`, or was abandoned, propose something else or say what is different this time.
- **A verdict is about the intervention, not the diagnosis:** `improving` doesn't prove that the hypothesis behind it was right. Record evidence on the hypothesis separately (section 4).
- **Retire or revise promptly:** When an evaluation horizon is reached (`--due`), evaluate honestly (`improving`, `mixed`, `no_change`, `regressed`, `inconclusive`, `achieved`). Close achieved or obsolete objectives (`completed` / `abandoned` / `superseded`) with a clear `conclusion`. Through the MCP tools you can't: recommend it in `follow_up`, and the user closes it ([mcp-tools.md](mcp-tools.md)).

## 6. When to Save a Review

Save a review (`gitgud coach review add --json-stdin`) when:
- Finishing a substantive mashup, virtual contest, live round, or multi-week training review with clear evidence, OR
- The user asks to remember a conclusion, lesson, or pattern, OR
- Evaluating a due objective, OR
- The evidence changes how far an open hypothesis should be believed, in either direction (a short review is enough).

A session that went well and says nothing new needs no review and no new intervention.

Do **not** dump full conversation transcripts into `analysis_markdown`. Keep summaries sharp, self-contained (retain problem codes/labels in `refs` so the review remains intelligible even if disposable caches are cleared; for a mashup letter that is still open, the mashup ID and the letter, never its original code or title), and include an `idempotency_key` so retries never duplicate records. A correction is a new review: use a new key and `"revises": "rev_..."`.
