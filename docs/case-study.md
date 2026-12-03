# Case study: evaluating an AI tool against my own judgment

> Draft. Sections marked **TODO(after eval run)** are filled in from `evals/results/report.md` and my error-analysis notes once the evals have run on my labeled cases.

## The problem

During my 2026 job search I tracked more than 60 roles on a board. For each one that looked promising, I did the same 30–60 minute routine: check location and pay, score it against 11 personal criteria, judge fit and attainability separately, and decide whether to tailor a resume.

Two kinds of mistakes were expensive:
- **Wasted effort:** tailoring for a role that broke a constraint or was never attainable.
- **Missed opportunities:** dismissing a good role because the posting was vague.

I wanted a tool that makes the same call I would. More importantly, I wanted to **know** when it doesn't.

## Spec first

I wrote the spec before any code: problem, inputs, outcomes, decision rules, failure behaviour, edge cases, non-goals, acceptance criteria and worked examples. A simulated senior-engineer review produced a list of blockers. I logged every resolution as a numbered decision, then ran a propagation check between the decision log and the spec. That check found six places where the spec had drifted from decisions I had already made. They're listed in [`decisions.md`](decisions.md).

The decisions that shaped the build most:
- **Hybrid decision (D005):** rules determine which outcomes are allowed; the model chooses within that set.
- **MISS vs UNKNOWN (D003):** a missing fact in the posting is a question, not a penalty.
- **Evidence for every claim (D006):** written so that it could be checked in code.

## Building an honest eval set

The answer key is my own past decisions: 18 postings, each with the call I made.

Three things I had to get right:
1. **Label strength.** Ten labels are explicit: I scored the role and set a priority. Eight are revealed: I applied without recording a priority. The report shows agreement on both, so weak labels can't inflate the result.
2. **Class imbalance.** The set is 12 APPLY, 3 EXPLORE, 3 SKIP. A tool that always says APPLY would score 67%. So the headline metrics are the two costly errors, not accuracy.
3. **Label leakage.** My board cards mixed the posting text with my own scores and notes. I stripped those, then wrote a test that fails if any scoring language remains. The test failed on the first run: one card had a "Cons" list and an "Upgrade to Selective stretch if…" line appended *after* the posting text, below my section filter. Another card's posting sat underneath a template block, so my first cleanup pass deleted the whole posting. Both were fixed, and the test now guards every rebuild of the dataset.

## Results

**TODO(after eval run):**
- Agreement with my decisions: overall and explicit labels only.
- Missed opportunities and wasted effort, gated vs. ablation.
- Code-check pass rates, and which acceptance criterion fails most.
- Judge alignment (TPR/TNR) against my hand labels.

## Where it breaks

**TODO(after eval run):** open-coding notes → failure categories, with counts. For each of the top two categories: one anonymised example, the root cause, and the fix.

## What changed because of the evals

**TODO(after the second run):** before/after numbers for the fixes above.

## What I'd do next

- Grow the set past 50 cases, prioritising EXPLORE and SKIP labels, the classes I have least data on.
- Re-label a random sample after two weeks to measure my own consistency. The tool can't be held to a higher bar than I hold myself.
- Feed in outcomes (screen / no screen) to test whether attainability scores predict anything.
