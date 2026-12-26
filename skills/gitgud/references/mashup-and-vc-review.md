# Reviewing a Mashup or Virtual Contest

## 1. Identify the Right Contest & Refresh First

- If the user says they just finished a mashup or upsolved a problem, **always refresh first**. For a review, also leave out earlier interpretations until you have your own reading (section 4):
  ```bash
  gitgud digest --mashup latest-finished --refresh --no-coaching --include-statement --include-code --format json
  ```
- If `latest_generated != latest_finished`, check `mashups.pointers` (from `gitgud digest --format json`) so you don't accidentally review an older mashup while a newer one is unattached or still awaiting sync.
- For a virtual contest: `gitgud digest --vc CONTEST_ID --no-coaching --format json` (if missing, run `gitgud vc CONTEST_ID` first).
- For a single mashup letter (e.g., upsolving D):
  ```bash
  gitgud digest --mashup upsolving --problem D --refresh --include-statement --include-code --format json
  ```

### What you can judge without the statement

`--include-statement` and `--include-code` load whatever is saved; `statement: null` and `freshness.unavailable` say what isn't.

- **Without them** you can still review the process: time per problem, order, switches, rejections, hints, benchmarks.
- **With them** you can review the solving: whether the idea was right, which observation was missing, why a submission failed.
- Never explain a mistake, or name a missing idea, on a problem whose statement you haven't read, even if you recognize its title. Say what you can't judge.
- Ask for a statement only for the one or two letters where the reasoning matters, not for all of them, and only after the process review shows which ones. The same goes for code.
- In a virtual contest, load them per problem: `gitgud digest --problem 1975D --include-statement --include-code --no-coaching --format json`.

## 2. Preserve Spoilers on Unsolved Problems

- By default, `gitgud digest` hides original codes, ratings, tags, and benchmark rows for unsolved, non-upsolved blind mashup letters.
- **Do not pass `--show-details` or `--show-topics`** if the user still intends to upsolve open letters blind. Only ask or reveal details when the user explicitly requests them.

## 3. Evidence-Based Postmortem Analysis

Read `mashup.problems`, `mashup.contest_timeline`, `mashup.upsolve_timeline`, and `mashup.benchmark` together:

1. **Separate what the timestamps actually prove from what they cannot prove:**
   - `ac_elapsed_seconds`: cumulative time from contest start.
   - `since_previous_ac_seconds`: time from the latest prior AC (same metric as the benchmark). Remember that switching between problems can distort `since_previous_ac_seconds` (e.g., spending 30m stuck on B, switching to C and solving C in 10m makes C look like 40m).
   - **Never invent reasoning vs. implementation vs. debugging splits without supporting notes or submission timestamps.** When notes exist (e.g. idea noted at 22m, first WA at 35m, AC at 58m), you *can* separate reasoning (0–22m), implementation (22–35m), and debugging (35–58m). When notes are absent, state plainly what is unknown.
2. **Read benchmarks carefully:**
   - Look at `faster_than_solvers`, `ahead_of_everyone`, `solve_rate`, `tried_failed`, and `never_submitted` together.
   - High `never_submitted` inflates `ahead_of_everyone` (entrants may never have reached the problem due to contest order).
   - Check `shifted_range`: if nobody in the target rating range entered officially (e.g., a Div. 2-only round), the benchmark compared against a lower range.
3. **Classify root causes cleanly:**
   - **Execution mistakes:** bugs after having the right algorithm (edge cases, overflow, wrong bounds, skipped stress test, messy implementation).
   - **Strategic / triage mistakes:** staying too long on a stuck problem without switching, coding an unverified conjecture with low/medium confidence, misreading constraints, ignoring overlapping band order (a later letter can be easier).
   - **Technical / conceptual gaps:** missing an observation, mathematical reduction, or known technique; failing to recognize a standard structure.
   Check the simplest explanation first: a long time on B with every other letter solved isn't a triage mistake.
4. **Look at what went right with the same care:** a timely switch, a conjecture tested before coding, a clean first submission. These are what can contradict an earlier diagnosis, and nobody else will notice them.
5. **Analyze observations & upsolves:**
   - Highlight promising early observations that were abandoned prematurely (if notes show them).
   - Inspect upsolve speed and rejections separately from timed contest performance—upsolves never retroactively improve the timed result, but rapid upsolving vs. needing hints tells you whether the barrier was contest pressure/time or a true conceptual gap.

## 4. Compare with Coaching Memory

Only now read `gitgud coach --format json` and `gitgud coach history --mashup ID --format json` (for a virtual contest, `gitgud digest --vc CONTEST_ID --format json` has its earlier reviews):

- If this contest was reviewed before, you are looking at the same evidence, not at new evidence. Correct that review with `revises` if you read it differently; if you agree, there is nothing to add.
- For each open hypothesis that had an opportunity to show itself here, decide whether this contest supports it, contradicts it or doesn't settle it ([coaching.md](coaching.md), section 4). Don't stretch the contest to fit one that it says nothing about.
- Check whether any active objective received relevant evidence, and evaluate it if it is due.

## 5. Close the Debrief

- Give one integrated assessment. Mention an earlier hypothesis only if this contest changes or tests it.
- Propose at most **1–2 concrete, actionable interventions** grounded in the contest's evidence, and none if the contest went well. Don't repeat one that was already tried without success.
- Save a concise review via `gitgud coach review add --json-stdin` when the debrief produced durable findings, keeping `facts` strictly separate from `interpretations`. Contradicting an open hypothesis is a durable finding.
