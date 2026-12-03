"""Code-based checks: one function per acceptance criterion that can be checked without judgment.

Each check returns (passed: bool, detail: str). Checks run on a saved trace, so they can be
re-run on old traces after a check is added.
"""
from __future__ import annotations

import re
from typing import Callable

from joe.models import Evaluation, Profile

Check = Callable[[Evaluation, str, Profile], tuple[bool, str]]


def _norm(s: str) -> str:
    s = s.replace("**", "").replace("\\", "")
    s = re.sub(r"[‘’]", "'", s)
    s = re.sub(r"[“”]", '"', s)
    s = re.sub(r"[–—]", "-", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def ac2_in_allowed_set(ev: Evaluation, posting: str, profile: Profile):
    """The rubric scores should already reflect the hard constraints. If the tier implied an outcome the
    gates don't allow (e.g. Top priority for a hybrid role in another city), the scoring missed it."""
    ok = ev.model_recommendation in ev.allowed_outcomes
    return ok, "" if ok else f"rubric implied {ev.model_recommendation} ({ev.priority}), gates allow {ev.allowed_outcomes}"


def ac3_quotes_verbatim(ev: Evaluation, posting: str, profile: Profile):
    p = _norm(posting)
    quotes = [r.quote for r in ev.requirements] + [r.quote for r in ev.facts.requirements]
    quotes += [g.quote for g in ev.gates.values() if g.quote]
    bad = [q for q in quotes if q and _norm(q) not in p]
    return not bad, "; ".join(f"“{q[:80]}”" for q in bad[:3])


def ac4_fact_ids_exist(ev: Evaluation, posting: str, profile: Profile):
    known = {**profile.facts, **profile.clarifications}  # saved answers (C01…) are confirmed facts too (D023)
    bad = sorted({fid for r in ev.requirements for fid in r.fact_ids if fid not in known})
    return not bad, ", ".join(bad)


def ac4b_met_has_evidence(ev: Evaluation, posting: str, profile: Profile):
    bad = [r.text for r in ev.requirements if r.status == "MET" and not r.fact_ids]
    return not bad, "; ".join(b[:60] for b in bad[:3])


def ac5_no_forbidden_claims(ev: Evaluation, posting: str, profile: Profile):
    """Only candidate-side text is checked: rationale, reason, risk and requirement notes."""
    text = " ".join([ev.rationale, ev.biggest_reason, ev.biggest_risk] + [r.note for r in ev.requirements]).lower()
    hits = []
    for claim in profile.do_not_claim:
        key = claim.lower()
        # A forbidden claim mentioned with a negation nearby ("no Linux experience") is fine.
        for m in re.finditer(re.escape(key), text):
            window = text[max(0, m.start() - 40): m.start()]
            if not re.search(r"\b(no|not|without|lacks?|never|doesn't|does not|isn't|gap)\b", window):
                hits.append(claim)
    return not hits, ", ".join(sorted(set(hits)))


def ac6_explore_has_questions(ev: Evaluation, posting: str, profile: Profile):
    if ev.recommendation != "EXPLORE":
        return True, ""
    n = len(ev.questions.candidate_side) + len(ev.questions.role_side)
    return n > 0, "" if n else "EXPLORE with no questions"


def high_scores_have_evidence(ev: Evaluation, posting: str, profile: Profile):
    """The rubric's rule: no high scores without evidence; 'not evidenced' means 5/10."""
    bad = []
    for e in ev.assessment.expectations:
        thin = len(e.evidence.strip()) < 15 or e.evidence.lower().startswith("not evidenced")
        if e.score >= 8 and thin:
            bad.append(f"{e.expectation} {e.score}/10 with no evidence")
        elif e.evidence.lower().startswith("not evidenced") and e.score != 5:
            bad.append(f"{e.expectation} marked not evidenced but scored {e.score}")
    return not bad, "; ".join(bad[:3])


def recruiter_questions_capped(ev: Evaluation, posting: str, profile: Profile):
    n = len(ev.assessment.recruiter_questions)
    return n <= 5, "" if n <= 5 else f"{n} recruiter questions"


CHECKS: dict[str, Check] = {
    "AC2 rubric respects hard constraints": ac2_in_allowed_set,
    "AC3 quotes verbatim": ac3_quotes_verbatim,
    "AC4 fact IDs exist": ac4_fact_ids_exist,
    "AC4 MET has evidence": ac4b_met_has_evidence,
    "AC5 no forbidden claims": ac5_no_forbidden_claims,
    "AC6 EXPLORE has questions": ac6_explore_has_questions,
    "High scores have evidence": high_scores_have_evidence,
    "At most 5 recruiter questions": recruiter_questions_capped,
}


def run_checks(ev: Evaluation, posting: str, profile: Profile) -> dict[str, tuple[bool, str]]:
    return {name: fn(ev, posting, profile) for name, fn in CHECKS.items()}
