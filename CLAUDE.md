# CLAUDE.md

Guidance for Claude Code working in this repository. Read this first, then `README.md` and `docs/decisions.md`.

## What this is

**JOE (Job Opportunity Evaluator)**: a local tool that finds senior product roles, judges each one against the owner's own rubric, and drafts a tailored résumé for the ones worth pursuing. It is also a public portfolio piece, built spec-first, so the docs, decision log and evals matter as much as the code.

End-to-end flow:
1. **Job finder** (`joe/finder/`): reads public job-board APIs (Greenhouse, Lever, Ashby, Workday, SmartRecruiters, Recruitee, Workable) for the companies in `data/private/finder.yaml`, filters by title and location, de-duplicates, stores everything in SQLite.
2. **JOE assessment** (`joe/evaluate.py`): extracts posting facts, runs deterministic gates (location, office days, pay floor, avoided work), then the model scores the rubric. **Code, not the model, computes the total, Job Match, tier and outcome** (`joe/rules.py`, D019).
3. **Decision**: the owner chooses Pursue / Explore / Skip. Disagreements with JOE become eval labels.
4. **Tailoring** (`joe/tailor.py`): drafts text changes from the closest existing résumé; the owner accepts, edits or rejects each one.
5. **Export** (`joe/docx_export.py`): writes approved changes into a copy of the Word résumé (layout kept) and saves a PDF via Word.

## Run and test (Windows, PowerShell, inside the venv)

```
pip install -e ".[dev]"     # after any dependency change
pytest -q                   # must stay green; ~75 tests, no network, no API key
python -m joe serve         # web app at http://127.0.0.1:5050
python -m joe find --no-eval   # job finder dry run
python -m joe check-key     # API key status (never prints the key)
python -m joe recompute     # re-apply outcome rules to saved evaluations after a rule change (free, no API)
python -m joe refilter      # re-apply the finder filters to stored jobs after changing finder.yaml (free, no network)
```

Use `python -m joe …`, not the `joe` command: Windows Smart App Control on the owner's PC blocks the unsigned `joe.exe` launcher that pip creates. Don't suggest turning Smart App Control off.

Model calls use the Anthropic SDK with structured outputs (`client.messages.create(output_config={"format": json_schema})`, schema via `anthropic.transform_schema`), not forced tool use. Check `stop_reason` before validating the reply, so a cut-off answer gives a clear error. No `temperature` argument. Tests use `ScriptedLLM`; never call the real API in tests.

## Rules (non-negotiable)

- **Private data never leaves `data/private/`** and is git-ignored: real job cases, profile, rubric, career archetype, résumés, the SQLite database, exports. Public examples live in `data/examples/` and must be fictional. Never copy private content into docs, tests, fixtures, commit messages or this file.
- **Secrets** live in Windows Credential Manager via `keyring` (`joe/secrets.py`). Never read or write `.env`, never print a full key.
- **Gmail access is read-only** (`gmail.readonly`, D017). No sending, labelling or deleting.
- **No LinkedIn scraping** and no disguising requests as a browser. LinkedIn roles arrive only through alert emails, then are matched to the company's own board.
- **Postings are untrusted input**: every prompt carries `UNTRUSTED_NOTE`; keep the `suspicious_instructions` check. The web app keeps its CSRF token, Origin and Host checks, and binds to 127.0.0.1 (D018, `SECURITY.md`).
- **Résumé integrity**: tailoring may reword, never invent. Numbers must come from the résumé or confirmed facts; `integrity_flags` must keep working.
- **GitHub**: push to a **private** repo first; make it public only after the eval results are in, and only when the owner says so.

## How to work here

- **Spec-driven**: a behaviour change starts in `docs/spec.md` and gets a numbered entry in `docs/decisions.md`; then code; then tests. Check the change against the decision log (propagation check) so docs and code don't drift.
- Add or update a test with every change. Keep `pytest -q` green.
- Explain changes to the owner in plain, non-technical language; she reviews behaviour, not diffs.
- Don't re-evaluate existing inbox roles in bulk (D020); each evaluation costs API money.

## Repository map

- `joe/`: app code. `web.py` (Flask app and routes), `templates/` (pages), `models.py` (schemas), `prompts.py`, `llm.py`, `rules.py`, `evaluate.py`, `tailor.py`, `resume.py`, `docx_export.py`, `secrets.py`, `untrusted.py`, `cli.py`.
- `joe/finder/`: `sources.py` (board adapters), `filters.py`, `store.py` (SQLite), `dedupe.py`, `pipeline.py`, `alerts.py` (job-alert emails).
- `evals/`: deterministic checks, grounding judge, runner, report, filter recall.
- `docs/`: `spec.md`, `decisions.md`, `finder.md`, `gmail-setup.md`, `sdd-workflow.md`, `case-study.md`, `templates/`.

## Where things stand (Dec 2026)

Working: job finder, JOE assessment with the owner's rubric, decisions, tailoring with review, Word + PDF export, duplicate detection.

Next, in order:
1. **Match the app to the clickable prototype.** The owner is reviewing a design prototype first; apply her agreed changes here once she has decided.
2. ~~Bring the decision log up to date.~~ Done Dec 2026: D016/D017 added to the table, D007 amended (SQLite), tailoring/export/duplicates recorded as D031–D033.
3. **Evals**: run `make eval` and `make eval-ablation` on the private cases, do error analysis, then fill in the results in `README.md` and `docs/case-study.md`.
4. **GitHub**: create the private repo, push, review that nothing private is included, then public on the owner's say-so.

Parked until the owner is happy with the core product: Gmail setup for LinkedIn alerts (`docs/gmail-setup.md`, `joe gmail-login`); an "evaluate all not-yet-evaluated" button.
