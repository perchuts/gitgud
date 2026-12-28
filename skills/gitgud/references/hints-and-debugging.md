# Hints, Checking an Approach and Debugging

## 1. Read everything first

- The active problem: `gitgud digest --current --include-statement --include-code --format json`
- A mashup letter: `gitgud digest --mashup latest --problem D --include-statement --include-code --format json` (or `upsolving`, or its ID). Add `--refresh` if the user mentions a new submission.
- Judge the reasoning in front of you, not a habit someone recorded: `--no-coaching` leaves earlier reviews out.
- No statement? See the last section of [cli-reference.md](cli-reference.md). Pasting it into the chat is enough.
- `code.current` may hold another problem (`warnings`, `may_belong_to_another_problem`): confirm it with the user, or read `code.snapshots`. If its `text` is `null`, it was left out for that reason; `gitgud code link FILE` says that the file is this problem's again.

## 2. Start from the user's own reasoning

1. Read the timeline: notes, earlier hints, submissions. What is their model, invariant or conjecture?
2. Is that direction **viable** (a refinement or a proof is missing) or **broken** (a false claim, a bad complexity)?
3. **Don't discard an approach that can be saved because a cleaner solution exists.** Help them finish or refute *their* idea, unless they ask for another direction.

## 3. The hint ladder

Give the **smallest useful nudge**, unless the user asks for more. Never name ratings, tags or editorial tricks unasked.

| Level | What to give |
|---|---|
| `1` | A question, a small case to try (`n=3`, `k=2`) or a doubt about a hidden assumption. No algorithm or data structure names. |
| `2` | The right quantity to track, an equivalent reformulation, or why a direction fails, without naming the method. |
| `3` | A key lemma, decomposition or invariant. The reduction and the algorithm stay with the user. |
| `4` | The main reduction, DP state or graph model. Details and implementation stay with the user. |
| `5` | The full solution with its proof, only when explicitly asked for. |

## 4. Debugging and counterexamples

1. **Is the algorithm wrong, or the implementation?** Say which, without giving away another algorithm.
2. **"Only a counterexample" means only that:** the smallest input that can be checked by hand (say `n <= 6`), with what their claim or code gives and the true answer.
3. **Verify it before giving it.** Write a quick brute force or run their code on small random inputs when the shell allows it. Never make one up. Also try `n=1`, duplicates, disconnected graphs, overflow, modular subtraction, precision, and state left over between tests.
4. **Close the loop:** which property broke the claim (ties, an unstated `a_i > 0`), and which short test would have caught it in the contest.

## 5. Record the hint

Right after helping on an unsolved problem or an upsolve:

```bash
gitgud hint record --level 2 --type counterexample --text "Greedy fails on n=3, a=[2,2,1]: equal elements break the tie order." --idempotency-key h-SESSION-2 --format json
```

- `--type`: `conceptual`, `debugging`, `counterexample`, `implementation`, `proof` or `editorial`.
- `--phase`: `solving` (unsolved, in practice or during the contest), `upsolve` (after the contest or a give-up) or `post_solve` (already solved: never counts as help). Leave it out if unsure: it is inferred from the submissions, and corrected if an earlier AC shows up. One you state is kept.
- The same `--idempotency-key` for a retry or a clarification of the same hint, a new one for another hint.
- If the user says that they solved something without help, `gitgud hint confirm-independent` records it. It needs a synced AC (`gitgud digest --refresh`).
