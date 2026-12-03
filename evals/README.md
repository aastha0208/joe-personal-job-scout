# Evals

The question these evals answer: **does the tool make the call I would make, and when it doesn't, why not?**

## What gets measured

| Layer | What it catches | How |
|-------|-----------------|-----|
| **Outcome agreement** | Wrong call vs my own decision | Labeled cases from my real job search, confusion matrix |
| **Costly errors** | The two mistakes that actually cost me: a missed opportunity (I applied, tool says SKIP) and wasted effort (I skipped, tool says APPLY) | Counted separately from overall accuracy |
| **Code checks** | Acceptance criteria AC2–AC6: quotes are verbatim, cited facts exist, no forbidden claims, EXPLORE has questions, scores match the outcome | [`checks.py`](checks.py), deterministic and free to run |
| **Grounding judge** | A claim about my experience that the cited fact doesn't support | [`judge.py`](judge.py), one LLM judge for one binary failure mode, validated against my labels (TPR/TNR) before I trust it |
| **Ablation** | Whether the rule gates earn their place | Same cases with `--no-gates`: the model decides alone |

## The dataset

- **Private set:** 18 real postings from my 2026 search, each labeled with my own decision. Postings and role names stay in `data/private/` (git-ignored). Only anonymous IDs and aggregates are published.
  - *Explicit labels* (10): I scored the role and set a priority. Top priority / Apply → APPLY; Selective stretch → EXPLORE; Low priority / Decided not to apply → SKIP.
  - *Revealed labels* (8): I applied without recording a priority, so the label is APPLY. These are weaker labels, so the report also shows agreement on explicit labels only.
  - Skewed toward APPLY (12 APPLY, 3 EXPLORE, 3 SKIP), because the roles I bother to record are mostly ones I applied to. Overall accuracy flatters a tool that over-applies, which is why the costly errors are reported separately.
- **Label leakage guard:** my notes on each card (scores, priority, rationale) were stripped from the posting text. `tests/test_leakage.py` fails if any of that text gets back in.
- **Example set:** 3 fictional cases in `data/examples/`, safe to publish and used for the demo.

## Error analysis process

Following the method from Hamel Husain and Shreya Shankar's *AI Evals for Engineers & PMs* course: read traces before writing metrics.

1. `python -m evals.run_evals --dataset private --judge` writes one trace per case and a review sheet: `evals/review/<run>.csv`.
2. **Open coding:** read every trace. In `open_code_note`, write in plain words what went wrong first. Don't use categories yet.
3. **Axial coding:** group the notes into a few failure categories. Put them in `failure_category` (separate several with `;`).
4. `python -m evals.report` tallies the categories in the report.
5. Fix the most frequent category, rerun, and compare. The cache makes reruns free when nothing changed.

Starting categories I expect, to be confirmed or replaced by what the traces actually show:

| Category | Looks like |
|----------|------------|
| `extraction-miss` | Posting states location or pay, but the extracted facts say null |
| `gate-too-strict` | A rule blocks a role I'd consider (e.g. provinces listed for benefits, not eligibility) |
| `gate-too-loose` | A rule passes a role that breaks a constraint stated in unusual wording |
| `silence-as-miss` | Profile says nothing, and the requirement is marked MISS instead of UNKNOWN (D003) |
| `title-inflation` | Over-rates attainability for Director/Staff titles with tenure asks |
| `trap-blind` | Misses the "accountability without decision rights" pattern |
| `unsupported-claim` | Says I have experience a fact doesn't show |

## Validating the judge

Fill in `judge_labels.csv` by hand (PASS/FAIL per trace, about 20 rows) **before** reading the judge's verdicts. The report then shows TPR and TNR. Until there are labels, the report marks the judge as unverified.
