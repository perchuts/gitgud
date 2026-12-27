# Reviewing a Mashup, Virtual Contest or Live Round

## 1. Identify the Right Contest & Refresh First

- If the user says they just finished a mashup or upsolved a problem, **always refresh first**. For a review, also leave out earlier interpretations until you have your own reading (section 4):
  ```bash
  gitgud digest --mashup latest-finished --refresh --no-coaching --include-statement --include-code --format json
  ```
- If `latest_generated != latest_finished`, check `mashups.pointers` (in the same output) so you don't accidentally review an older mashup while a newer one is unattached or still awaiting sync.
- For a virtual contest: `gitgud digest --vc CONTEST_ID --refresh --no-coaching --format json` (`--vc latest` for the newest one).
- For a live round: `gitgud digest --live CONTEST_ID --refresh --no-coaching --format json` (or `--live latest`), which reads the official results. See section 6: live rounds are a category of their own.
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
- In a virtual or live contest, load them per problem: `gitgud digest --problem 1975D --include-statement --include-code --no-coaching --format json`.

## 2. Preserve Spoilers on Unsolved Problems

- By default (unless the user's config turns on `--show-details` or `--show-topics`; `--no-show-details --no-show-topics` insists), `gitgud digest` hides original codes, ratings, tags, and benchmark rows for unsolved, non-upsolved blind mashup letters.
- **Do not pass `--show-details` or `--show-topics`** if the user still intends to upsolve open letters blind. Only ask or reveal details when the user explicitly requests them.

## 3. Evidence-Based Postmortem Analysis

Read `mashup.problems`, `mashup.contest_timeline`, `mashup.upsolve_timeline`, and `mashup.benchmark` together. A virtual or live contest has `problems`, `contest_timeline` and `upsolve_timeline`:

1. **Separate what the timestamps actually prove from what they cannot prove:**
   - `ac_elapsed_seconds`: cumulative time from contest start.
   - `since_previous_ac_seconds`: time from the latest prior AC (same metric as the benchmark). Remember that switching between problems can distort `since_previous_ac_seconds` (e.g., spending 30m stuck on B, switching to C and solving C in 10m makes C look like 40m).
   - **Never invent reasoning vs. implementation vs. debugging splits without supporting notes or submission timestamps.** When notes exist (e.g. idea noted at 22m, first WA at 35m, AC at 58m), you *can* separate reasoning (0–22m), implementation (22–35m), and debugging (35–58m). When notes are absent, state plainly what is unknown.
   - **Read the user's notes on a contest for what they are:** a time and their words. The first event on a problem is the latest it can have been opened, not when it was. A gap between a note such as "solution found" and the first submission is implementation time only if nothing on another problem lies between. Notes on another problem show a switch; none on a problem without submissions means unknown, not unread.
   - Compare the confidence before a submission with its verdict, over several problems: one 95% before a WA is an anecdote.
   - `correct` on a note is the user's judgment of the idea. A correct idea with a WA points to the implementation, an incorrect one to the reasoning. `null` is unknown: ask, or suggest `gitgud vc grade CONTEST_ID` or `gitgud mashup grade`, instead of reading it from the verdict.
   - `note_timing.source: "local"` or `unassigned_notes`: the times don't fit the contest clock, so compare them only with each other. They may be from another try at the same contest.
   - Few or no notes is no fault. Suggest `gitgud vc start CONTEST_ID` for the next contest only if they would have settled something here.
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
   - For a virtual or live contest, set the notes on a problem during the contest next to those in `upsolve_timeline`: the same idea finished later, or a new one? Hints there, an editorial, or days in between are other explanations than the clock.

## 4. Compare with Coaching Memory

Only now read `gitgud coach --format json` and `gitgud coach history --mashup ID --format json` (for a virtual contest, `gitgud digest --vc CONTEST_ID --format json` has its earlier reviews):

- If this contest was reviewed before, you are looking at the same evidence, not at new evidence. Correct that review with `revises` if you read it differently; if you agree, there is nothing to add.
- For each open hypothesis that had an opportunity to show itself here, decide whether this contest supports it, contradicts it or doesn't settle it ([coaching.md](coaching.md), section 4). Don't stretch the contest to fit one that it says nothing about.
- Check whether any active objective received relevant evidence, and evaluate it if it is due.

## 5. Close the Debrief

- Give one integrated assessment. Mention an earlier hypothesis only if this contest changes or tests it.
- Propose at most **1–2 concrete, actionable interventions** grounded in the contest's evidence, and none if the contest went well. Don't repeat one that was already tried without success.
- Save a concise review via `gitgud coach review add --json-stdin` when the debrief produced durable findings, keeping `facts` strictly separate from `interpretations`. Contradicting an open hypothesis is a durable finding.

## 6. Live Rounds: Performing Under Pressure

A live round has a rating at stake, so it also tests how the user handles nerves and doubts about their own level. Review it like any contest (sections 2-5), and keep it apart from virtual contests: scope `{"kind": "live", "contest_id": ID}`, refs of kind `live`, never `vc`.

- **What the data shows:** `live_contest` (score, `official_rank`, `rating_change`, timing per problem) and `live_vs_virtual` (median performance in rated live rounds and in virtual contests on unseen problems; `difference` is `null` with too few of either). `unofficial: true` had no rating at stake and is often only one problem: don't read pressure into it.
- **What it can't show:** how the user felt. A bad result, a rejection or a slow start is not evidence of anxiety, and a gap to virtual contests also comes from the division, the time of day, tiredness or the choice of contests. Never diagnose it from results.
- **Ask, once and optionally:** e.g. "How did you feel during the round, and did it change any decision?" Take the answer as it is, and don't press if they'd rather not say.
- **Save what they said as a fact, in their words** (`facts`: "The user said they froze after the WA on C"), and your reading as an interpretation with a stable tag such as `pressure`. Cite the round as evidence, also a round where they stayed calm: that is what lets a later agent see change.
- **Look for behavior that can be compared** between live and virtual: time to the first submission, submitting without testing, tunnel vision on one problem, no submissions after a rejection. An intervention should target one of those (objective rules in [coaching.md](coaching.md)), not "be less nervous".
- One bad round isn't a trend, and a rating change isn't a verdict on the user. If the distress goes beyond contests, say plainly that a person they trust or a professional helps more than a training tool.
