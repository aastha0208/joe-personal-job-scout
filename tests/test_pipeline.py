"""Pipeline + checks with a scripted model: no API key or network needed."""
import copy
import json

from evals.checks import run_checks
from joe.evaluate import evaluate
from joe.llm import ScriptedLLM
from joe.models import Profile

PROFILE = Profile.load("data/profile.example.yaml")
CASES = [json.loads(l) for l in open("data/examples/cases.jsonl", encoding="utf-8")]
POSTING = CASES[0]["posting"]

FACTS = {
    "title": "Senior Product Manager, AI Assistants",
    "company": "Northwind Analytics",
    "work_arrangement": {"value": "remote", "quote": "Remote (Canada)"},
    "eligible_locations": {"value": "Canada", "quote": "Remote (Canada)"},
    "office_days_per_week": {"value": None, "quote": None},
    "comp_min": 165000, "comp_max": 205000, "comp_currency": "CAD",
    "comp_quote": "CAD $165,000 - $205,000 base",
    "requirements": [
        {"text": "5+ years PM in B2B SaaS", "must_have": True, "quote": "5+ years of product management in B2B SaaS."},
        {"text": "Shipped LLM features", "must_have": True, "quote": "Experience shipping LLM-powered features."},
    ],
}
EXPECTATION_NAMES = [
    "Meaningful mission", "Building and creating", "Strategic influence plus hands-on execution",
    "AI and technology innovation", "Visible customer and business impact", "Cross-functional collaboration",
    "Real ownership and authority", "Healthy leadership and culture", "Career growth and positioning",
    "Remote flexibility and sustainability", "Learning velocity",
]


def make_assess(scores=(1,) * 7 + (0.5,) * 4, attainability=7, dealbreakers=(), **over):
    a = {
        "role_summary": "B2B analytics SaaS adding an AI assistant; an AI product role.",
        "owns": "Central: AI assistant roadmap and quality bars. Secondary: launch.",
        "technical_depth": "Moderate", "technical_depth_fit": "Comfortable",
        "expectations": [{"expectation": n, "rating": sc, "evidence": "Posting: owns AI quality bars"}
                         for n, sc in zip(EXPECTATION_NAMES, scores)],
        "attainability": attainability, "feasibility": 9,
        "career_direction": "Direct target", "archetype_match": 8, "direction_alignment": 9, "sustainability": "High",
        "dealbreakers": list(dealbreakers), "red_flags": ["Band top close to floor"],
        "recruiter_questions": ["Who owns evaluation today?"],
        "requirements": [
            {"text": "5+ years PM in B2B SaaS", "must_have": True, "status": "MET",
             "quote": "5+ years of product management in B2B SaaS.", "fact_ids": ["F01"]},
            {"text": "Shipped LLM features", "must_have": True, "status": "MET",
             "quote": "Experience shipping LLM-powered features.", "fact_ids": ["F02"]},
        ],
        "verdict": {k: "x" for k in ("most_attractive", "largest_mismatch", "work_or_title", "day_to_day",
                                     "real_authority", "judgment_or_implementation", "technical_feel",
                                     "advances_direction", "realistic_now")},
        "rationale": "Remote Canada role centred on AI quality, which matches F02 and F03.",
        "biggest_reason": "Evaluation ownership is the core of the role.",
        "biggest_risk": "Band top is close to the floor.",
        "questions": {"candidate_side": [], "role_side": []},
    }
    a.update(over)
    return a


ASSESS = make_assess()


def run(assess=ASSESS, facts=FACTS, **kw):
    llm = ScriptedLLM({"posting_facts": facts, "assessment": assess})
    return evaluate(POSTING, PROFILE, llm, **kw)


def test_assessment_receives_role_evidence_outside_extracted_facts():
    ownership = "You will own the zero-to-one launch of a new product."
    posting = f"{POSTING}\n\n{ownership}"
    llm = ScriptedLLM({"posting_facts": FACTS, "assessment": ASSESS})

    evaluate(posting, PROFILE, llm)

    name, user = llm.calls[1]
    assert name == "assessment"
    full_posting, extracted = user.split("<posting_facts>", 1)
    assert f"<posting>\n{posting}\n</posting>" in full_posting
    assert ownership not in extracted


def test_happy_path_passes_all_checks():
    ev = run()
    assert ev.recommendation == "APPLY" and not ev.overridden and ev.coverage == "2/2"
    assert ev.scores.career_fit == 8
    assert all(ok for ok, _ in run_checks(ev, POSTING, PROFILE).values())


