# Job Opportunity Evaluator: Product Spec (V1)

> **Archived.** This is the original V1 spec, written before any code and kept for the record. It was superseded in December 2026 by [`spec.md`](spec.md), which describes the product as built (D019 replaced the three model-scored dimensions in §5 and the model's choice of outcome in §7). One change from the original: the worked example in §12 uses a fictional profile fact instead of a real one.

> Spec-driven: this document was written and reviewed before any code. Decisions are tracked in [`decisions.md`](decisions.md) and referenced as `[Dxxx]`.

## 1. Problem

A senior candidate looking at dozens of postings a week makes the same judgment over and over: *is this worth a tailored application?* Doing it carefully takes 30–60 minutes per role: read the posting, check hard constraints, map requirements to evidence, judge whether it's a real step forward or a trap. Doing it quickly produces two expensive errors:

- **False APPLY:** hours spent tailoring for a role that breaks a hard constraint or was never attainable.
- **False SKIP:** a strong-fit role dismissed because the posting was vague or used unfamiliar wording.

## 2. Product

A local web app (and a command-line tool) that takes **one job posting** and **one candidate profile** and returns an advisory recommendation with evidence. It runs on the user's machine, with no accounts or storage `[D007]`.

## 3. Outcomes `[D001] [D004] [D010]`

| Outcome | Meaning | The user's next step |
|---------|---------|----------------------|
| **APPLY** | Passes every hard constraint, fits strongly, and is realistically attainable | Tailor and apply |
| **EXPLORE** | Promising, but a hard constraint is unknown or an important question is open | Answer the questions, then re-evaluate |
| **SKIP** | Breaks a hard constraint, or the fit is poor | Move on |

SKIP is directional: it means *I'm passing on this*, not *they'd reject me*. There is no INCONCLUSIVE outcome. Thin information produces EXPLORE with questions.

## 4. Inputs

1. **Job posting**: pasted text.
2. **Candidate profile**: a YAML file containing:
   - `facts`: numbered, verifiable statements about experience (`F01: Led product for ... with adoption 49% → 83%`). Every claim the tool makes about the candidate must cite one of these IDs `[D006]`.
   - `constraints`: location, remote eligibility, maximum office days, compensation floor `[D009]`.
   - `direction`: target role types and roles to avoid.
   - `avoid_requirements`: kinds of work the candidate won't take on (e.g. production ML engineering).
   - `do_not_claim`: things the tool must never say the candidate has (honesty guardrails).

## 5. Evaluation dimensions `[D002]`

### 5.1 Dimensions
- **Career fit (1–10):** does this role move the candidate toward their stated direction?
- **Attainability (1–10):** given the stated requirements, how likely is a screen? Kept separate from fit: a 10/10-fit role can be a 3/10 to attain.
- **Feasibility (1–10):** can the candidate do and sustain this job? Covers location, office days, compensation, technical depth and on-call load.

### 5.2 Requirements `[D003]`
Each stated requirement in the posting is classified as:
- **MET**: a profile fact shows it (cite the fact ID).
- **MISS**: the profile shows the candidate doesn't have it, or the posting requires it and nothing in the profile comes close.
- **UNKNOWN**: the posting is ambiguous ("technical depth"), or the profile is silent on something the candidate could easily answer.

Coverage is reported as `met / stated` for must-have requirements.

### 5.3 Evidence `[D006]`
- Every posting-side claim includes a **verbatim quote** from the posting.
- Every candidate-side claim cites a **profile fact ID**.
- A claim with neither is invalid and fails the evals (§11).

## 6. Hard-constraint gates `[D005] [D009]`

Rules run on facts extracted from the posting. Each gate returns `pass`, `fail`, or `unknown`.

| Gate | `fail` when | `unknown` when |
|------|-------------|----------------|
| Location | Role is onsite or hybrid and the candidate's location isn't eligible, or remote but limited to countries that exclude the candidate | The posting doesn't state where the role can be done |
| Office days | Required office days exceed the profile maximum | Hybrid with no number stated |
| Compensation | The posted band's **maximum** is below the profile floor | No band posted (does not cap the outcome) |
| Avoided work | A **must-have** requirement matches `avoid_requirements` | (not applicable) |

**Allowed outcomes:**
- Any `fail` on Location or Office days → `{SKIP}`
- Any `fail` on Compensation or Avoided work → `{EXPLORE, SKIP}`
- Any `unknown` on Location or Office days → `{EXPLORE, SKIP}`
- Otherwise → `{APPLY, EXPLORE, SKIP}`

The model then chooses inside the allowed set (§7). If it returns an outcome outside the set, the system overrides it with the nearest allowed outcome, records the override, and the evals count it as a failure.

## 7. Decision guidance for the model

### 7.1 Within the allowed set
- **APPLY:** career fit ≥ 7, attainability ≥ 5, and no MISS on a must-have that is central to the role.
- **SKIP:** career fit ≤ 4, or the role matches a pattern the candidate avoids (accountability without decision rights, mainly delivery or backlog administration, off-direction).
- **EXPLORE:** everything else, especially when fit is high but an open question decides it.

These are guidance, not formulas. The model must explain any departure in its rationale.

### 7.2 Rationale
Three to five sentences. Name the single biggest reason for the outcome and the single biggest risk.

### 7.3 Clarification list `[D008]`
For EXPLORE, list the questions that would change the outcome, split into:
- **Candidate-side**: the user can answer now ("Have you owned pricing inputs?").
- **Role-side**: needs outside investigation ("Is the role open to Nova Scotia?").

## 8. Output

```json
{
  "recommendation": "APPLY | EXPLORE | SKIP",
  "allowed_outcomes": ["..."],
  "gates": {"location": {"status": "pass", "quote": "..."}, "...": {}},
  "scores": {"career_fit": 8, "attainability": 6, "feasibility": 9},
  "requirements": [{"text": "...", "must_have": true, "status": "MET", "quote": "...", "fact_ids": ["F03"]}],
  "coverage": "5/7",
  "rationale": "...",
  "biggest_reason": "...",
  "biggest_risk": "...",
  "questions": {"candidate_side": ["..."], "role_side": ["..."]},
  "overridden": false
}
```

## 9. Surface `[D007]`
- `joe serve` opens a local page: paste the posting, choose a profile file, press **Evaluate**.
- For EXPLORE, the page shows the two question buckets with an answer box each and a **Re-evaluate** button `[D008]`.
- `joe evaluate posting.txt --profile profile.yaml` prints the same JSON.


## 10. Non-goals
- Applying, tailoring or writing cover letters.
- Scraping job boards.
- Predicting hiring outcomes. The tool reflects the candidate's own criteria.
- Storing history.

## 11. Acceptance criteria
- **AC1:** Output is always one of the three outcomes and validates against the schema in §8.
- **AC2:** The recommendation is always inside `allowed_outcomes`, or `overridden` is true.
- **AC3:** Every posting quote appears verbatim in the posting (after whitespace normalisation).
- **AC4:** Every cited fact ID exists in the profile.
- **AC5:** No output claims anything listed in `do_not_claim`.
- **AC6:** Every EXPLORE has at least one question.
- **AC7:** On the labeled eval set, agreement with the candidate's own decisions is reported, along with the two costly errors: false SKIP on a role she applied to, and false APPLY on a role she skipped.

## 12. Worked example (abridged)

*Posting:* "Senior PM, AI Platform. Remote (US or Canada). 6+ years PM. Experience with LLM evaluation. Band CAD 190–240K."
*Profile:* Halifax; remote only; floor C$200K; F07 "Built an offline test set of 300 labeled support tickets and ran it before every prompt change."

- Gates: location `pass` ("Remote (US or Canada)"); office `pass`; comp `pass` (max 240K ≥ 200K). Allowed: all three.
- Requirements: LLM evaluation → MET (F07); 6+ years PM → UNKNOWN or MISS depending on how PM years are counted. This is a candidate-side question.
- Outcome: **APPLY**, or EXPLORE if PM tenure is a central must-have.

## 13. Open questions
- Should attainability use the candidate's own history (screens vs. rejections) once there is enough data?
- Should "patterns to avoid" become a gate once the evals show the model applies them reliably?
