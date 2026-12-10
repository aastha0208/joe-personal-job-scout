"""Deterministic hard-constraint gates (spec §6, D005, D009).

Rules here are deliberately simple and auditable. When they're wrong, the evals should
show it; they shouldn't be patched with prompt wording.
"""
from __future__ import annotations

import re

from .models import GateResult, PostingFacts, Profile

USD_TO_CAD = 1.35  # rough, documented approximation; only used for the comp gate

CA_PROVINCES = {
    "british columbia": "bc", "bc": "bc", "alberta": "ab", "saskatchewan": "sk",
    "manitoba": "mb", "ontario": "on", "quebec": "qc", "québec": "qc",
    "nova scotia": "ns", "new brunswick": "nb", "newfoundland": "nl",
    "prince edward island": "pe", "pei": "pe",
}
ANYWHERE = re.compile(r"\b(anywhere|worldwide|global(ly)?|any location)\b", re.I)


def _norm_arrangement(v: str | None) -> str:
    v = (v or "").lower()
    if "hybrid" in v:
        return "hybrid"
    if "remote" in v:
        return "remote"
    if any(k in v for k in ("onsite", "on-site", "in office", "in-office", "office")):
        return "onsite"
    return "unstated"


def _provinces_in(text: str) -> set[str]:
    t = text.lower()
    found = set()
    for name, code in CA_PROVINCES.items():
        if re.search(rf"\b{re.escape(name)}\b", t):
            found.add(code)
    for code in re.findall(r"\b(BC|AB|SK|MB|ON|QC|NS|NB|NL|PE)\b", text):
        found.add(code.lower())
    return found


def _home_province(profile: Profile) -> str | None:
    p = _provinces_in(profile.constraints.home_location)
    return next(iter(p), None)


def location_gate(facts: PostingFacts, profile: Profile) -> GateResult:
    arr = _norm_arrangement(facts.work_arrangement.value)
    loc = facts.eligible_locations.value or ""
    quote = facts.eligible_locations.quote or facts.work_arrangement.quote

    if arr == "unstated" and not loc:
        return GateResult(status="unknown", reason="Posting doesn't say where the role can be done", quote=quote)

    home_prov = _home_province(profile)
    provinces = _provinces_in(loc)
    regions = [r.lower() for r in profile.constraints.eligible_regions]
    region_hit = any(r in loc.lower() for r in regions) or bool(ANYWHERE.search(loc))

    if provinces and home_prov and home_prov not in provinces:
        return GateResult(status="fail", reason=f"Limited to provinces {sorted(provinces)}; candidate is in {home_prov.upper()}", quote=quote)

    if arr in ("hybrid", "onsite"):
        home_hit = profile.constraints.home_location.split(",")[0].strip().lower() in loc.lower()
        if home_hit or (home_prov and home_prov in provinces):
            return GateResult(status="pass", reason=f"{arr} role located near the candidate", quote=quote)
        if not loc:
            return GateResult(status="unknown", reason=f"{arr.capitalize()} role with no stated office location", quote=quote)
        return GateResult(status="fail", reason=f"{arr.capitalize()} role in {loc!r}, not near the candidate", quote=quote)

    # remote or unstated-with-location
    if not loc:
        return GateResult(status="unknown", reason="Remote, but eligible countries/regions not stated", quote=quote)
    home_city = profile.constraints.home_location.split(",")[0].strip().lower()
    if (home_city and home_city in loc.lower()) or (home_prov and home_prov in provinces):
        # e.g. "Based out of Halifax" for a candidate in Halifax: wherever the office is, it's home
        return GateResult(status="pass", reason=f"Located in the candidate's home area ({loc!r})", quote=quote)
    if region_hit:
        return GateResult(status="pass", reason=f"Remote and open to {loc!r}", quote=quote)
    return GateResult(status="fail", reason=f"Remote but limited to {loc!r}", quote=quote)


def office_gate(facts: PostingFacts, profile: Profile) -> GateResult:
    arr = _norm_arrangement(facts.work_arrangement.value)
    q = facts.office_days_per_week.quote or facts.work_arrangement.quote
    max_days = profile.constraints.max_office_days_per_week
    if arr == "remote":
        return GateResult(status="pass", reason="Remote role", quote=q)
    if arr == "onsite":
        days = 5
    else:
        raw = facts.office_days_per_week.value
        m = re.search(r"(\d+(?:\.\d+)?)(?:\s*(?:[-–—]|\bto\b)\s*(\d+(?:\.\d+)?))?", raw or "")
        if arr == "unstated" and not m:
            return GateResult(status="unknown", reason="Work arrangement not stated", quote=q)
        if not m:
            return GateResult(status="unknown", reason="Hybrid with no number of office days", quote=q)
        days = max(float(value) for value in m.groups() if value is not None)
    home_max = profile.constraints.home_city_hybrid_max_office_days_per_week
    if arr == "hybrid" and home_max is not None:
        city = profile.constraints.home_location.split(",")[0].strip()
        location = facts.eligible_locations.value or ""
        if city and re.search(rf"\b{re.escape(city)}\b", location, re.IGNORECASE):
            max_days = home_max
        elif not location.strip() and max_days < days <= home_max:
            return GateResult(status="unknown", reason="Office location needed to check the home-city allowance", quote=q)
    if days > max_days:
        return GateResult(status="fail", reason=f"{days:g} office days/week > max {max_days}", quote=q)
    return GateResult(status="pass", reason=f"{days:g} office days/week within max {max_days}", quote=q)


