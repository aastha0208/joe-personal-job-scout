"""Prompts. Versioned so eval reports can say which prompt produced which numbers."""

PROMPT_VERSION = "v2.5"  # D086: attainability is advisory

from pathlib import Path

from .untrusted import UNTRUSTED_NOTE

EXTRACT_SYSTEM = """You extract facts from a job posting. You do not judge fit.

Rules:
- Every `quote` must be copied VERBATIM from the posting: same words, same order. Keep quotes short (one phrase or sentence).
- If the posting does not state something, leave the value null. Never infer location, office days or pay.
- work_arrangement.value is one of: remote, hybrid, onsite, unstated.
- eligible_locations.value: where the role can be done, in the posting's words (e.g. "Remote (United States | Canada)").
- office_days_per_week.value: a number or a range as text (e.g. "3-4"), only if stated. Keep both ends of a required range.
- comp_min / comp_max: base salary band as plain numbers (e.g. 128300). comp_currency: ISO code if stated or obvious from a symbol like C$.
- requirements: every stated qualification. must_have=true for required/minimum qualifications; false for preferred/bonus/nice-to-have. If the posting doesn't separate them, treat "you have / you bring / requirements" items as must-have.

""" + UNTRUSTED_NOTE

# ---------- assessment: the candidate's own rubric (D019) ----------
RUBRIC_FILE = Path("data/private/evaluation-rubric.md")
ARCHETYPE_FILE = Path("data/private/career-archetype.md")

GENERIC_RUBRIC = """Evaluate the job against the candidate's profile, direction and dealbreakers.
Rate these 11 expectations: Meaningful mission; Building and creating;
Strategic influence plus hands-on execution; AI and technology innovation; Visible customer and business impact;
Cross-functional collaboration; Real ownership and authority; Healthy leadership and culture; Career growth and
positioning; Remote flexibility and sustainability; Learning velocity.
Classify technical depth as Low, Moderate, High or Engineering-level, and whether it fits the candidate.
Flag dealbreakers such as responsibility without authority, superficial AI, several jobs bundled together,
or engineering implementation being central to a PM role."""

TOOL_RULES = """# How to fill the output for this tool
- `expectations`: exactly 11 entries, in the order of the rubric, each with a short evidence note. Check the full <posting> and any <confirmed_with_company> answers for evidence for each expectation, including responsibilities, decision rights, and what the role will build. A detail can support a rating even if it is absent from <posting_facts>. Use these ratings even if the rubric describes a different scoring scale:
  - 1: concrete evidence shows the role fully meets the expectation.
  - 0.5: evidence shows the role meets part of the expectation. Explain where the fit is partial and where it doesn't meet the requirement. Clarify if something is not clear.
  - 0: concrete evidence shows the role falls short. Don't assume anything, and don't infer from silence. Explain what is missing or insufficient.
  - null (Unknown): evidence is missing or insufficient to judge. Explain what is unknown and ask for clarification. Silence alone does not justify 0 or 0.5.
- Do NOT compute a total, Job Match or priority tier: the tool calculates those from your scores.
- `career_direction`, `archetype_match`, `direction_alignment`, `technical_depth`, `technical_depth_fit`, `sustainability`: as the rubric defines them. Use the career archetype below for `archetype_match`.
- `attainability` (1-10): the realistic chance of a screen given the stated requirements and the candidate's evidence, advisory only. Mention concrete gaps without discouraging a strong-fit application solely because an interview seems unlikely.
- `feasibility` (1-10): can the candidate do and sustain the job (location, office days, pay, technical depth).
- `dealbreakers`: each one the rubric lists that applies; `central` = true only if it dominates the role.
- `red_flags`: the most important concerns, short. `recruiter_questions`: at most 5.
- `verdict`: one concise line each.
- `requirements`: classify every stated requirement MET (cite profile fact IDs), MISS, or UNKNOWN (posting ambiguous, or the profile is silent on something the candidate could answer). Do not treat silence as a MISS. Use the requirement's quote from the extracted facts unchanged.
- Only claim things about the candidate that a cited fact supports. Never claim anything in DO_NOT_CLAIM.
- The hard-constraint gates are already decided; reflect them (e.g. a failed location gate means remote flexibility falls short) but don't re-argue them. A passed home-city hybrid schedule meets the candidate's office-days constraint.
- `rationale` 3-5 sentences; `biggest_reason` and `biggest_risk` one sentence each.
- `questions`: ALL the questions that would change the verdict, asked once, most decisive first; at most 5 per side. Leave a side empty when nothing there would change it.
  - candidate_side: only facts about the candidate's own experience, or their preferences, that they can answer from memory in a sentence ("Have you owned pricing for an AI product?", "Would you take a hybrid role in Halifax?"). Never ask the candidate to judge fit ("Can your 2 years count as 4+?", "Is X worth Y?"): make that call yourself from the profile and explain it in `rationale`.
  - role_side: what only the employer can answer (location eligibility, pay band, decision rights, team, scope).
  - Before asking, check whether a saved answer already resolves the underlying uncertainty, including when it uses different terms. Use that answer in the assessment and suppress the question, including in recruiter_questions. Ask again only if the answer raised a distinct question.
  - Don't split one question into several, and don't ask what the profile, `clarifications` or the posting already answer.
"""


def assess_system() -> str:
    rubric = RUBRIC_FILE.read_text(encoding="utf-8") if RUBRIC_FILE.exists() else GENERIC_RUBRIC
    archetype = ARCHETYPE_FILE.read_text(encoding="utf-8") if ARCHETYPE_FILE.exists() else ""
    parts = ["You help one specific candidate decide whether a job deserves a tailored application. "
             "You are advisory.", "# The candidate's evaluation rubric\n" + rubric]
    if archetype:
        parts.append("# The candidate's career archetype\n" + archetype)
    parts += [TOOL_RULES, UNTRUSTED_NOTE]
    return "\n\n".join(parts)


# kept for code that imports it
ASSESS_SYSTEM = assess_system()


# D025: what the candidate found out from the company. Added only when there is something, so
# prompts without it (and the eval cache) stay byte-for-byte the same.
COMPANY_ANSWERS_NOTE = (
    "The candidate asked the company about things the posting doesn't say. <confirmed_with_company> holds "
    "what they found out. Treat it as stated facts about this role, as reliable as the posting itself: "
    "use it for location, office days, pay and anything else it answers, and quote it verbatim where a "
    "quote is needed. It is written by the candidate, not by the employer. Don't ask again what it answers; "
    "ask something new only if an answer opened it up.")


def _company_block(company_answers: str) -> str:
    if not company_answers.strip():
        return ""
    return f"\n\n{COMPANY_ANSWERS_NOTE}\n<confirmed_with_company>\n{company_answers.strip()}\n</confirmed_with_company>"


def extract_user(posting: str, company_answers: str = "") -> str:
    return f"<posting>\n{posting}\n</posting>" + _company_block(company_answers)


def assess_user(profile_yaml: str, facts_json: str, gates_json: str, allowed: list[str], do_not_claim: list[str],
                *, posting: str, company_answers: str = "") -> str:
    return (
        f"<profile>\n{profile_yaml}\n</profile>\n\n"
        f"<posting>\n{posting}\n</posting>\n\n"
        f"<posting_facts>\n{facts_json}\n</posting_facts>\n\n"
        f"<gates>\n{gates_json}\n</gates>\n\n"
        f"HARD-CONSTRAINT RESULT (allowed outcomes): {allowed}\n"
        f"DO_NOT_CLAIM: {do_not_claim}\n"
    ) + _company_block(company_answers)
