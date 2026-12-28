# Reviewing a Mashup, a Virtual Contest or a Live Round

## 1. Get the right contest, refreshed

```bash
gitgud digest --mashup latest-finished --refresh --no-coaching --include-statement --include-code --format json
gitgud digest --vc latest --refresh --no-coaching --format json
gitgud digest --live latest --refresh --no-coaching --format json
```

- `--vc` and `--live` also take a contest ID. If `mashups.pointers` shows a newer mashup than this one, make sure which one the user means.
- Open letters are hidden (code, rating, tags, benchmark row). Leave them so while the user may still upsolve them. If their config shows details, `--no-show-details --no-show-topics` hides them.

**Without the statement** you can review the process: time per problem, order, switches, rejections, hints, benchmark. **With it**, also the solving: whether the idea was right, what was missing, why a submission failed.

- Never explain a mistake or name a missing idea on a problem whose statement you haven't read, even if you recognize the title. Say what you can't judge.
- Ask for a statement or code only for the one or two problems where the reasoning matters, once the process review shows which.
- In a virtual or live contest, load them per problem: `gitgud digest --problem 1975D --include-statement --include-code --no-coaching --format json`.

## 2. Read the evidence

`mashup`, `virtual_contest` or `live_contest` has `problems`, `contest_timeline` and `upsolve_timeline`; a mashup also has a `benchmark`.

**Times**
- `ac_elapsed_seconds` counts from the start; `since_previous_ac_seconds`, from the latest earlier AC, as in the benchmark. Switching distorts it: 30m stuck on B and then 10m on C makes C look like 40m.
- **Never split time into reasoning, implementation and debugging without notes or submissions that show it.** With an idea at 22m, a WA at 35m and an AC at 58m you can; otherwise say what is unknown.

**Notes** are a time and the user's words.
- The first event on a problem is the latest it can have been opened, not when it was. The time from "solution found" to a submission is implementation only if nothing on another problem lies between. No notes on a problem without submissions means unknown, not unread.
- `correct` is the user's judgment of the idea. A correct idea with a WA points to the implementation, an incorrect one to the reasoning. `null` is unknown: ask, or suggest `gitgud vc grade CONTEST_ID` or `gitgud mashup grade`. Never read it from the verdict.
- Compare confidence with results over several problems: one 95% before a WA is an anecdote.
- With `note_timing.source: "local"`, or in `unassigned_notes`, times don't fit the contest clock and may be from another try. Compare them only with each other.
- Few or no notes is no fault. Suggest `gitgud vc start CONTEST_ID` for next time only if notes would have settled something here.

**Benchmark:** read `faster_than_solvers`, `ahead_of_everyone`, `solve_rate`, `tried_failed` and `never_submitted` together. Many who never submitted inflate `ahead_of_everyone`. With `shifted_range`, nobody in the target range entered, and the comparison is with a lower one.

**What went wrong**, simplest explanation first (a long time on B with every other letter solved isn't a triage mistake):
- *Execution:* the right algorithm with a bug, a missed edge case or no stress test.
- *Strategy:* too long on a stuck problem, an unverified idea coded with low confidence, constraints misread, a later and easier letter ignored.
- *Knowledge:* a missing observation, reduction or technique.

**What went right**, with the same care: a switch in time, an idea tested before coding, a clean first submission. These can contradict an earlier diagnosis, and nobody else will notice them. Also point out good early ideas that were dropped, if notes show them.

**Upsolves** never improve the timed result. A fast one points to time or pressure, one that needed hints to a real gap. Compare the notes on a problem during and after the contest: the same idea finished later, or a new one? A hint, an editorial or days in between are other explanations than the clock.

## 3. Compare with coaching memory

Only now read `gitgud coach --format json` and `gitgud coach history --mashup ID --format json` (for the others, `gitgud digest --vc CONTEST_ID --format json` has their earlier reviews).

- An earlier review of this contest is the same evidence, not more. Correct it with `revises` if you read it differently; if you agree, there is nothing to add.
- For each open hypothesis with a chance to show itself here: supported, contradicted or not settled ([coaching.md](coaching.md), section 4)? Don't stretch the contest to fit one.
- Does an active objective have new evidence, or is it due?

## 4. Close

- One integrated assessment. Mention an earlier hypothesis only if this contest tests or changes it.
- At most **one or two concrete interventions**, and none if the contest went well. Don't repeat one that already failed.
- Save the durable findings with `gitgud coach review add --json-stdin`. Contradicting an open hypothesis is one.

## 5. Live rounds: pressure

A live round has a rating at stake, so it also tests how the user handles nerves. Keep it apart from virtual contests: scope `{"kind": "live", "contest_id": ID}`, refs of kind `live`.

- **What the data shows:** `official_rank`, `rating_change`, times per problem, and `live_vs_virtual`, the median performance in rated live rounds and in virtual contests on unseen problems (`difference` is `null` with too few). An `unofficial` round had nothing at stake.
- **What it can't show:** how the user felt. A bad result, a rejection or a slow start is no evidence of anxiety, and the gap to virtual contests also comes from the division, the hour, tiredness or the choice of contests. Never diagnose it from results.
- **Ask once, optionally:** "How did you feel during the round, and did it change any decision?" Accept the answer, or none.
- **Save what they said as a fact, in their words,** and your reading as an interpretation with a stable tag such as `pressure`. Cite the calm rounds too: that is how a later agent sees change.
- **Aim at behavior that can be compared** between live and virtual: time to the first submission, submitting without testing, tunnel vision, silence after a rejection. Not "be less nervous".
- One bad round isn't a trend, and a rating change isn't a verdict on the user. If the distress goes beyond contests, say plainly that a person they trust or a professional helps more than a training tool.