def comp_gate(facts: PostingFacts, profile: Profile) -> GateResult:
    floor = profile.constraints.comp_floor
    if floor is None:
        return GateResult(status="pass", reason="No compensation floor set")
    if facts.comp_max is None:
        return GateResult(status="unknown", reason="No band posted", quote=facts.comp_quote)
    cur = (facts.comp_currency or profile.constraints.comp_currency).upper()
    top = facts.comp_max
    if cur != profile.constraints.comp_currency.upper():
        if cur == "USD" and profile.constraints.comp_currency.upper() == "CAD":
            top = top * USD_TO_CAD
        else:
            return GateResult(status="unknown", reason=f"Band in {cur}; can't compare", quote=facts.comp_quote)
    if top < floor:
        return GateResult(status="fail", reason=f"Band max ≈{top:,.0f} {profile.constraints.comp_currency} < floor {floor:,.0f}", quote=facts.comp_quote)
    return GateResult(status="pass", reason=f"Band max ≈{top:,.0f} {profile.constraints.comp_currency} ≥ floor", quote=facts.comp_quote)


def avoided_work_gate(facts: PostingFacts, profile: Profile) -> GateResult:
    for req in facts.requirements:
        if not req.must_have:
            continue
        for phrase in profile.avoid_requirements:
            if phrase.lower() in req.text.lower() or phrase.lower() in req.quote.lower():
                return GateResult(status="fail", reason=f"Must-have matches avoided work: {phrase!r}", quote=req.quote)
    return GateResult(status="pass", reason="No must-have matches avoided work")


def run_gates(facts: PostingFacts, profile: Profile) -> dict[str, GateResult]:
    return {
        "location": location_gate(facts, profile),
        "office_days": office_gate(facts, profile),
        "compensation": comp_gate(facts, profile),
        "avoided_work": avoided_work_gate(facts, profile),
    }


def allowed_outcomes(gates: dict[str, GateResult]) -> list[str]:
    """Spec §6 allowed-outcome table."""
    hard = ("location", "office_days")
    soft = ("compensation", "avoided_work")
    if any(gates[g].status == "fail" for g in hard):
        return ["SKIP"]
    if any(gates[g].status == "fail" for g in soft) or any(gates[g].status == "unknown" for g in hard):
        return ["EXPLORE", "SKIP"]
    return ["APPLY", "EXPLORE", "SKIP"]


def nearest_allowed(choice: str, allowed: list[str]) -> str:
    """If the model leaves the allowed set, step toward caution: APPLY -> EXPLORE -> SKIP."""
    if choice in allowed:
        return choice
    order = ["APPLY", "EXPLORE", "SKIP"]
    for o in order[order.index(choice):]:
        if o in allowed:
            return o
    return allowed[-1]


# ---------- priority from the candidate's rubric (D019) ----------
# Computed in code so the same scores always give the same verdict.
TIERS = [(8.0, "Top priority"), (7.5, "Apply"), (6.5, "Selective stretch"), (5.5, "Low priority"), (0.0, "Do not prioritize")]
TIER_ORDER = [t for _, t in TIERS]
TIER_TO_OUTCOME = {"Top priority": "APPLY", "Apply": "APPLY", "Selective stretch": "EXPLORE",
                   "Low priority": "SKIP", "Do not prioritize": "SKIP"}
ATTAINABILITY_FLOOR = 4  # at or below this, a strong-fit role is a stretch, not an Apply


def job_match(scores: list[int]) -> tuple[int, float]:
    """Total /110 and Job Match /10 (plain average of the 11 expectation scores)."""
    total = sum(scores)
    return total, round(total / len(scores), 1) if scores else 0.0


