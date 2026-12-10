"""Pipeline: extract -> gates -> assess within allowed set -> enforce (spec §6-§8)."""
from __future__ import annotations

import json
import re

import yaml

from . import prompts
from .llm import LLM
from .models import EXPECTATIONS, Assessment, Evaluation, ExpectationScore, PostingFacts, Profile, Questions, Scores
from .rules import (TIER_TO_OUTCOME, allowed_outcomes, best_case_match, expectation_points, job_match, lift_unknown_skip,
                    nearest_allowed, priority_tier, run_gates)

NOT_EVIDENCED = "Not evidenced; not a positive signal."


def normalise_expectations(given: list[ExpectationScore]) -> list[ExpectationScore]:
    """Keep the 11 rubric expectations in order and mark omissions Unknown."""
    by_name = {e.expectation.strip().lower(): e for e in given}
    out = []
    for name in EXPECTATIONS:
        e = by_name.get(name.lower())
        out.append(ExpectationScore(expectation=name, rating=e.rating, evidence=e.evidence) if e
                   else ExpectationScore(expectation=name, rating=None, evidence=NOT_EVIDENCED))
    return out


def _profile_for_prompt(profile: Profile) -> str:
    d = profile.model_dump(exclude={"do_not_claim"})
    if not d["clarifications"]:
        d.pop("clarifications")
        return yaml.safe_dump(d, sort_keys=False, allow_unicode=True)
    # D023: only added when answers exist, so prompts without them (and the eval cache) are unchanged.
    return (CLARIFICATIONS_NOTE + "\n" + yaml.safe_dump(d, sort_keys=False, allow_unicode=True))


CLARIFICATIONS_NOTE = ("# `clarifications` are the candidate's own answers to questions from earlier evaluations. "
                       "Treat them as confirmed facts, like `facts`, and cite their IDs (C01, C02…). "
                       "Don't ask again what they already answer, in any wording; ask something new only if an "
                       "answer opened it up (D034).")


MAX_QUESTIONS = 5  # per side (D034)
_Q_STOP = set("""a an and are as at be by can could did do does for from has have how in into is it its of on or
that the their there this to was were what when where which who will with would you your yours you've""".split())
SAME_QUESTION = 0.6  # share of the shorter question's key words found in the other


def _q_words(q: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", q.lower())
    return {re.sub(r"(?<=[a-z]{3})(?:ed|s)$", "", word)
            for word in words if word not in _Q_STOP and len(word) > 2}


def _asked_before(clarifications: dict[str, str], company_answers: str) -> list[str]:
    """Questions the owner has already answered: 'Asked: <q> Answered: <a>' in clarifications and company answers."""
    texts = list(clarifications.values()) + company_answers.splitlines()
    return [m.group(1) for t in texts if (m := re.search(r"Asked:\s*(.+?)\s+Answered:", t))]


def is_repeat_question(q: str, answered: list[str]) -> bool:
    normalized = re.findall(r"\w+", q.casefold())
    w = _q_words(q)
    for a in answered:
        if normalized == re.findall(r"\w+", a.casefold()):
            return True
        o = _q_words(a)
        if w and o and len(w & o) / min(len(w), len(o)) >= SAME_QUESTION:
            return True
    return False


def tidy_questions(questions: Questions, answered: list[str]) -> Questions:
    """D034 backstop: drop questions that reword one already answered, and cap each side."""
    keep = lambda qs: [q for q in qs if not is_repeat_question(q, answered)][:MAX_QUESTIONS]
    return Questions(candidate_side=keep(questions.candidate_side), role_side=keep(questions.role_side))


def evaluate(posting: str, profile: Profile, llm: LLM, use_gates: bool = True, company_answers: str = "") -> Evaluation:
    """use_gates=False is the ablation used in the evals: the model decides alone.
    company_answers: what the candidate found out from the company (D025), as "Asked: … Answered: …" lines."""
    facts = llm.structured(prompts.EXTRACT_SYSTEM, prompts.extract_user(posting, company_answers), PostingFacts,
                           "posting_facts")
    gates = run_gates(facts, profile)
    allowed = allowed_outcomes(gates) if use_gates else ["APPLY", "EXPLORE", "SKIP"]

    user = prompts.assess_user(
        _profile_for_prompt(profile),
        facts.model_dump_json(indent=1),
        json.dumps({k: v.model_dump() for k, v in gates.items()}, indent=1) if use_gates else "(not provided: judge constraints from the profile yourself)",
        allowed,
        profile.do_not_claim,
        posting=posting,
        company_answers=company_answers,
    )
    a = llm.structured(prompts.assess_system(), user, Assessment, "assessment")
    a.expectations = normalise_expectations(a.expectations)

    scores = [expectation_points(e.rating) for e in a.expectations]
    total, match = job_match(scores)
    central = [d.flag for d in a.dealbreakers if d.central]
    tier, reasons = priority_tier(match, central, a.attainability)
    implied = TIER_TO_OUTCOME[tier]
    # D026: a Skip that rests on unknowns becomes Explore when the best case would be Explore or better.
    unknown = [e.rating is None for e in a.expectations]
    implied, lifted = lift_unknown_skip(implied, scores, unknown, central, a.attainability)
    if lifted:
        reasons = reasons + [lifted]
    final = nearest_allowed(implied, allowed)
    must = [r for r in a.requirements if r.must_have]
    coverage = f"{sum(r.status == 'MET' for r in must)}/{len(must)}"

    return Evaluation(
        recommendation=final,
        model_recommendation=implied,
        allowed_outcomes=allowed,
        overridden=final != implied,
        total=total / 10,
        job_match=match,
        priority=tier,
        priority_reasons=reasons,
        unknown_expectations=sum(unknown),
        job_match_if_confirmed=best_case_match(scores, unknown),
        lifted_from_skip=bool(lifted),
        assessment=a,
        gates=gates,
        facts=facts,
        scores=Scores(career_fit=round(match), attainability=a.attainability, feasibility=a.feasibility),
        requirements=a.requirements,
        coverage=coverage,
        rationale=a.rationale,
        biggest_reason=a.biggest_reason,
        biggest_risk=a.biggest_risk,
        questions=tidy_questions(a.questions, _asked_before(profile.clarifications, company_answers)),
    )
