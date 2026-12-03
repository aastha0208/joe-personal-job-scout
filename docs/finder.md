# Job finder: discovery layer

The finder checks target companies' job boards, keeps what's new and relevant, and hands only those postings to the evaluator. **The finder finds; JOE decides.** They stay separate so each one can be measured on its own.

```
companies ──► job board APIs ──┐
job-alert emails ──► parse ──► find on company's own board ──┤
                                     (else: "paste JD")       ▼
                                                    normalise ──► prefilter ──► dedupe (SQLite) ──► JOE ──► digest
 (config)    Greenhouse/Lever/              title + rough    new / changed /     APPLY/      HTML page,
             Ashby/Workday                   location         seen / closed       EXPLORE/    newest first
                                                                                  SKIP
                                                     your call ◄── joe decide ◄──┘
                                                         │
                                                         └──► joe export-labels ──► new eval cases
```

## Decisions

| ID | Decision | Why |
|----|----------|-----|
| D011 | Use only the public job-board APIs that companies' own career pages call. No LinkedIn/Indeed scraping, no logins | Stable JSON, no blocking, within each board's intended use. Covers most of the target list. |
| D012 | A cheap, lenient prefilter runs before JOE | Model calls cost money and time. The prefilter only drops what's clearly irrelevant; JOE's gates make the real call. |
| D013 | Remember every job by `source:company:id` with a content hash | Each run surfaces only new or changed roles. Closed roles are marked, not deleted. |
| D014 | A cap on evaluations per run (default 25) | Predictable cost. New roles over the cap stay unevaluated with an Evaluate button (D020). |
| D015 | Your decisions on surfaced jobs become eval cases | Closes the loop: the eval set grows with real, recent postings labeled by you. |
| D016 | Job-alert emails are a source | Covers custom career portals (banks, consultancies) with no public feed, without scraping them. Each alert job is looked up on the company's own board to get the full posting; if there isn't one, the digest asks you to paste it rather than evaluating on a title alone. |
| D017 | Read alert emails through the Gmail API with the **`gmail.readonly`** scope, not an app password | An app password is quicker to set up but unlocks the whole mailbox, including sending. The read-only scope is enforced by Google, not just by this code, so the tool can't send, delete or change anything even if it has a bug. Least privilege is worth a 15-minute one-time setup. A folder of saved emails works as a no-account alternative for demos and tests. |

## How each board is read

| Board | Endpoint | Notes |
|-------|----------|-------|
| Greenhouse | `boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true` | Description is HTML-escaped; it gets unescaped to text |
| Lever | `api.lever.co/v0/postings/{slug}?mode=json` | EU-hosted boards use `api.eu.lever.co` (`ats: lever-eu`) |
| Ashby | `api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true` | Includes the pay band when published |
| Workday | `POST {tenant}.{wdN}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs` | The JSON endpoint the Workday career page itself uses. Searched by keyword. **Experimental** |
| SmartRecruiters | `api.smartrecruiters.com/v1/companies/{slug}/postings` | List + one call per posting for the description |
| Recruitee | `{slug}.recruitee.com/api/offers/` | |
| Workable | `apply.workable.com/api/v1/widget/accounts/{slug}?details=true` | **Experimental** |
| LinkedIn job alerts | Gmail API, read-only scope, `from:jobalerts-noreply@linkedin.com`; or a folder of saved emails | Title, company, location and job ID only; the posting comes from the company's board when possible |

Not supported, because they have no public feed: iCIMS, SuccessFactors, Oracle/Taleo, Eightfold, Avature, Jobvite. For these, set up LinkedIn job alerts.

`joe detect <slug> ...` probes Greenhouse, Ashby, Lever and SmartRecruiters. `joe detect <link>` recognises the system from a careers-page or job link instead.

## How the finder is evaluated

| What | Metric | Where |
|------|--------|-------|
| Title filter | **Recall** on every role title I tracked in my 2026 search. A dropped title is a role I would never have seen. | `python -m evals.filter_recall` |
| Board adapters | Each adapter is tested on a fixture shaped like the real API response | `tests/test_finder.py` |
| Dedupe | A rerun with nothing new makes **zero** model calls | `tests/test_finder.py` |
| End to end | The decisions I record on surfaced jobs feed the evaluator's eval set | `joe decide` → `joe export-labels` |

**First filter result:** my first title patterns kept only 48 of the 60 named roles I'd tracked. They missed title variants such as "Head of AI Enablement" and "Senior Manager, Product Management". After widening the patterns: **59 of 60 (98%)**. The one dropped role, "Digital Project Manager", is deliberately out of scope.

## Limits
- Only companies listed in the config are checked. This is a watchlist, not a search engine.
- Workday support is experimental, and some Workday sites block automated requests.
- Location prefiltering is keyword-based and deliberately lenient; JOE's location gate is the real check.
