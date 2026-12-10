# Architecture

How JOE is put together: components, where AI is used, what it costs, where data lives. Behaviour rules are in [`spec.md`](spec.md); the reasons in [`decisions.md`](decisions.md).

## Components

| Part | Code | AI? |
|---|---|---|
| Job finder: fetch boards, filter, de-duplicate, store | `joe/finder/` | No |
| Read the posting | `joe/evaluate.py`, `joe/prompts.py` | **Yes** (step 1) |
| Hard checks: location, office days, pay, avoided work | `joe/rules.py` | No |
| Score against the rubric | `joe/evaluate.py`, `joe/prompts.py` | **Yes** (step 2) |
| Job Match, tier, caps, "no Skip on unknowns", final outcome | `joe/rules.py` | No |
| Drop repeat questions, cap at 5 | `joe/evaluate.py` | No |
| Rank starting résumés | `joe/resume.py` | No |
| Tailor the résumé | `joe/tailor.py` | **Yes** (step 3) |
| Integrity checks on tailoring | `joe/resume.py` | No |
| Word export | `joe/docx_export.py` | No |
| Optional cover letter | `joe/cover_letter.py` | Drafting only |
| Web app, Apply step | `joe/web.py`, `joe/templates/` | No |
| Model calls, cache | `joe/llm.py` | – |
| Grounding judge (evals only) | `evals/judge.py` | **Yes** (step 4) |

## AI steps

All calls use the Anthropic Messages API with structured outputs (`output_config` json_schema); the answer must match a fixed schema, and JOE checks the stop reason before reading it, so a cut-off answer shows a clear error instead of a JSON one. Model: **`claude-sonnet-5-5`** for every step ($2 / $10 per million input / output tokens). Override for a whole session with the `JOE_MODEL` environment variable; evals take `--model`.

| # | Step | Triggered by | Sent to the model | Returned | Then code | Cost |
|---|---|---|---|---|---|---|
| 1 | **Read the posting** | Evaluate with JOE; Add a job; Re-evaluate with my answers | Posting; the owner's company answers for this job (if any) | Facts with verbatim quotes: arrangement, locations, office days, pay band, requirements | Runs the hard checks | 1–3¢ |
| 2 | **Score** | Same as step 1, right after it | Rubric; career archetype; profile (facts, constraints, direction, saved answers); step 1's facts; hard-check results; do-not-claim list; company answers | 11 expectation scores with evidence; attainability, depth, direction, archetype; dealbreakers; red flags; requirements MET/MISS/UNKNOWN; questions; Why and Risk | Computes Job Match, tier, caps, outcome; drops repeat questions | 8–17¢ |
| 3 | **Tailor** | Draft tailored changes / Re-tailor | Tailoring rules; posting; starting résumé text; profile facts and saved answers; do-not-claim list; JOE's verdict summary | Proposed changes, each tied to a posting line; coverage; questions | Flags invented numbers and do-not-claim items; owner saves the proposed wording or edits it first | 10–25¢ |
| 4 | **Grounding judge** | `make eval` only | One evaluation's requirements and reasoning; profile facts | Pass/fail on whether claims are supported | Report | 1–2¢ |

The model also "thinks" before answering; that is billed as output and is why costs are ranges. **Run job finder uses no AI.**

Typical: one job from evaluation to a tailored résumé ≈ 25–50¢. An active month (60 evaluations, 15 tailorings) ≈ $12–22.

**Safeguards:** postings are untrusted, and every prompt says to ignore instructions inside them; pages warn about suspicious text (`joe/untrusted.py`). Code, not the model, decides the outcome. Tests use a scripted model and never call the API.

## Data

| What | Where | Leaves the machine? |
|---|---|---|
| Profile, rubric, archetype, tailoring rules, finder settings | `data/private/*.yaml`, `*.md` | Rubric, archetype, profile and rules go to the Anthropic API in steps 2–3 |
| Saved answers about the candidate | `data/private/answers.yaml` | Sent in steps 2–3 |
| Résumés | `data/private/resumes/` | The selected one's text, in step 3 |
| Jobs, evaluations, decisions, company answers, tailoring, cover letters, follows, fetched details | `data/private/jobs.sqlite` | Postings and company answers in steps 1–2. Base cover-letter text is sent only when drafting a cover letter |
| Tailored Word résumé, posting, assessment | `data/private/applications/` | No |
| Backups | `data/private/backups/` | No |
| Model answers cache (keyed by model + prompt) | `%LOCALAPPDATA%\job-opportunity-evaluator\llm-cache` | No |
| Eval traces and results (private cases) | `evals/traces/private-*`, `evals/results/private-*`, `evals/review/private-*` | No |
| API key | Windows Credential Manager | Only to Anthropic |

Everything under `data/private/` and the private eval files is git-ignored.

**Network calls:** public job-board APIs (Greenhouse, Lever, Ashby, Workday, SmartRecruiters, Recruitee, Workable), reading the public job list only; Gmail read-only, for LinkedIn alerts (not yet set up); the Anthropic API (steps 1–4). The web app listens on 127.0.0.1 only.
