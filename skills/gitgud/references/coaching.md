# Coaching Memory

`gitgud coach` keeps what is worth knowing in later conversations, with any model. It is an engineering log, not a journal or a transcript. The JSON of each command is in [cli-reference.md](cli-reference.md).

## 1. What to read

In a postmortem or a training review, look at the evidence first; to evaluate an objective or plan training, read this first (SKILL.md, section 3). `gitgud coach --format json` has the active, due and proposed objectives, the latest reviews and the recurring patterns.

- A review with a non-empty `revised_by` was corrected later: read the one that revises it.
- An objective with `is_due: true` needs an evaluation: look at `gitgud coach objective sessions ID --format json` first. `null` means that part of the practice log is gone: say so and ask how the trial went.

## 2. Three layers, never blurred

- **Facts:** what gitgud's output shows (verdicts, times, confidence and grades, rejections, benchmarks, hints), with the IDs.
- **Interpretations:** your hypotheses, with an honest `kind` (`strength`, `weakness`, `pattern`, `hypothesis`) and `confidence`. One bad contest is `low`, never an established weakness. Confidence comes from distinct events, never from how many reviews say the same.
- **Active objectives:** what the user explicitly agreed to practice over a set horizon.

## 3. Reading themes and hypotheses

`recurring_patterns` (all of them: `gitgud coach patterns --format json`) groups interpretations by tag. A theme such as `triage` is a topic, not a claim: it can hold opposite hypotheses.

- `reviews` counts how often agents discussed it, which is **not** evidence. `events` counts the distinct training events behind the reviews that still stand: three reviews of one mashup are one event.
- Each hypothesis has an `id` (`rev_...#1`) and the events cited as `supporting`, `contradicting` or `inconclusive`. `unclassified` means that a review was about that event but never said what it shows: that is unknown, not support. Go back to the event if it matters.
- `status`: `open`, `refuted` (never right), `outdated` (no longer right) or `revised`. Only build advice on `open` ones.
- `last_event_at` is when the newest evidence took place; `last_seen`, when somebody last wrote about it. A weakness whose evidence is months old may be corrected by now: check recent practice first.
- gitgud never compares wordings: a claim stated twice is two hypotheses, unless the later one names the earlier.

## 4. Testing earlier interpretations

Look for counterexamples as hard as for confirmation, and write down the result:

| The evidence shows that... | Save a review with... |
|---|---|
| an earlier review misread *the same* evidence | `"revises": "rev_..."`. It replaces that whole review, so restate what still holds |
| another event supports, contradicts or doesn't settle a hypothesis | an interpretation with `"hypothesis": "rev_...#1"` and the event in `supporting_refs`, `contradicting_refs` or `inconclusive_refs` |
| the hypothesis was wrong | the same, plus `"status": "refuted"` |
| it was right, but is corrected now | the same, plus `"status": "outdated"` (`"open"` if it comes back) |
| something different is going on in the same theme | a new interpretation with the same tag and no `hypothesis` |
| nothing about it | nothing |

- **Cite the event:** kind `mashup` or `session` (local ID), `vc` or `live` (contest ID). Two problems of one contest are one event; the virtual and the live participation in one contest are two.
- **Classify only what you checked.** If the behavior had no chance to occur, the event goes in no list; if it had but you can't tell, it is `inconclusive`.
- **One counterexample doesn't refute a tendency**, as one failure doesn't establish it. Decide by the balance over the opportunities, and say why in `text`.
- **Success is evidence too.** An ordinary session that contradicts an open hypothesis is worth a short review; otherwise the memory only collects weaknesses.
- Don't force an observation into a hypothesis because one is at hand, and never erase earlier reasoning: a diagnosis marked as wrong keeps the next agent from repeating it.

## 5. Objectives

- **Few:** one to three active ones. Not a new one after every conversation.
- **Only the user activates one.** It starts `proposed`; pass `--agree --status active` only after they explicitly said yes. Reopening a closed one needs a new yes, and its evidence starts over.
- **Falsifiable:** not *"get better at DP"* but *"in the next 3 mashups, before coding a greedy or a DP transition on B/C, test it on n<=5 by brute force or write down the invariant; target 0 WAs from false transitions"*.
- **Don't prescribe again what didn't work:** check `gitgud coach objectives --all --format json` first. If something similar ended in `no_change` or `regressed`, or was abandoned, propose something else or say what is different this time.
- **When the horizon is reached, evaluate honestly** (`improving`, `mixed`, `no_change`, `regressed`, `inconclusive`, `achieved`), and close what is achieved or obsolete with a `conclusion`. The verdict is about the intervention: it doesn't prove the hypothesis behind it (section 4).

## 6. When to save a review

- after a substantive mashup, contest or training review with clear evidence;
- when the user asks to remember something;
- when evaluating a due objective;
- when the evidence changes how far an open hypothesis should be believed, in either direction.

A session that went well and says nothing new needs no review and no intervention.

Keep it short and readable without the caches: problem codes and labels in `refs`, but only the mashup ID and the letter for one that is still open. Always pass an `idempotency_key`. A correction is a new review, with a new key and `revises`. No transcripts.
