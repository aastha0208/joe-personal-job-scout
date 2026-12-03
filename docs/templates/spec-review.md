# Prompt: senior-engineer spec review

Paste into a coding agent together with `spec.md` and `decisions.md`.

```
You are a senior engineer about to implement this spec. Do not write code and do not edit the spec.

Read spec.md and decisions.md. Report, in this order:
1. BLOCKERS: ambiguities that would force you to guess during implementation. For each: the section, the exact wording, and the two (or more) readings it allows.
2. CONTRADICTIONS: places where two sections, or a section and a decision, disagree.
3. MISSING PRODUCT DECISIONS: behaviour the spec doesn't define (empty input, conflicting signals, model errors, etc.).
4. UNTESTABLE CRITERIA: acceptance criteria you could not turn into a test.

Number everything (A1, A2...). End with the three items that most need a decision before work starts.
```
