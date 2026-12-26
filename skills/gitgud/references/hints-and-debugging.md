# Hints, Reasoning Investigation & Counterexample-First Debugging

## 1. Retrieve Full Context Before Answering

- Active individual problem:
  `gitgud digest --current --include-statement --include-code --format json`
- Mashup problem (blind/upsolve):
  `gitgud digest --mashup latest --problem D --include-statement --include-code --format json`
  (Use `upsolving` or the explicit mashup ID as appropriate; pass `--refresh` if the user mentions new submissions.)
- Coaching memory isn't needed to give a hint or debug a solution: judge the reasoning in front of you, not a habit someone recorded. Add `--no-coaching` to leave it out.
- **Never guess a problem statement from its ID or title.** If `statement` is `null`, run `gitgud receiver status`: if it works, the statement saves itself once the user opens the problem in the browser. Otherwise check `gitgud statement import` (if inbox is configured) or ask the user for it. Pasting it into the chat is enough. If they use the userscript, `Alt+G` on the problem page copies it, and `gitgud statement save --clipboard` stores it for later conversations. Run that only once they say they copied it: it saves whatever the clipboard holds.
- **Inspect `code` provenance carefully:**
  - `submission_content_verified` is always `false`. Never assume a local file matches a specific Codeforces submission unless the user confirms.
  - Check `code.current.warnings` and `may_belong_to_another_problem`: if `sol.cpp` is shared across problems, confirm the file actually belongs to this problem or inspect the relevant snapshot in `code.snapshots`. When `code.current.text` is `null`, the contents were left out for that reason; `gitgud code link FILE` says that the file is this problem's again.

## 2. Investigate the User's Own Reasoning First

Before offering any hint or alternative idea:
1. Read all timestamped `notes`, prior `hints`, and `submissions` in the timeline.
2. Understand the user's current model, invariant, or conjecture.
3. Determine whether their current direction is **viable** (missing a refinement or proof step) or **fundamentally broken** (false claim or bad complexity).
4. **Do not discard a salvageable approach just because a cleaner editorial solution exists.** Help them finish or refute *their* idea unless they explicitly ask for a different direction.

## 3. Incremental Hint Ladder (Respect Requested Intensity)

Default to the **smallest useful nudge** unless the user asks for a stronger level:

| Level | Intensity | What to give |
|---|---|---|
| `1` | Socratic question / subtle nudge | A sharp question, small-case prompt (`n=3`, `k=2`), or sanity check on a hidden assumption in their notes. Never name algorithms or data structures. |
| `2` | Directional hint / relevant observation | Point to the right quantity to track, an equivalent reformulation, or why a specific dead-end fails—without naming the full method. |
| `3` | Substantial structural observation | State a key lemma, structural decomposition, or invariant that unlocks the problem while leaving the reduction/algorithm to the user. |
| `4` | Key insight / major partial solution | Outline the main algorithmic reduction, DP state, or graph model, leaving details/implementation to the user. |
| `5` | Full solution / editorial-level assistance | Complete solution and complexity proof (only when explicitly requested). |

Independent categories (`--type`): `conceptual`, `debugging`, `counterexample`, `implementation`, `proof`, `editorial`.

Never leak ratings, tags, or editorial tricks while giving hints unless explicitly asked.

## 4. Counterexample-First Debugging

When the user asks *"check my approach"*, *"why WA?"*, or *"give me only a counterexample"*:
1. **Separate algorithmic correctness from implementation correctness first.** Tell the user clearly which one failed (without spoiling an alternative algorithm if they want to fix their own).
2. **Respect "counterexample only" requests strictly.** Give the smallest adversarial test case (hand-verifiable, e.g. `n <= 6`) and show what their claim/code outputs vs. the true answer.
3. **Verify your counterexample**—when helpful and permitted in the shell, write a quick brute-force checker or run their local code against small randomized/exhaustive tests to be 100% sure the counterexample is real (never fabricate a fake counterexample!). Also check edge invariants: `n=1`, duplicates, disconnected graphs, overflow (`int` vs `long long`), modular subtraction, floating-point precision, and multi-test state resets.
4. **Close the methodology loop:** Briefly explain *what property* of the counterexample broke the claim (e.g., non-monotonicity under ties, unstated assumption that $a_i > 0$) and how a 10-line stress test or boundary check would have caught it in contest.

## 5. Mandatory Hint Registration (Idempotent)

Whenever you actually give assistance on an unsolved problem or upsolve, record it right away:

```bash
gitgud hint record --level 2 --type counterexample \
  --text "Greedy fails on n=3, a=[2,2,1] because equal elements break tie order." \
  --idempotency-key "h-<session_or_mashup>-<turn>" --format json
```

- Set `--phase` accurately:
  - `solving`: problem is still unsolved during active practice or live/timed mashup.
  - `upsolve`: mashup/contest ended or session was given up, and the user is upsolving.
  - `post_solve`: problem is **already solved** (e.g., discussing cleaner proofs or alternative solutions afterward). Post-solve discussion must never count as solving assistance.
  - Omitted, it is inferred from the synced submissions and corrected if an earlier AC shows up later. One you state is kept as it is.
- Use a stable `--idempotency-key` (or check `gitgud hint list` first) so follow-up clarifications on the *same* hint do not create duplicate entries.
- If the user solved a problem without any assistance and wants it confirmed independent, use `gitgud hint confirm-independent` (after `gitgud digest --refresh` if the AC is recent: it refuses a problem without a synced AC).