def test_gate_overrides_rubric_and_is_flagged():
    f = copy.deepcopy(FACTS)
    f["eligible_locations"] = {"value": None, "quote": None}  # location unknown -> no APPLY
    ev = run(facts=f)
    assert ev.allowed_outcomes == ["EXPLORE", "SKIP"]
    assert ev.recommendation == "EXPLORE" and ev.overridden
    assert run_checks(ev, POSTING, PROFILE)["AC2 rubric respects hard constraints"][0] is False


def test_ablation_ignores_gates():
    f = copy.deepcopy(FACTS)
    f["eligible_locations"] = {"value": None, "quote": None}
    ev = run(facts=f, use_gates=False)
    assert ev.recommendation == "APPLY" and not ev.overridden


def test_fabricated_quote_fails_ac3():
    a = copy.deepcopy(ASSESS)
    a["requirements"][0]["quote"] = "10+ years leading AI research teams"
    ok, detail = run_checks(run(assess=a), POSTING, PROFILE)["AC3 quotes verbatim"]
    assert not ok and "AI research" in detail


def test_unknown_fact_id_fails_ac4():
    a = copy.deepcopy(ASSESS)
    a["requirements"][0]["fact_ids"] = ["F99"]
    assert run_checks(run(assess=a), POSTING, PROFILE)["AC4 fact IDs exist"] == (False, "F99")


def test_forbidden_claim_fails_ac5_but_negation_is_ok():
    a = copy.deepcopy(ASSESS)
    a["rationale"] = "Sam brings people management experience."
    assert run_checks(run(assess=a), POSTING, PROFILE)["AC5 no forbidden claims"][0] is False
    a["rationale"] = "Sam has no people management experience, which is a gap."
    assert run_checks(run(assess=a), POSTING, PROFILE)["AC5 no forbidden claims"][0] is True


def test_explore_without_questions_fails_ac6():
    a = make_assess(scores=(1,) * 5 + (None,) + (0.5,) * 5)
    assert run(assess=a).recommendation == "EXPLORE"
    assert run_checks(run(assess=a), POSTING, PROFILE)["AC6 EXPLORE has questions"][0] is False


def test_high_score_without_evidence_fails():
    a = copy.deepcopy(ASSESS)
    a["expectations"][0]["evidence"] = "Not evidenced; not a positive signal."
    assert run_checks(run(assess=a), POSTING, PROFILE)["High scores have evidence"][0] is False


def test_tier_rules():
    ev = run()
    assert (ev.total, ev.job_match, ev.priority, ev.recommendation) == (9, 8.2, "Top priority", "APPLY")
    ev = run(assess=make_assess(scores=(1,) * 6 + (0.5,) * 5))  # 8.5/11 = 7.7/10
    assert (ev.priority, ev.recommendation) == ("Apply", "APPLY")
    ev = run(assess=make_assess(scores=(1,) * 2 + (0.5,) * 9))
    assert (ev.priority, ev.recommendation) == ("Low priority", "SKIP")
    ev = run(assess=make_assess(scores=(0.5,) * 11))
    assert ev.priority == "Do not prioritize"


def test_central_dealbreaker_caps_at_low_priority():
    ev = run(assess=make_assess(dealbreakers=[{"flag": "Production coding is central", "central": True}]))
    assert ev.priority == "Low priority" and ev.recommendation == "SKIP"
    assert any("central dealbreaker" in r for r in ev.priority_reasons)
    ev = run(assess=make_assess(dealbreakers=[{"flag": "Some travel", "central": False}]))
    assert ev.priority == "Top priority"


def test_low_attainability_does_not_block_pursue():
    ev = run(assess=make_assess(scores=(1,) * 11, attainability=3))
    assert ev.priority == "Top priority" and ev.recommendation == "APPLY"


def test_missing_expectations_are_unknown():
    a = copy.deepcopy(ASSESS)
    a["expectations"] = a["expectations"][:9]
    ev = run(assess=a)
    assert len(ev.assessment.expectations) == 11 and ev.assessment.expectations[-1].rating is None
    assert ev.total == 9 and ev.unknown_expectations == 2


# ---------- D026: no Skip on unknowns alone ----------
def _mixed(scores, unknown_at, **over):
    """Mark the selected expectations Unknown."""
    exps = [{"expectation": n, "rating": None if i in unknown_at else sc,
             "evidence": "Not evidenced; not a positive signal." if i in unknown_at else "Posting: owns AI quality bars"}
            for i, (n, sc) in enumerate(zip(EXPECTATION_NAMES, scores))]
    return make_assess(expectations=exps, **over)


