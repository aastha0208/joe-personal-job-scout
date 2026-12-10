# JOE: Product Spec (as built, Dec 2026)

> Spec-driven: behaviour changes start here, get a numbered entry in [`decisions.md`](decisions.md) (cited as `[Dxxx]`), then code, then tests. This version describes the product **as built** on 2026-12-02. It replaces the original V1 spec (kept in [`spec-v1.md`](spec-v1.md)), whose design (three model-scored dimensions, the model choosing the outcome) was superseded by D019.

## 1. Problem

A senior candidate looking at dozens of postings a week makes the same judgement over and over: *is this worth a tailored application?* Doing it carefully takes 30–60 minutes per role: read the posting, check hard constraints, map requirements to evidence, judge whether it's a real step forward or a trap. Doing it quickly produces two expensive errors:

- **False Pursue:** hours spent tailoring for a role that breaks a hard constraint or was never attainable.
- **False Skip:** a strong-fit role dismissed because the posting was vague or used unfamiliar wording.

## 2. Product

A local web app (`joe serve`, http://127.0.0.1:5050) and a command-line tool that:

1. **finds** senior product roles on the public job boards of companies the user follows (§9),
2. **judges** each one against the user's own rubric and hard constraints, with evidence (§4–§7),
3. **asks** what it couldn't tell, and remembers the answers (§8),
4. **tailors** a résumé the user reviews change by change, exports it as Word for final manual review (§10),
5. **hands over** to the company's own site to apply (§11).

It runs on the user's machine `[D007]`: no hosting and no accounts. Jobs, verdicts, decisions, answers and tailoring are kept in local files under `data/private/` (git-ignored). Nothing leaves the machine except calls to the model.

The top-right header offers a Light/Dark toggle across the web app. It shows a sun in dark mode and a moon in light mode, indicating the theme it will switch to. Dark is the default, and the browser remembers the selected theme. `[D055]` `[D056]` `[D057]`

## 3. Outcomes `[D001] [D004] [D010]`

| Outcome (shown as) | Stored as | Meaning | Next step |
|---|---|---|---|
| **Pursue** | `APPLY` | Passes every hard check, fits strongly, realistically attainable | Tailor and apply |
| **Explore** | `EXPLORE` | Promising, but something unknown or open decides it | Answer the questions, re-evaluate |
| **Skip** | `SKIP` | Breaks a hard check, or the fit is poor on what's known | Move on |

Skip is directional: *I'm passing on this*, not *they'd reject me*. There is no "inconclusive" outcome: thin information produces Explore with questions. The user always sees Pursue / Explore / Skip `[D021]`.

## 4. Inputs

1. **Job posting:** found by the finder, or pasted into **Add a job**. Postings are **untrusted input** `[D018]`: every prompt carries an instruction to ignore text aimed at an AI, and the job page warns when a posting contains such text.
2. **Profile** (`data/private/profile.yaml`), written by hand:
   - `facts`: numbered, verifiable statements (`F01`, `F02` …). Claims about the candidate must cite one `[D006]`.
   - `constraints`: home location, eligible regions, remote required, maximum office days, pay floor and currency `[D009]`.
   - `direction`: target role types and patterns to avoid.
   - `avoid_requirements`: kinds of work she won't take on.
   - `do_not_claim`: things never to say she has.
3. **Rubric and career archetype** (`data/private/evaluation-rubric.md`, `career-archetype.md`): the user's own way of judging a role `[D019]`.
4. **Saved answers about the candidate** (`data/private/answers.yaml`, IDs C01, C02 …): confirmed facts from answering JOE's questions, used in every later evaluation and in tailoring `[D023]`.
5. **Answers about a specific role**, saved with that job: what the user found out from the company `[D025]`.

## 5. Step 1: reading the posting

The model extracts facts from the posting (and from the user's company answers, if any): work arrangement, eligible locations, office days, pay band, and every requirement (must-have or preferred). Every fact carries a **verbatim quote** `[D006]`. If the posting doesn't say something, the value stays empty: location, office days and pay are never inferred.

## 6. Step 2: hard checks (code) `[D005] [D009]`

Code, not the model, runs four checks on the extracted facts. Each returns `pass`, `fail` or `unknown`.

| Check | `pass` | `fail` | `unknown` |
|---|---|---|---|
| **Location** | Remote and open to an eligible region; or the location names the candidate's home city or province (e.g. "Based out of Halifax"); or onsite/hybrid near home | Onsite/hybrid elsewhere; remote limited to regions that exclude the candidate; limited to other provinces | No location stated; remote with no regions stated; onsite/hybrid with no office location |
| **Office days** | Remote; or stated days ≤ the maximum | Required days (onsite = 5) exceed the applicable maximum | Arrangement not stated; hybrid with no number; office location needed to apply the home-city allowance |
| **Pay** | Band maximum ≥ floor (USD converted at 1.35) | Band maximum < floor | No band posted; a currency that can't be compared |
| **Avoided work** | No must-have matches `avoid_requirements` | A **must-have** matches it | (never) |

A profile can set a separate maximum for hybrid roles explicitly located in the home city. Other roles use the general maximum. Use the upper end of a stated range of required office days. `[D045]`

**What the checks allow:**

| Result | Allowed outcomes |
|---|---|
| Location or office days **fail** | Skip only |
| Pay or avoided work **fail**, or location or office days **unknown** | Explore or Skip (no Pursue) |
| Otherwise (pay unknown doesn't limit) | Pursue, Explore or Skip |

If the scoring (§7) implies an outcome the checks don't allow, it steps toward caution (Pursue → Explore → Skip) and the job page says so ("your hard constraints only allow …").

## 7. Step 3: scoring and the verdict `[D019] [D026]`

The model scores the role against the user's rubric; **code** turns the scores into the verdict.

The scoring pass reads the full posting as evidence for all 11 expectations, alongside the extracted facts, profile, hard checks, and any confirmed company answers. This preserves responsibilities, ownership, and other context that may be missing from the extracted fields.

**What the model returns:** a rating for each of 11 expectations (meaningful mission; building and creating; strategic influence plus hands-on execution; AI and technology innovation; visible customer and business impact; cross-functional collaboration; real ownership and authority; healthy leadership and culture; career growth and positioning; remote flexibility and sustainability; learning velocity), each with evidence. Also: attainability (1–10), feasibility, technical depth and fit, career direction, archetype match, direction alignment, dealbreakers (central or minor), red flags, requirements, questions (§8), one biggest reason and one biggest risk.

**Requirements** `[D003]`: each is **MET** (cite a fact ID), **MISS** (the profile shows she doesn't have it), or **UNKNOWN** (the posting is ambiguous, or the profile is silent on something she could answer). Silence is never a MISS. Coverage = MET / must-haves.

**Expectation ratings:** 1 for fully meets, 0.5 for partly meets, 0 for falls short, and Unknown when evidence is missing or insufficient. Omitted expectations are Unknown. The model explains what supports each rating or what information is missing.

**Code computes:**

1. **Job Match** = the average of the 11 ratings scaled to 10. For this calculation, Unknown contributes a provisional 0.5. The total is out of 11. Saved assessments using the original 0–10 scores retain their scale and rules.
2. **Tier** from Job Match:

   | Job Match | Tier | Outcome |
   |---|---|---|
   | 8.0+ | Top priority | Pursue |
   | 7.5–7.9 | Apply | Pursue |
   | 6.5–7.4 | Selective stretch | Explore |
   | 5.5–6.4 | Low priority | Skip |
   | below 5.5 | Do not prioritize | Skip |

3. **Caps:** a **central dealbreaker** caps the tier at Low priority (Skip). **Attainability ≤ 4** caps it at Selective stretch (Explore).
4. **No Skip on unknowns alone** `[D026]`: code also computes a **best case**, with every Unknown expectation at **1** instead of the provisional 0.5 and the same caps applied. If the evidence says Skip but the best case reaches Selective stretch or better, the outcome becomes **Explore**, and the page explains: "On what's known so far this would be a Skip (Job Match 4.9/10), but N of the 11 things you care about are unknown. If they check out it goes up to X/10…".
5. **Hard checks** (§6) then limit the outcome.

A job stays Skip when the known facts say so: a failed location or office-days check, a central dealbreaker, or a best case that is still below 6.5.

Under **Show full assessment**, the owner can override any expectation rating or restore JOE's latest rating. An overridden row shows both ratings, and the assessment shows both totals. Job Match uses the owner's rating. Saving recalculates Job Match and the recommendation without a model call. Overrides persist when the same posting is re-evaluated. The owner can also override the evidence or limitation note independently of the rating. Clearing the note restores JOE's latest evidence. `[D047]` `[D048]`

## 8. Questions and answers `[D008] [D023] [D024] [D025] [D034]`

Saved answers suppress matching questions when showing an assessment, including older assessments and failed re-evaluations. `[D047]`
The save confirmation links directly to the local `answers.yaml` file for profile answers and to the saved job record for role answers stored in SQLite. The links are available after a failed evaluation too. `[D051]`

**Asked once** `[D034]`: on every outcome, JOE lists every question that could change the verdict in one go, most decisive first, **at most 5 per side**:

- **About you** (candidate-side): only facts about her experience or her preferences, answerable in a sentence ("Would you take a hybrid role in Halifax?"). Judgement calls ("can your 2 years count as 4+?") are JOE's to make and explain, never to ask.
- **About the role** (role-side): what only the employer can answer (location eligibility, pay band, decision rights, team).

**Answering** (on the job page, any outcome):

- Each question has an answer box. One button, **Re-evaluate with my answers**, saves them and re-runs JOE (one paid evaluation, two if company answers are new).
- **About you** answers are saved to the profile (`answers.yaml`) and count as confirmed facts in every later evaluation and in tailoring. Answering the same question again replaces the old answer.
- **About the role** answers are saved **with that job** and given to JOE next to the posting as facts the user confirmed with the company; they can settle the location, office-days and pay checks.
- Blank answers, and "not sure", "don't know", "n/a", "?" and the like, count as blank: the point stays unknown.
- On re-evaluation JOE may ask something new only if an answer opened it up. In code, a question that rewords one already answered (≥ 60% of its key words) is dropped, and each list is capped at 5.

## 9. Finding jobs `[D011]–[D017] [D020] [D021] [D027] [D033] [D036] [D040] [D041] [D042]`

- **Sources:** the public job-board APIs that companies' own careers pages use (Greenhouse, Lever, Ashby, Workday, SmartRecruiters, Recruitee, Workable) `[D011]`, and LinkedIn job-alert emails read through Gmail with the read-only scope `[D016] [D017]`. No scraping, no logins, no disguising requests as a browser.
- **LinkedIn alert descriptions** `[D016]`. JOE tries to match each eligible alert to a posting on a supported employer board for the full description. When the description is unavailable, the job page shows the posting link and asks the user to paste the description before assessment. The link opens in the user's browser. LinkedIn restricts automated copying from its site. [LinkedIn’s policy on automated activity](https://www.linkedin.com/help/linkedin/answer/a1341543)
- **Followed companies:** the ones in `data/private/finder.yaml`, minus any the user stopped following in the app, plus any she followed in the app from a job link `[D027]`.
- **Filtering:** a cheap title and location prefilter drops clear non-matches before anything else `[D012]`. Location rules `[D036] [D040]`: a listing with a Canada-wide or home-province option is kept; Canadian locations limited to other provinces (e.g. "Canada-Ontario", "Toronto, Ontario, Canada", and, since major Canadian cities count as their province, "Toronto, Canada" or "Toronto; Ottawa") are dropped; a US "City, ST" with no Canadian option is dropped even when remote; blocked regions (US-only, UK, EU…) are dropped; "remote" is kept only when it names no place, or only an allowed one (Canada, North America, Americas, anywhere/global), so "Spain (Remote)" and "Remote U.S." are dropped; no location at all is kept for JOE to judge. The filter is re-applied to stored jobs on every finder run, never hiding a job the user has decided on, is tailoring or applied to.
- **Saving finder results** `[D041]`: only matches are inserted as new rows, from either company boards or alerts. Existing rows still track posting changes and filter status. A rejected role without a saved row must be fetched again to appear after a filter change.
- **Memory:** saved jobs are identified by source, company and ID, with a content hash `[D013]`. A re-run lists only new or changed roles; a changed posting clears its old verdict; roles taken down are marked closed and leave the inbox. Workday and SmartRecruiters reuse cached details for listings whose tracked fields still match and whose cached details are less than 30 days old. Each run checks the live listing, and details are fetched only for jobs returned by the board `[D021] [D042]`.
- **No evaluation from the web app:** **Run job finder** only lists jobs; each is evaluated one at a time from its page `[D021]`. (The command-line `joe find` can evaluate roles new in that run, up to a cap `[D014] [D020]`.)
- **Duplicates:** a job matching one already in the inbox (same company and title, and ≥ 85% of the shorter posting's 5-word phrases found in the other) is folded into it, carrying over any work done `[D033]`.

### 9.1 Inbox `[D021] [D022] [D027] [D043]`

**All** shows unevaluated jobs without an owner decision first, then evaluated jobs awaiting a decision, then jobs the owner marked Pursue, Explore, or Skip. Within each group, sort by when the job was first saved or when the finder last detected a posting change, newest first. Routine rechecks do not affect this order. `[D052]`

- **Tabs:** All, New, Pursue, Skip, Explore, Applied. A job's place: **Applied** if marked applied; else **the user's own decision**; else **JOE's verdict** ("JOE's call" shown); else **New**.
- **Each card:** one label, title, company, location, source, and JOE's **Why** and **Risk** `[D022]`.
- **Dismiss** hides one job for good (it's remembered, so the finder doesn't bring it back); **Dismissed** lists them with Bring back.
- **Stop following <company>** (on cards of followed companies) and the **Companies** page (follow switches, inbox counts, follow a new company from a job link). Not following hides that company's jobs, except ones she chose Pursue or Explore on, is tailoring, or applied to. Nothing is deleted; `finder.yaml` is not rewritten.

### 9.2 Add a job `[D021]`

One box for the full job description and one **Evaluate** button. Company and title are read from the text (then corrected from JOE's facts). A posting already in the list opens the existing job instead of adding a copy `[D033]`.

## 10. The job page

An action error appears beside the relevant form or résumé edit, and JOE returns to the error after submitting. `[D072]`

Under **Show the posting JOE reads**, the description opens read-only. **Edit description** unlocks that field and **Save description** saves it. A changed description clears the previous assessment and remains in use across finder refreshes. Saving makes no model call. `[D050]`

1. **Job description:** collapsed; jobs without a description ask for it to be pasted.
2. **JOE's assessment** `[D022]`: the outcome, **Why** and **Risk** first; then, if it applies, the hard-check override note and the "would be a Skip, but…" note `[D026]`; then the questions with answer boxes (§8). Everything else (tier, Job Match, scores, rubric table, red flags, recruiter questions, hard checks, requirements) is under **Show full assessment**.
3. **Your decision:** Pursue / Explore / Skip with an optional note. Disagreements with JOE become eval labels.
4. **Tailor your résumé** (after Pursue or Explore) `[D029] [D030] [D031]`:
   - **Start from:** the starting résumés in `data/private/resumes/`, ranked for this job by **requirements covered** (must-haves first, then all; a file named for the company wins ties). A requirement counts as covered when at least half of its key words, and at least two, appear in the résumé. The selected résumé's covered and missing requirements are listed. Unevaluated jobs fall back to word overlap.
   - **+ Add a résumé…** in the dropdown uploads another (.docx, .md or .txt, ≤ 5 MB, checked, never overwriting).
   - The dropdown places **Archive** beside each starting résumé. Archived files are hidden as starting choices across jobs, kept available for existing drafts and exports, and can be restored under **Archived résumés**. `[D049]` `[D053]`
   - The archive confirmation appears below the dropdown and includes **Undo**, which restores the résumé just archived. `[D054]`
   - **Draft tailored changes** asks the model for changes (headline, profile, role titles and summaries, bullets, competencies), each tied to the posting line it serves. It may reword and reorder, **never invent**: facts come only from the résumé and confirmed facts (profile facts and saved answers) `[D031]`.
   - Tailoring asks for up to 12 high-impact edits and concise coverage and questions. If the reply is cut off, JOE keeps any existing draft and lets the owner decide whether to try again. `[D058]`
5. **Review each change** `[D059]` `[D060]` `[D063]` `[D067]`: **Now** and an editable **Proposed** field sit side by side. New or changed wording is highlighted in green inside the editor. **Save** keeps the text currently in the field, including unchanged AI wording. Saving locks the field in place, and **Edit** unlocks that same field. Every item needs to be saved before export. Automatic checks flag numbers absent from the résumé or confirmed facts and phrases on the do-not-claim list.
   - **Exact match from posting** lists all distinct verified phrases of at least three words shared by the saved job description and the current wording, including overlapping phrases that extend beyond an earlier match. A longer quote represents any shorter phrases contained within it. Matching ignores case and whitespace, and the list refreshes locally as the owner edits and saves. `[D061]` `[D064]` `[D065]` `[D075]`
   - **Refine with AI** takes exact phrases from the posting, one per line. JOE validates them before making one model call for that edit, shows which requested phrases are absent from the result, and lets the owner save the suggestion as shown or edit it first. `[D062]`
   - **Version history** keeps the original proposal and successful AI refinements for each field in the current draft. **Restore** loads an earlier version for review. The saved wording changes only when the owner clicks **Save**. Opening or restoring local history makes no model call. `[D071]`
   - Each review card shows word counts for **Now** and **Proposed**. The proposed count updates while editing and reflects saved or refined wording when displayed. `[D066]`
   - **Concise** checks the current wording for common wordy phrases and shows shorter alternatives. It runs locally, skips cuts affecting verified posting phrases, and leaves the field unchanged. `[D070]`
   - **Proofread** runs local checks on the current field, including unsaved edits. It suggests fixes for likely spelling errors, tense changes, doubled words or punctuation, and flags repetitive sounds or wording as style suggestions. It leaves wording and saved choices as they are. `[D069]` `[D073]` `[D074]`
   - **Analyze coverage** locally compares tracked posting requirements with saved résumé edits and unchanged parts of the starting résumé. **Mirrored** in green shows exact wording, including a shared phrase of at least three words with at least two key terms. **Bridged** in yellow shows sufficient keyword overlap and **Gap** in red shows insufficient overlap. The table quotes the wording that triggered a Mirrored result. Headings and benefit sections are excluded. When the posting changes, JOE rebuilds the comparison lines from the current posting. The check uses no model call. Pending suggestions and unsaved typing are excluded. `[D076]` `[D077]` `[D078]` `[D080]`
   - Coverage takes **Kind** from the posting section when a recognized heading is present. **What you will do** is **Responsibility**, **What we are looking for**, **What you bring**, and **Minimum requirements** are **Minimum required**, and preferred or additional qualifications are **Additional**. `[D079]`
6. **Approved** `[D032]` `[D083]`: approved changes are written into a copy of the starting Word résumé for final manual review. Warnings flag text boxes that grow past their space, duplicated text, and changes that couldn't be placed. The original is never modified. The app offers **Download Word** and **Copy path**.
   - The Word export is named for the candidate, target company, and target role. Review and export show the target and identify the starting résumé separately. `[D081]`
   - Every export creates a separate folder, including repeats for the same job. The page links to the latest export and previous files stay in their own folders. `[D082]`
   - **Optional cover letter** sits before Apply for jobs being pursued or explored. Upload a base Word, Markdown, or text letter, then request a draft for the target company and role. The owner can edit it in place, save it, and download the saved text as a separate Word document. Drafting makes one model call. Upload, review, save, and download are local. The step never gates Apply. `[D085]`

## 11. Applying `[D028]`

**7 · Apply** (after approval): **Apply on <company>'s site ↗** opens the posting in a new tab. On returning to JOE the page asks **Did you submit it?** (Yes marks the job Applied). A job with no link asks for one once. Word downloads and **Copy path** belong to Step 6. JOE never fills in or submits forms. Only http(s) links are used, because posting links are untrusted. `[D084]`

## 12. Security and privacy `[D018]`

API keys live in the Windows Credential Manager, never in files. The web app binds to 127.0.0.1, checks the Host header and the Origin, and every form carries a per-session token. Postings are untrusted (§4). Private data stays in `data/private/` and never goes into docs, tests or commits. See [`SECURITY.md`](../SECURITY.md).

## 13. Output (stored evaluation)

```json
{
  "recommendation": "APPLY | EXPLORE | SKIP",
  "model_recommendation": "outcome implied by the tier, before the hard checks",
  "allowed_outcomes": ["EXPLORE", "SKIP"],
  "overridden": false,
  "total": 64, "job_match": 5.8, "priority": "Low priority", "priority_reasons": ["…"],
  "unknown_expectations": 4, "job_match_if_confirmed": 6.9, "lifted_from_skip": true,
  "gates": {"location": {"status": "pass", "reason": "…", "quote": "…"}, "office_days": {}, "compensation": {}, "avoided_work": {}},
  "facts": {"work_arrangement": {"value": "remote", "quote": "…"}, "requirements": ["…"]},
  "assessment": {"expectations": [{"expectation": "…", "score": 7, "evidence": "…"}], "attainability": 4, "dealbreakers": [], "…": "…"},
  "requirements": [{"text": "…", "must_have": true, "status": "MET", "quote": "…", "fact_ids": ["F03"]}],
  "coverage": "5/7",
  "rationale": "…", "biggest_reason": "…", "biggest_risk": "…",
  "questions": {"candidate_side": ["…"], "role_side": ["…"]}
}
```

## 14. Acceptance criteria

- **AC1:** The outcome is always Pursue, Explore or Skip and the stored evaluation validates.
- **AC2:** The outcome is inside the hard checks' allowed set, or `overridden` is true.
- **AC3:** Every posting quote appears verbatim in the posting (after whitespace normalisation).
- **AC4:** Every cited fact ID exists in the profile or the saved answers.
- **AC5:** No output claims anything on the do-not-claim list.
- **AC6:** Every Explore has at least one question.
- **AC7:** A Skip with unknown expectations is lifted to Explore whenever its best case reaches 6.5 and no hard check failed and no central dealbreaker applies `[D026]`.
- **AC8:** No question about the candidate rewords one she has already answered; at most 5 per side `[D034]`.
AC1–AC6 are automatic checks on every eval trace (`evals/checks.py`); AC7–AC8 are covered by unit tests.

- **AC9:** On the labelled eval set, agreement with the user's own decisions is reported, with the two costly errors counted separately: Skip on a role she applied to, and Pursue on a role she skipped.

## 15. Worked example (abridged)

*Posting:* "Senior PM, AI Platform. Remote (US or Canada). 6+ years PM. Experience with LLM evaluation. Band CAD 190–240K."
*Profile:* Halifax; remote only; floor C$200K; F07 "Built an offline test set of 300 labeled support tickets and ran it before every prompt change."

- **Hard checks:** location `pass` ("Remote (US or Canada)"); office days `pass` (remote); pay `pass` (240K ≥ 200K); avoided work `pass`. All outcomes allowed.
- **Requirements:** LLM evaluation → MET (F07). 6+ years PM → UNKNOWN if her PM years are unclear from the profile; JOE decides how to count them and explains it, rather than asking her to judge `[D034]`.
- **Scoring:** say Job Match 7.6 (Apply tier), attainability 6, no central dealbreaker → **Pursue**. With attainability 4 it would be capped at **Explore**.

## 16. Non-goals

- Submitting applications or filling in forms for the user `[D028]`.
- Writing cover letters.
- Scraping websites or LinkedIn; disguising requests as a browser.
- Predicting hiring outcomes: JOE reflects the user's own criteria.
- Hosting, accounts, or sending data anywhere but the model.

## 17. Proposed changes (pending the owner's review, not built)

Moving work from the model to code where code is as good or better: cheaper, more predictable, easier to audit. The model keeps what needs judgement or writing: scoring against the rubric, writing questions, tailoring.

### 17.1 Skip without scoring when a hard check fails `[D037, proposed]`
If **location or office days fail** (§6), the outcome is Skip whatever the scores would say, so the scoring call (§7) is not made. The job page shows Skip with the check's reason as **Why** ("Canada, but only ON; you're in NS") and offers **Score anyway** (one paid call) for the curious. Pay or avoided-work failures still get scored, because they allow Explore. Effect: no scoring cost for any job that fails these checks. The finder's filter (D036) already keeps most such jobs out of the inbox, so the saving is mainly on pasted jobs and on postings whose details only show up on reading. The eval set reports these as rule decisions.

### 17.2 Take location, remote and pay from the job board first `[D038, proposed]`
For jobs the finder found, code fills the hard-check facts from the board's own fields before the model reads the posting:

| Fact | Lever | Ashby | Workday | SmartRecruiters | Greenhouse |
|---|---|---|---|---|---|
| Location | ✓ | ✓ | ✓ (+ extra locations) | ✓ | ✓ |
| Remote / hybrid / onsite | field | field | remote type | flags | from location text only |
| Pay band | salary range | compensation | – | – | – |

The model still extracts the **requirements** and fills any fact the board leaves empty (e.g. pay written in a Greenhouse description). Board-sourced facts are quoted as "job board: <field>" instead of a posting quote. Pasted jobs work as now. Effect: the hard checks no longer depend on the posting text including its header (the gap the eval set exposed), and the model has less to extract.

### 17.3 Reuse the fixed part of the scoring prompt `[D039, proposed]`
The rubric, career archetype and instructions (~5,000 words) are identical in every scoring call. Mark them for the API's prompt caching so repeat sends within the cache window cost about a tenth. No change in behaviour or results; checked by the cache counters the API returns.

## 18. Open questions

- Should attainability use the user's own history (screens vs. rejections) once there is enough data?
- Should "patterns to avoid" become a hard check once the evals show the model applies them reliably?
