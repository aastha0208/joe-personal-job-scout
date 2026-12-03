# Prompt: propagation check

```
Compare decisions.md against spec.md. Do not edit either file.

For each decision with status "Locked":
- List every spec section it should affect.
- Quote the current spec text in each of those sections.
- Mark it PROPAGATED, PARTIAL or MISSING, with one line on what's wrong.

Then list anything in the spec that contradicts a locked decision, and any open question in the spec that a decision has already answered.

Output a table: Decision | Section | Status | Problem. Ask questions before proposing edits.
```