MIXED_RATINGS = (1, 1, 0, 1, 0.5, 1, 0, 0, 0, 0, 0)


def test_skip_resting_on_unknowns_becomes_explore():
    ev = run(assess=_mixed(MIXED_RATINGS, {2, 6, 7, 9}, attainability=4))
    assert ev.job_match == 5.9 and ev.priority == "Low priority"
    assert ev.recommendation == "EXPLORE" and ev.lifted_from_skip
    assert ev.unknown_expectations == 4 and ev.job_match_if_confirmed == 7.7
    assert any("4 of 11 expectations unknown" in r for r in ev.priority_reasons)


def test_skip_on_evidence_stays_skip():
    assert run(assess=_mixed(MIXED_RATINGS, set())).recommendation == "SKIP"  # nothing unknown
    assert run(assess=_mixed((0,) * 11, {0, 1})).recommendation == "SKIP"  # best case still Low
    central = [{"flag": "Mainly delivery administration", "central": True, "quote": ""}]
    ev = run(assess=_mixed(MIXED_RATINGS, {2, 6, 7, 9}, dealbreakers=central))
    assert ev.recommendation == "SKIP" and not ev.lifted_from_skip  # a known dealbreaker still decides


def test_lift_respects_failed_hard_checks():
    f = copy.deepcopy(FACTS)
    f["comp_max"] = 1
    ev = run(assess=_mixed(MIXED_RATINGS, {2, 6, 7, 9}), facts=f)
    assert ev.model_recommendation == "EXPLORE"
    assert ev.recommendation == "SKIP"


def test_borderline_match_needs_unknowns_that_can_reach_pursue():
    known = (1,) * 5 + (0.5,) * 6
    assert run(assess=make_assess(scores=known)).recommendation == "SKIP"
    assert run(assess=_mixed(known, {5})).recommendation == "EXPLORE"
    assert run(assess=_mixed(MIXED_RATINGS, {2, 6})).recommendation == "SKIP"


def test_recompute_matches_a_fresh_evaluation():
    from joe.rules import recompute_outcome
    for assess in (ASSESS, _mixed(MIXED_RATINGS, {2, 6, 7, 9}, attainability=4), _mixed((0,) * 11, {0})):
        ev = json.loads(run(assess=assess).model_dump_json())
        assert recompute_outcome(ev) == ev  # same rules, same answer: nothing changes


def test_recompute_updates_old_saved_verdicts(tmp_path):
    """`joe recompute`: a legacy score still uses its original scale and the new verdict policy."""
    from joe.finder.sources import Job
    from joe.finder.store import Store
    ev = json.loads(run(assess=_mixed(MIXED_RATINGS, {2, 6, 7, 9}, attainability=4)).model_dump_json())
    old = {k: v for k, v in ev.items() if k not in ("unknown_expectations", "job_match_if_confirmed", "lifted_from_skip")}
    legacy_scores = (9,) * 11
    for expectation, score in zip(old["assessment"]["expectations"], legacy_scores):
        del expectation["rating"]
        expectation["score"] = score
    old.update(recommendation="EXPLORE", model_recommendation="EXPLORE", overridden=False,
               priority_reasons=["Job Match 5.8/10 → Low priority"])
    s = Store(tmp_path / "j.sqlite")
    j = Job("greenhouse", "Acme", "1", "PM", "https://x", "Canada")
    s.upsert(j, True, "ok")
    s.save_eval(j.key, "EXPLORE", old)
    s.record_decision(j.key, "APPLY", "keen")
    assert s.recompute_outcomes() == [(j.key, "EXPLORE", "APPLY")]
    row = s.get(j.key)
    assert row["recommendation"] == "APPLY" and not json.loads(row["evaluation"])["lifted_from_skip"]
    assert json.loads(row["evaluation"])["job_match_if_confirmed"] == 8.6
    assert row["my_decision"] == "APPLY" and row["status"] == "pursuing"  # your call is untouched
    assert s.recompute_outcomes() == []  # running again changes nothing


def test_ac4_accepts_saved_answers_as_facts():
    """A cited C01 (a saved answer, D023) is a real fact, not a failed check."""
    from evals.checks import ac4_fact_ids_exist
    ev = run()
    ev.requirements[0].fact_ids = ["C01"]
    assert ac4_fact_ids_exist(ev, POSTING, PROFILE)[0] is False
    with_answer = PROFILE.model_copy(update={"clarifications": {"C01": "Asked: x Answered: y"}})
    assert ac4_fact_ids_exist(ev, POSTING, with_answer)[0] is True