def priority_tier(match: float, central_dealbreakers: list[str], attainability: int) -> tuple[str, list[str]]:
    """Tier from Job Match, then caps. Returns (tier, reasons for any cap)."""
    tier = next(t for threshold, t in TIERS if match >= threshold)
    reasons = [f"Job Match {match}/10 → {tier}"]

    def cap(at: str, why: str):
        nonlocal tier
        if TIER_ORDER.index(tier) < TIER_ORDER.index(at):
            tier = at
            reasons.append(f"capped at {at}: {why}")

    if central_dealbreakers:
        cap("Low priority", "central dealbreaker (" + "; ".join(central_dealbreakers[:2]) + ")")
    if attainability <= ATTAINABILITY_FLOOR:
        cap("Selective stretch", f"attainability {attainability}/10")
    return tier, reasons


# ---------- no Skip on unknowns alone (D026) ----------
LEGACY_UNKNOWN_IF_CONFIRMED = 8
UNKNOWN_IF_CONFIRMED = 10


def expectation_points(rating: float | None) -> int:
    """Convert a rating to points for the existing 0–10 tier rules."""
    return 5 if rating is None else int(rating * 10)


def is_unknown(evidence: str) -> bool:
    """The rubric's wording for an expectation the posting gives no evidence on."""
    return (evidence or "").strip().lower().startswith("not evidenced")


def best_case_match(scores: list[int], unknown: list[bool], confirmed: int = UNKNOWN_IF_CONFIRMED) -> float:
    """Job Match if every unknown expectation checks out."""
    return job_match([confirmed if u else s for s, u in zip(scores, unknown)])[1]


def lift_unknown_skip(implied: str, scores: list[int], unknown: list[bool], central_dealbreakers: list[str],
                      attainability: int, confirmed: int = UNKNOWN_IF_CONFIRMED) -> tuple[str, str | None]:
    """Skip on the evidence, but Explore or better if the unknowns check out -> Explore. Returns (outcome, reason)."""
    if implied != "SKIP" or not any(unknown):
        return implied, None
    best = best_case_match(scores, unknown, confirmed)
    best_tier, _ = priority_tier(best, central_dealbreakers, attainability)
    if TIER_TO_OUTCOME[best_tier] == "SKIP":
        return implied, None
    return "EXPLORE", (f"{sum(unknown)} of {len(scores)} expectations unknown: Job Match up to {best}/10 if they "
                       f"check out → Explore, not Skip")


def recompute_outcome(ev: dict) -> dict:
    """Re-apply the current outcome rules to a saved evaluation, from its saved scores. No model call.
    The tier is recomputed from Job Match and the caps, then D026, then the hard-constraint gates."""
    a = ev["assessment"]
    expectations = a["expectations"]
    has_ratings = bool(expectations) and "rating" in expectations[0]
    if has_ratings:
        scores = [expectation_points(e["rating"]) for e in expectations]
        unknown = [e["rating"] is None for e in expectations]
        confirmed = UNKNOWN_IF_CONFIRMED
    else:
        scores = [e["score"] for e in expectations]
        unknown = [is_unknown(e.get("evidence", "")) for e in expectations]
        confirmed = LEGACY_UNKNOWN_IF_CONFIRMED
    central = [d["flag"] for d in a.get("dealbreakers", []) if d.get("central")]
    total, match = job_match(scores)
    tier, reasons = priority_tier(match, central, a["attainability"])
    implied, lifted = lift_unknown_skip(TIER_TO_OUTCOME[tier], scores, unknown, central, a["attainability"], confirmed)
    final = nearest_allowed(implied, ev["allowed_outcomes"])
    return {**ev, "total": total / 10 if has_ratings else total, "job_match": match, "priority": tier,
            "priority_reasons": reasons + ([lifted] if lifted else []),
            "model_recommendation": implied, "recommendation": final, "overridden": final != implied,
            "unknown_expectations": sum(unknown), "job_match_if_confirmed": best_case_match(scores, unknown, confirmed),
            "lifted_from_skip": bool(lifted)}


def apply_expectation_overrides(ev: dict, ratings: dict[str, float | None], evidence: dict[str, str]) -> dict:
    """Apply owner ratings while retaining the model rating and its evidence."""
    assessment = ev["assessment"]
    expectations = []
    for entry in assessment["expectations"]:
        expectation = dict(entry)
        model_rating = expectation.pop("_model_rating", expectation["rating"])
        model_evidence = expectation.pop("_model_evidence", expectation["evidence"])
        name = expectation["expectation"]
        expectation["rating"] = ratings.get(name, model_rating)
        expectation["evidence"] = evidence.get(name, model_evidence)
        if name in ratings:
            expectation["_model_rating"] = model_rating
        if name in evidence:
            expectation["_model_evidence"] = model_evidence
        expectations.append(expectation)
    updated = recompute_outcome({**ev, "assessment": {**assessment, "expectations": expectations}})
    updated["scores"] = {**updated["scores"], "career_fit": round(updated["job_match"])}
    return updated
