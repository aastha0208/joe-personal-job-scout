# Spec-driven development workflow

This is the workflow behind this repo, kept lean enough to reuse for any feature. The loop it replaces had four recurring costs: the spec drifting from decisions, back-and-forth with the coding agent, re-establishing context every session, and not knowing whether the code actually matched the spec.

```
problem intent → behavioural spec → ambiguity resolution → propagation check
      → technical plan → prototype / evidence → implementation → verification
```

Each arrow is a **gate**: the next stage doesn't start until the gate question has a yes.

| Stage | Output | Gate question | Template |
|-------|--------|---------------|----------|
| 1. Problem intent | One paragraph: who, what decision, what goes wrong today | Can I name the two costliest errors? | — |
| 2. Behavioural spec | `spec.md`: inputs, outcomes, rules, failure behaviour, acceptance criteria | Could someone else build it from this alone? | — |
| 3. Ambiguity resolution | Questions answered → decisions logged in `decisions.md` | Is every reviewer question either answered or listed as open? | [`spec-review.md`](templates/spec-review.md) |
| 4. Propagation check | Gap list between `decisions.md` and `spec.md`, then fixes | Does every locked decision appear in the spec, with nothing contradicting it? | [`propagation-check.md`](templates/propagation-check.md) |
| 5. Technical plan | Module list, data shapes, which parts are rules and which are model calls | Does every acceptance criterion map to a component? | — |
| 6. Prototype / evidence | Run the riskiest part on 3–5 real inputs | Did the riskiest assumption survive? | — |
| 7. Implementation | Code + tests | Do the tests cover every acceptance criterion? | — |
| 8. Verification | Eval run + error analysis | Do the evals say it does what the spec says, and do we know where it doesn't? | [`verification.md`](templates/verification.md) |

## Working rules

- **Audit before edit.** The agent surfaces gaps and asks questions before changing the spec. It never propagates a decision on its own.
- **Decisions have IDs.** Nothing is assumed to carry over; propagation is explicit.
- **Context lives in files, not chat.** A new session starts by reading `spec.md`, `decisions.md` and the latest eval report, so nothing has to be re-explained.
- **Acceptance criteria are written so they can be checked.** If a criterion can't become a test or an eval check, it gets rewritten.
