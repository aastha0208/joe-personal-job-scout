"""Data shapes from spec §4 and §8."""
from __future__ import annotations

from typing import Literal

import yaml
from pydantic import BaseModel, Field

Outcome = Literal["APPLY", "EXPLORE", "SKIP"]
GateStatus = Literal["pass", "fail", "unknown"]
ReqStatus = Literal["MET", "MISS", "UNKNOWN"]
OUTCOMES: tuple[str, ...] = ("APPLY", "EXPLORE", "SKIP")


# ---------- profile (spec §4) ----------
class Constraints(BaseModel):
    home_location: str
    eligible_regions: list[str] = Field(
        description="Places the candidate can legally work from, e.g. ['Canada', 'Nova Scotia']"
    )
    remote_required: bool = True
    max_office_days_per_week: int = 0
    home_city_hybrid_max_office_days_per_week: int | None = Field(default=None, ge=0, le=5)
    comp_floor: float | None = None
    comp_currency: str = "CAD"


class Profile(BaseModel):
    name: str
    headline: str
    facts: dict[str, str] = Field(description="Fact ID -> verifiable statement")
    constraints: Constraints
    direction: dict[str, list[str]] = Field(default_factory=dict)  # targets / avoid_patterns
    avoid_requirements: list[str] = Field(default_factory=list)
    do_not_claim: list[str] = Field(default_factory=list)
    clarifications: dict[str, str] = Field(default_factory=dict)  # D008, per-run only

    @classmethod
    def load(cls, path: str) -> "Profile":
        with open(path, encoding="utf-8") as f:
            return cls.model_validate(yaml.safe_load(f))


# ---------- extraction (posting -> facts the gates use) ----------
class Quoted(BaseModel):
    value: str | None = None
    quote: str | None = Field(None, description="Verbatim text from the posting")


class Requirement(BaseModel):
    text: str
    must_have: bool
    quote: str


class PostingFacts(BaseModel):
    title: str | None = None
    company: str | None = None
    work_arrangement: Quoted = Quoted()  # remote | hybrid | onsite | unstated
    eligible_locations: Quoted = Quoted()  # free text, e.g. "US or Canada"
    office_days_per_week: Quoted = Quoted()  # number as string, or None
    comp_min: float | None = None
    comp_max: float | None = None
    comp_currency: str | None = None
    comp_quote: str | None = None
    requirements: list[Requirement] = Field(default_factory=list)


# ---------- gates (spec §6) ----------
class GateResult(BaseModel):
    status: GateStatus
    reason: str
    quote: str | None = None


# ---------- assessment (spec §5, §7; the candidate's rubric, D019) ----------
EXPECTATIONS = (
    "Meaningful mission", "Building and creating", "Strategic influence plus hands-on execution",
    "AI and technology innovation", "Visible customer and business impact", "Cross-functional collaboration",
    "Real ownership and authority", "Healthy leadership and culture", "Career growth and positioning",
    "Remote flexibility and sustainability", "Learning velocity",
)
Depth = Literal["Low", "Moderate", "High", "Engineering-level"]
DepthFit = Literal["Comfortable", "Stretch but manageable", "Too technical"]
Direction = Literal["Direct target", "Strong adjacent target", "Strategic stretch", "Aspirational north-star",
                    "Attractive but off-direction", "Poor fit"]
Tier = Literal["Top priority", "Apply", "Selective stretch", "Low priority", "Do not prioritize"]
Level = Literal["High", "Medium", "Low"]


class AssessedRequirement(BaseModel):
    text: str
    must_have: bool
    status: ReqStatus
    quote: str
    fact_ids: list[str] = Field(default_factory=list)
    note: str = ""


class Scores(BaseModel):
    career_fit: int = Field(ge=0, le=10)
    attainability: int = Field(ge=1, le=10)
    feasibility: int = Field(ge=1, le=10)


class Questions(BaseModel):
    candidate_side: list[str] = Field(default_factory=list)
    role_side: list[str] = Field(default_factory=list)


class ExpectationScore(BaseModel):
    expectation: str
    rating: Literal[0, 0.5, 1] | None
    evidence: str = Field(description="Evidence for the rating, or what is missing if the rating is null.")


class Dealbreaker(BaseModel):
    flag: str
    central: bool = Field(description="True if it dominates the role, not a minor mention")
    quote: str = ""


class Verdict(BaseModel):
    most_attractive: str
    largest_mismatch: str
    work_or_title: str = Field(description="Is the appeal the work itself, or mainly the company/title?")
    day_to_day: str
    real_authority: str
    judgment_or_implementation: str
    technical_feel: str = Field(description="Energizing, manageable, or draining")
    advances_direction: str
    realistic_now: str


class Assessment(BaseModel):
    role_summary: str = Field(description="One line: company type, product/market, problem, and what kind of role")
    owns: str = Field(description="What is central vs secondary")
    technical_depth: Depth
    technical_depth_fit: DepthFit
    expectations: list[ExpectationScore]
    attainability: int = Field(ge=1, le=10, description="Realistic chance of a screen, separate from fit")
    feasibility: int = Field(ge=1, le=10)
    career_direction: Direction
    archetype_match: int = Field(ge=0, le=10)
    direction_alignment: int = Field(ge=0, le=10)
    sustainability: Level
    dealbreakers: list[Dealbreaker] = Field(default_factory=list)
    red_flags: list[str] = Field(default_factory=list)
    recruiter_questions: list[str] = Field(default_factory=list, max_length=5)
    requirements: list[AssessedRequirement]
    verdict: Verdict
    rationale: str
    biggest_reason: str
    biggest_risk: str
    questions: Questions = Questions()


# ---------- final output (spec §8) ----------
class Evaluation(BaseModel):
    recommendation: Outcome
    model_recommendation: Outcome  # outcome implied by the priority tier, before hard-constraint gates
    allowed_outcomes: list[Outcome]
    overridden: bool
    # rubric results (computed in code from the scores, D019)
    total: float
    job_match: float
    priority: Tier
    priority_reasons: list[str]
    # D026: how much of the verdict rests on unknowns
    unknown_expectations: int = 0
    job_match_if_confirmed: float | None = None
    lifted_from_skip: bool = False
    assessment: Assessment
    gates: dict[str, GateResult]
    facts: PostingFacts
    scores: Scores
    requirements: list[AssessedRequirement]
    coverage: str
    rationale: str
    biggest_reason: str
    biggest_risk: str
    questions: Questions
