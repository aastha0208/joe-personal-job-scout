# Meet JOE, your personal job scout

![Status: in progress](https://img.shields.io/badge/status-in%20progress-orange)

> **Status: work in progress.** JOE is a working tool I use in my own job search and still build on. The eval results and the case study are being finished: see [`docs/case-study.md`](docs/case-study.md) for the plan and [`docs/decisions.md`](docs/decisions.md) for every decision so far.

*Worth applying? JOE checks, so you don't have to. It judges every role against what you care about, not a generic match score.*

**JOE (Job Opportunity Evaluator) is a spec-driven, eval-backed AI tool for one decision I make every week: is this job worth a tailored application?**

A **job finder** checks my target companies' job boards, and my LinkedIn job-alert emails, for new roles. The **evaluator (JOE)** decides which ones deserve my time. My own decisions on what it surfaces become new eval cases. For each posting, JOE returns **Pursue / Explore / Skip**, with evidence for every claim, the hard constraints it checked, and the questions that would change the answer.

I built it as the PM, writing the spec before any code. Then I measured it against my own decisions from a real job search, looked at where it breaks, and wrote the evals that catch those failures.

```
target companies + job-alert emails ──► job finder (Greenhouse / Lever / Ashby / Workday / SmartRecruiters / …) ──► new, relevant postings ──► digest
                                                                                     │
                                                                                     ▼
posting ──► extract facts (LLM, verbatim quotes) ──► hard-constraint rules ──► allowed outcomes
                                                                                    │
profile ──────────────────────────────────────────► assess fit (LLM, inside allowed set)
                                                                                    │
                                     enforce + evidence ◄────────────────────────────┘
                                             │
                                             ▼
                        APPLY / EXPLORE / SKIP + gates + requirements + questions
```

## Quickstart: try it locally

You need Python 3.11+ and an [Anthropic API key](https://console.anthropic.com/). Commands are for Windows PowerShell; on macOS/Linux use `source .venv/bin/activate` and `cp` instead of `Copy-Item`.

1. **Get the code**
   ```powershell
   git clone https://github.com/aastha0208/joe-personal-job-scout.git
   cd joe-personal-job-scout
   python -m venv .venv
   .venv\Scripts\Activate.ps1
   ```
2. **Install JOE and its dependencies** (first time only, or after a dependency change)
   ```powershell
   pip install -e ".[dev]"
   ```
3. **Store your API key** (saved in the OS credential store, never in a file)
   ```powershell
   python -m joe set-key
   python -m joe check-key
   ```
4. **Create your profile** from the fictional example. Everything in `data/private/` stays on your machine and is git-ignored.
   ```powershell
   New-Item -ItemType Directory -Force data\private\resumes
   Copy-Item data\profile.example.yaml data\private\profile.yaml
   ```
   Edit `data/private/profile.yaml` to describe yourself, and drop your résumés (`.docx`, `.md`, `.txt`) into `data/private/resumes/` if you want tailoring.
5. **Start the app** and open http://127.0.0.1:5050
   ```powershell
   python -m joe serve
   ```
   Click **Add a job**, paste a posting, and JOE returns Pursue / Explore / Skip with its reasons.
6. **Optional: find jobs automatically.** List your target companies, then run the finder.
   ```powershell
   Copy-Item data\finder.example.yaml data\private\finder.yaml
   python -m joe find
   ```

   **Optional Gmail alerts.** If you use Gmail for LinkedIn job alerts, follow the [Gmail setup guide](docs/gmail-setup.md). If the finder reports that Gmail sign-in is missing or expired, run `python -m joe gmail-login` and then rerun the finder. For company boards only, set `alerts.enabled` to `false` in `data/private/finder.yaml`.

   **Why some alerts need a job description.** JOE uses LinkedIn alerts to discover roles and fetches full descriptions from supported employer boards. If it can't retrieve a description there, open the posting and paste the description into JOE. LinkedIn restricts automated copying from its site. [LinkedIn’s policy on automated activity](https://www.linkedin.com/help/linkedin/answer/a1341543)

No API key yet? `pytest -q` runs the whole test suite offline.

Tip: `python -m joe …` and `joe …` do the same thing; use the first if your system blocks the `joe` launcher.

## The end-to-end flow

Everything runs in one local web app (`joe serve`):

| Step | What happens | Who decides |
|------|--------------|-------------|
| **Find** | The job finder checks followed companies' job boards (no AI) and keeps roles that match the title and location filters. Or paste a posting into **Add a job**. | Filters |
| **Evaluate** | AI reads the posting and scores it on the candidate's own rubric (11 expectations rated 1, 0.5, 0, or Unknown, plus attainability, direction, and dealbreakers). **Code** runs the hard checks and turns the scores into a tier and Pursue / Explore / Skip. JOE lists what it couldn't tell; answers are remembered. | AI scores, code decides |
| **Decide** | You confirm or override JOE's call, with a note. Disagreements become eval labels. | **You** |
| **Tailor** | The starting résumé that covers the most requirements is suggested; AI drafts changes using your tailoring rules. | AI drafts |
| **Review** | Now and editable Proposed text side by side. Save JOE's wording or edit it first. Code flags invented numbers and anything on your do-not-claim list. | **You** |
| **Export and apply** | Download a copy of your Word résumé with approved changes and its layout intact. Make your final edits in Word, then submit your reviewed résumé on the company’s site. | **You** |

Which steps use AI, what each sends, and what it costs: [`docs/architecture.md`](docs/architecture.md).

Nothing is sent or submitted on your behalf. The two human checkpoints (decide, review) are deliberate.

**Security and privacy:** keys are stored in the OS credential store, never in files; Gmail access is read-only; job postings are treated as untrusted input (prompt injection); the local app is protected against other websites. See [`SECURITY.md`](SECURITY.md).

## Why it's built this way

| Decision | Why |
|----------|-----|
| **The model scores; code decides** ([D005](docs/decisions.md), [D019](docs/decisions.md)) | A model left alone can recommend APPLY for a role that breaks a hard constraint, and it's hard to audit why. Rules check location, office days and pay; the model only scores what needs judgement, and code turns those scores into the verdict. The ablation run measures whether the rules pay off. |
| **MISS ≠ UNKNOWN** ([D003](docs/decisions.md)) | "The posting doesn't say" shouldn't count as "you don't qualify." Unknowns produce questions instead of penalties, split into ones the candidate can answer and ones that need investigating. |
| **Every claim needs evidence** ([D006](docs/decisions.md)) | Posting claims need a verbatim quote and candidate claims need a profile fact ID. Both can be checked in code, so this is enforced, not just hoped for. |
| **Career fit ≠ attainability** | A role can fit perfectly and still be a 3/10 to attain. Combining them into one score hid the most useful signal. |
| **EXPLORE has a clarification loop** ([D008](docs/decisions.md)) | Questions are split into ones I can answer now and ones that need investigating. Answer them and re-evaluate. |

## How I know whether it works

Full details in [`evals/README.md`](evals/README.md).

- **Dataset:** 18 real postings from my 2026 search, each labeled with my own decision. The postings stay private. Only anonymous IDs and aggregate results are published.
- **Costly errors, not just accuracy:** the dataset leans toward APPLY, so accuracy flatters a tool that over-applies. The report counts the two mistakes that actually cost me: **missed opportunities** (I applied, tool says SKIP) and **wasted effort** (I skipped, tool says APPLY).
- **Code checks for every checkable acceptance criterion:** quotes are verbatim, cited facts exist, no forbidden claims, EXPLORE has questions, scores match the outcome.
- **One LLM judge for one failure mode:** claims about my experience that the cited fact doesn't support. I validate it against my own hand labels (TPR/TNR) before trusting it.
- **Ablation:** the same cases with the rules switched off, to check whether the hybrid design earns its complexity.
- **Finder recall:** the title filter keeps 59 of the 60 roles I actually tracked in my 2026 search. The first version kept 48. See [`docs/finder.md`](docs/finder.md).
- **Leakage test:** the dataset came from cards that mixed posting text with my own scores. A test fails if any of my notes leak into what the model sees. It caught a real leak while I was building the dataset.

### Results

<!-- TODO(after eval run): headline numbers + top failure categories -->
See [`evals/results/report.md`](evals/results/report.md) and the write-up in [`docs/case-study.md`](docs/case-study.md).

## All commands

New here? Start with the [Quickstart](#quickstart-try-it-locally).

```bash
pip install -e ".[dev]"
joe set-key                     # stores your Anthropic API key in the OS credential store (never in a file)
cp data/profile.example.yaml data/private/profile.yaml   # then make it yours

mkdir data/private/resumes      # put your résumés (.docx, .md, .txt) here
joe serve                       # the whole flow at http://127.0.0.1:5050
joe evaluate posting.txt        # JSON to stdout

cp data/finder.example.yaml data/private/finder.yaml     # your target companies
joe detect gitlab okta figma    # which job board each company uses (or paste a job link)
joe find                        # new roles -> JOE -> digest opens in your browser
joe decide <key> APPLY "why"    # record your call on a role from the digest
joe export-labels               # your calls become new eval cases

make test                       # unit tests, no API key needed
make eval-examples              # evals on the fictional cases
make eval && make eval-ablation && make report   # evals on your own labeled cases
```

## Repository map

| Path | What's there |
|------|--------------|
| [`docs/spec.md`](docs/spec.md) | The product spec, describing the product as built |
| [`docs/architecture.md`](docs/architecture.md) | Components, the AI steps (what each sends, model, cost), where data lives |
| [`docs/spec-v1.md`](docs/spec-v1.md) | The original V1 spec, written before any code (archived) |
| [`docs/decisions.md`](docs/decisions.md) | Decision log, including propagation gaps found and fixed |
| [`docs/sdd-workflow.md`](docs/sdd-workflow.md) | The reusable spec-driven workflow and its review prompts |
| [`docs/case-study.md`](docs/case-study.md) | What I learned: the failures, the fixes, what I'd do next |
| [`SECURITY.md`](SECURITY.md) | Threat model: secrets, personal data, Gmail scope, prompt injection, local web app |
| [`docs/finder.md`](docs/finder.md) | Job finder design, decisions and how it's evaluated |
| `joe/` | The tool: extraction, rules, assessment, web app |
| `joe/finder/` | Job finder: board adapters, prefilter, dedupe store, digest |
| `evals/` | Checks, judge, runner, report |
| `tests/` | Unit tests for rules, pipeline, checks and data leakage |

## Built with

Python, Pydantic, Flask, the Claude API, and Claude Code as the coding agent. I wrote the spec, decisions, labels and error analysis; Claude Code implemented against the spec.

— **Aastha Singh** · Product leader focused on AI evaluation and trust · Halifax, Canada
