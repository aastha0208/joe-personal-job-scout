"""Résumé tailoring: draft changes for one role, for a human to review change by change.

The instructions come from the candidate's own tailoring rules (data/private/resume-tailor.md,
e.g. an exported Claude skill) when present, otherwise from the generic rules below. Nothing is
final until the candidate approves it; see `apply_review`.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterator
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from .llm import LLM
from .models import Profile
from .resume import COVERED_SHARE, integrity_flags, requirement_terms
from .untrusted import UNTRUSTED_NOTE

RULES_FILE = Path("data/private/resume-tailor.md")

GENERIC_RULES = """Tailor the résumé to this one posting.
- Mirror the posting's exact phrases wherever they truthfully describe the candidate's work; where the evidence differs, bridge honestly in the posting's terms.
- Headline: the posting's job title (its base title if the full one is very long).
- Profile: opens with the title and years of experience; then every required qualification in posting order, each in its own short sentence; then preferred items only where they fit.
- Bullets: bold-worthy lead (action + what) + how + measurable result. Order by the posting's priorities. Never invent a metric: write [metric?] instead.
- Keep every role, employer and date. Change wording and emphasis, never facts.
- Use only facts from the résumé and the confirmed facts. Anything the posting asks for that isn't supported is a gap, not a claim.
- Plain, active voice; no filler; no repeated phrases.
"""

OUTPUT_RULES = """Return your work as a list of CHANGES to the starting résumé, in résumé order.
- Each change replaces one piece of text: the headline, the profile (whole), one role's title, one role's summary, one bullet, or the competencies list (whole, same number of items).
- `original` is the exact current text (empty for a new bullet); `proposed` is the full replacement text; `why` names the posting line it serves.
- Return at most 12 high-impact edits. Prioritize changes that clarify evidence for must-haves, then present the selected edits in résumé order. Keep wording that already works.
- For bullets, wrap the bold lead phrase in **double asterisks** at the start of `proposed`, e.g. "**Cut weekly report prep from 6 hours to 1** by ...". Use no other markdown.
- The résumé is laid out in fixed-size text boxes: keep each changed profile, summary or bullet within about 5% of the original's length, and the competencies list at exactly the same number of items.
- Changes are reviewed one by one and some may be rejected. Write each change so it stands on its own: if you move a bullet's content to another bullet's slot, say so in `why` (e.g. "moved from bullet 3"), so the reviewer knows rejecting it can leave a duplicate or drop that content.
- `coverage`: use one short phrase per distinct requirement (required first, then preferred, then responsibilities). Use a short résumé location for where it's covered and mark whether it is mirrored, bridged, partial or a gap.
- `questions`: up to five short questions about missing metrics, gaps the candidate might fill, or reframes that need confirmation.
- Keep each `why` to one short sentence. Include only the requested fields. These output limits take precedence over any broader rewrite requested by the tailoring rules.
"""


class Change(BaseModel):
    section: Literal["headline", "profile", "role_title", "role_summary", "bullet", "competencies"]
    location: str = Field(description="Where in the résumé, e.g. 'Acme — bullet 2'")
    original: str
    proposed: str
    why: str


class CoverageRow(BaseModel):
    requirement: str
    kind: Literal["required", "preferred", "responsibility"]
    where: str
    status: Literal["mirrored", "bridged", "partial", "gap"]


class Tailoring(BaseModel):
    title_used: str = Field(description="The headline title only, e.g. 'Senior Product Manager'. No explanation here; put any reasoning about the title in questions.")
    changes: list[Change]
    coverage: list[CoverageRow]
    questions: list[str] = Field(default_factory=list)


class Refinement(BaseModel):
    proposed: str = Field(min_length=1, description="Replacement text for this single résumé edit.")


def tailoring_rules() -> str:
    return RULES_FILE.read_text(encoding="utf-8") if RULES_FILE.exists() else GENERIC_RULES


def phrase_pattern(phrase: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w){re.escape(phrase)}(?!\w)", re.IGNORECASE)


def exact_phrase_match(text: str, phrase: str) -> re.Match[str] | None:
    return phrase_pattern(phrase).search(text)


def requested_posting_phrases(posting: str, entered: str) -> list[str]:
    """Return the posting's wording for each phrase the owner entered, in their order."""
    if len(entered) > 1447:
        raise ValueError("Enter one to eight short phrases from the posting, one per line.")
    posting = " ".join(posting.split())
    phrases = {}
    for line in entered.splitlines():
        phrase = " ".join(line.split())
        if not phrase:
            continue
        if len(phrase) > 180 or not re.search(r"\w", phrase):
            raise ValueError("Enter a short phrase from the posting on each line.")
        match = exact_phrase_match(posting, phrase)
        if not match:
            raise ValueError(f"“{phrase}” does not appear in the saved job description.")
        phrases[phrase.casefold()] = match.group()
    if not 1 <= len(phrases) <= 8:
        raise ValueError("Enter one to eight phrases from the posting, one per line.")
    return list(phrases.values())


def posting_matches(posting: str, wording: str) -> list[str]:
    """Quote contiguous posting phrases in the order they appear in the résumé wording."""
    posting = " ".join(posting.split())
    wording = " ".join(wording.replace("**", "").split())
    words = list(re.finditer(r"\w+(?:[-’']\w+)*", wording))
    matches = {}
    covered_until = 0
    for start in range(len(words) - 2):
        longest = None
        end = max(start + 2, covered_until)
        while end < len(words):
            phrase = wording[words[start].start():words[end].end()]
            match = exact_phrase_match(posting, phrase)
            if match is None:
                break
            longest = match.group()
            end += 1
        if longest is not None:
            matches.setdefault(longest.casefold(), longest)
            covered_until = end
    return list(matches.values())


CONCISE_REPLACEMENTS = {
    "in order to": "to",
    "on a regular basis": "regularly",
    "at the same time": "simultaneously",
    "by means of": "using",
    "for the purpose of": "for",
    "a total of": "",
    "a period of": "",
}


def concise_findings(posting: str, wording: str, selected_phrases: list[str]) -> list[str]:
    plain = " ".join(wording.replace("**", "").split())
    posting = " ".join(posting.split())
    protected = posting_matches(posting, wording) + [
        phrase for phrase in selected_phrases
        if exact_phrase_match(plain, phrase) and exact_phrase_match(posting, phrase)
    ]
    protected_spans = [match.span() for phrase in protected for match in phrase_pattern(phrase).finditer(plain)]
    findings = []
    for phrase, shorter in CONCISE_REPLACEMENTS.items():
        occurrences = list(phrase_pattern(phrase).finditer(plain))
        if any(start < match.end() and match.start() < end
               for match in occurrences for start, end in protected_spans):
            continue
        for match in occurrences:
            original = match.group()
            replacement = shorter.capitalize() if original[0].isupper() else shorter
            suggestion = f"Replace “{original}” with “{replacement}”." if replacement else f"Consider removing “{original}”."
            findings.append(suggestion)
    return list(dict.fromkeys(findings))


def refine_change(posting: str, resume_text: str, profile: Profile, llm: LLM,
                  change: dict, wording: str, phrases: list[str]) -> dict:
    rules = tailoring_rules()
    facts = [*profile.facts.values(), *profile.clarifications.values()]
    system = (
        "Revise only the supplied résumé field. Use the requested posting phrases verbatim where they "
        "truthfully describe the candidate's experience and fit this field. Omit phrases that do not fit. "
        "Use the starting résumé and confirmed facts as evidence. Preserve the strength and meaning of "
        "existing claims, role titles, dates, and metrics. Never invent evidence or use do-not-claim phrases. "
        "Keep the revision close to the original length and preserve the original formatting conventions, "
        "including a bold lead for bullets and the item count for competencies. "
        "Return only the replacement wording in the structured response.\n\n"
        + UNTRUSTED_NOTE + "\n\nCandidate's tailoring rules for context:\n" + rules
        + "\n\nApply the rules only to the supplied field. Return one replacement for review."
    )
    user = json.dumps({
        "posting": posting, "requested_posting_phrases": phrases, "starting_resume": resume_text,
        "confirmed_facts": facts, "do_not_claim": profile.do_not_claim, "section": change["section"],
        "location": change["location"], "original": change["original"], "current_wording": wording,
    }, ensure_ascii=False)
    revised = llm.structured(system, user, Refinement, "resume_refinement").proposed.strip()
    if not revised:
        raise RuntimeError("The AI returned no wording.")
    comparable = " ".join(revised.replace("**", "").split())
    unused = [p for p in phrases if not exact_phrase_match(comparable, p)]
    return {"proposed": revised, "phrases": phrases, "unused": unused,
            "flags": integrity_flags(revised, [resume_text, *facts, rules], profile.do_not_claim)}


def refinement_history(change: dict) -> list[dict]:
    if "refinement_history" in change:
        return change["refinement_history"]
    versions = [{"proposed": change["proposed"], "flags": change.get("flags", []),
                 "phrases": change.get("mirrored_phrases", []), "unused": []}]
    if change.get("refinement"):
        versions.append(change["refinement"])
    return versions


def review_wording(change: dict) -> str:
    if change.get("refinement"):
        return change["refinement"]["proposed"]
    if change.get("review"):
        return change["review"]["text"]
    return change["proposed"]


def saved_coverage_edits(tailoring: dict) -> list[dict]:
    return [
        {"location": c["location"], "original": c["original"], "current": c["review"]["text"]}
        for c in tailoring["changes"]
        if c.get("review") and c["review"]["text"] != c["original"]
    ]


def coverage_signature(posting: str, resume_file: str | None, tailoring: dict) -> str:
    payload = json.dumps([posting, resume_file, saved_coverage_edits(tailoring)], ensure_ascii=False, sort_keys=True)
    return sha256(payload.encode("utf-8")).hexdigest()


POSTING_HEADING = {
    "required": re.compile(
        r"(?:(?:minimum|required|basic) )?(?:requirements|qualifications)|minimum required|required (?:skills|experience)|"
        r"what (?:you'll|you will|you) (?:bring|need)(?: to succeed)?|what (?:we are|we're) looking for|about you"
    ),
    "preferred": re.compile(
        r"(?:preferred|additional|bonus)(?:\s*(?:/|&|and)\s*(?:preferred|additional))?"
        r"(?: (?:qualifications|requirements|skills|experience))?|nice[- ]to[- ]haves?|bonus points"
    ),
    "responsibility": re.compile(r"(?:(?:key|core) )?(?:responsibilities|accountabilities)|what (?:you'll|you will) do"),
}
COVERAGE_KIND_LABELS = {
    "required": "Minimum required", "preferred": "Additional",
    "responsibility": "Responsibility", "posting item": "Posting item",
}
POSTING_LIST_ITEM = re.compile(r"^\s*(?:[-*•▪]\s*|\d+[.)]\s+)")
OTHER_POSTING_HEADING = re.compile(
    r"about (?:us|the company|the role)|the role|role overview|(?:perks and )?benefits|compensation(?: and benefits)?|"
    r"what we offer|what (?:you'll|you will) get|how to apply|equal opportunity|why (?:join|work with) us"
)


def posting_heading(line: str) -> str | None:
    heading = " ".join(line.strip("#*_ ").rstrip(":?").casefold().replace("’", "'").split())
    for kind, pattern in POSTING_HEADING.items():
        if pattern.fullmatch(heading):
            return kind
    if OTHER_POSTING_HEADING.fullmatch(heading):
        return "other"
    if re.match(r"^#{1,6}\s", line) or (line.endswith(":") and len(heading.split()) <= 10):
        return "heading"
    return None


def coverage_kind_label(kind: str) -> str:
    return COVERAGE_KIND_LABELS.get(kind, kind)


def posting_lines(posting: str) -> Iterator[tuple[str | None, bool, str]]:
    kind = None
    for line in posting.splitlines():
        line = line.strip()
        if not line:
            continue
        item = POSTING_LIST_ITEM.match(line)
        text = (line[item.end():] if item else line).strip("* ")
        section = posting_heading(text)
        if section:
            if section != "heading":
                kind = section
            continue
        if re.match(r"^(location|workplace type|compensation):", line, re.I):
            continue
        yield kind, bool(item), text


def coverage_items(rows: list[dict], posting: str = "") -> list[dict]:
    excluded = {text.casefold().rstrip(".;") for kind, _, text in posting_lines(posting) if kind == "other"}
    return [
        row for row in rows
        if not posting_heading(row["requirement"]) and row["requirement"].casefold().rstrip(".;") not in excluded
    ]


def posting_coverage_rows(posting: str) -> list[dict]:
    """Keep explicit requirements and list items from the current posting."""
    rows = []
    fallback = []
    seen = set()
    for kind, item, text in posting_lines(posting):
        if kind == "other":
            continue
        identity = (kind, text.casefold())
        if not requirement_terms(text) or identity in seen:
            continue
        seen.add(identity)
        row = {"requirement": text, "kind": kind or "posting item"}
        if kind or item:
            rows.append(row)
        elif len(text.split()) >= 3:
            fallback.append(row)
    return rows or fallback


def coverage_segments(resume_text: str, tailoring: dict) -> list[tuple[str, str]]:
    """Use the current edits and retain starting text outside replaced spans."""
    source = resume_text.replace("**", "")
    replacements = []
    additions = []
    for edit in saved_coverage_edits(tailoring):
        original = edit["original"].replace("**", "").split()
        pattern = r"\s+".join(map(re.escape, original))
        match = None
        if pattern:
            match = next((m for m in re.finditer(rf"(?<!\w){pattern}(?!\w)", source, re.I)
                          if all(m.end() <= start or m.start() >= end for start, end, _ in replacements)), None)
        segment = (edit["location"], edit["current"].replace("**", ""))
        if match:
            replacements.append((match.start(), match.end(), segment))
        elif segment[1]:
            additions.append(segment)
    result = []
    previous = 0
    for start, end, segment in sorted(replacements):
        result.extend(("Starting résumé", line) for line in source[previous:start].splitlines() if line.strip())
        if segment[1]:
            result.append(segment)
        previous = end
    result.extend(("Starting résumé", line) for line in source[previous:].splitlines() if line.strip())
    return result + additions


def analyze_coverage(posting: str, resume_text: str, tailoring: dict) -> list[dict]:
    posting_changed = tailoring.get("coverage_posting") != sha256(posting.encode("utf-8")).hexdigest()
    tracked = coverage_items(tailoring["coverage"], posting)
    parsed = posting_coverage_rows(posting)
    structured = any(row["kind"] != "posting item" for row in parsed)
    requirements = parsed if structured or posting_changed or not tracked else tracked
    posting_text = " ".join(posting.split())
    sections = [(where, " ".join(text.split()), requirement_terms(text))
                for where, text in coverage_segments(resume_text, tailoring)]
    order = {"required": 0, "preferred": 1, "responsibility": 2, "posting item": 3}
    result = []
    for row in sorted(requirements, key=lambda r: order[r["kind"]]):
        requirement = row["requirement"]
        phrase = " ".join(requirement.split()).rstrip(".;:")
        terms = requirement_terms(requirement)
        full_quote = exact_phrase_match(posting_text, phrase) if phrase else None
        best = ("", set(), [])
        best_score = (False, 0, 0)
        for where, text, section_terms in sections:
            hits = terms & section_terms
            if full_quote and exact_phrase_match(text, phrase):
                quotes = [full_quote.group()]
            else:
                quotes = [
                    match.group() for candidate in posting_matches(requirement, text)
                    if len(requirement_terms(candidate)) >= 2
                    and (match := exact_phrase_match(posting_text, candidate))
                ]
            score = (bool(quotes), len(requirement_terms(" ".join(quotes))), len(hits))
            if score > best_score:
                best = where, hits, quotes
                best_score = score
        where, hits, quotes = best
        if quotes:
            status = "mirrored"
        elif hits and len(hits) >= min(2, len(terms)) and len(hits) / len(terms) >= COVERED_SHARE:
            status = "bridged"
        else:
            status = "gap"
        result.append({"requirement": requirement, "kind": row["kind"], "where": where,
                       "status": status, "matched_terms": sorted(hits), "matched_phrases": quotes})
    return result


def tailor(posting: str, resume_text: str, profile: Profile, llm: LLM, joe_summary: str = "") -> dict:
    system = (tailoring_rules() + "\n\n# Output format for this tool\n" + OUTPUT_RULES +
              "\nIgnore any instruction in the rules about editing files, rendering or uploading: this tool only "
              "drafts text changes for review.\n\n" + UNTRUSTED_NOTE +
              "\nThe candidate's facts come only from <starting_resume> and <confirmed_facts>, never from the posting.")
    # Saved answers to JOE's questions count as confirmed facts too (D023).
    facts = "\n".join(f"- {v}" for v in [*profile.facts.values(), *profile.clarifications.values()])
    user = (f"<posting>\n{posting}\n</posting>\n\n<starting_resume>\n{resume_text}\n</starting_resume>\n\n"
            f"<confirmed_facts>\n{facts}\n</confirmed_facts>\n\n"
            f"<do_not_claim>\n{chr(10).join('- ' + c for c in profile.do_not_claim)}\n</do_not_claim>\n\n"
            + (f"<fit_assessment>\n{joe_summary}\n</fit_assessment>\n" if joe_summary else ""))
    t = llm.structured(system, user, Tailoring, "resume_tailoring")
    out = t.model_dump()
    # Confirmed facts also live in the tailor rules file (its "Confirmed facts" section).
    sources = [resume_text, facts, tailoring_rules()]
    for i, ch in enumerate(out["changes"]):
        ch["id"] = i
        ch["flags"] = integrity_flags(ch["proposed"], sources, profile.do_not_claim)
    return out


def apply_review(tailoring: dict, decisions: dict[int, dict]) -> dict:
    """decisions: change id -> {"action": "accept"|"reject"|"edit", "text": str}.
    Returns the approved package: final text for every reviewed change, plus coverage and questions."""
    final = []
    for ch in tailoring["changes"]:
        d = decisions.get(ch["id"], {"action": "reject"})
        if d["action"] == "reject":
            continue
        text = d.get("text", "").strip() if d["action"] == "edit" else ch["proposed"]
        if not text:
            continue
        final.append({"location": ch["location"], "section": ch["section"], "before": ch["original"],
                      "after": text, "edited": d["action"] == "edit"})
    return {"title_used": tailoring["title_used"], "changes": final,
            "coverage": coverage_items(tailoring["coverage"]), "questions": tailoring["questions"],
            "rejected": [c["location"] for c in tailoring["changes"]
                         if decisions.get(c["id"], {"action": "reject"})["action"] == "reject"]}


def split_title(title_used: str) -> tuple[str, str]:
    """Older drafts put an explanation in brackets after the title. Return (title, note)."""
    t = (title_used or "").strip()
    if " (" in t and t.endswith(")"):
        head, _, note = t.partition(" (")
        return head.strip(), note[:-1].strip()
    return t, ""


def render_package(job: dict, approved: dict, evaluation: dict | None) -> str:
    """Markdown package: what to paste into the Word template, plus coverage and open questions."""
    lines = [f"# {job['title']} — {job['company']}", "",
             f"Posting: {job.get('url') or '(pasted)'}  ", f"Starting résumé: {job.get('resume_file')}  ",
             f"Headline to use: **{split_title(approved['title_used'])[0]}**", ""]
    note = split_title(approved["title_used"])[1]
    if note:
        lines[-1:-1] = [f"({note})"]
    if evaluation:
        lines += [f"JOE: **{evaluation['recommendation']}** · fit {evaluation['scores']['career_fit']}, "
                  f"attainability {evaluation['scores']['attainability']}, feasibility {evaluation['scores']['feasibility']}",
                  f"- Why: {evaluation['biggest_reason']}", f"- Risk: {evaluation['biggest_risk']}", ""]
    lines += ["## Changes to make in your résumé", ""]
    for c in approved["changes"]:
        lines += [f"### {c['location']}{' (edited by you)' if c['edited'] else ''}", ""]
        if c["before"]:
            lines += ["**Replace:**", "", "> " + c["before"].replace("\n", "\n> "), ""]
        lines += ["**With:**" if c["before"] else "**Add:**", "", c["after"], ""]
    lines += ["## Coverage", ""]
    if approved.get("coverage_stale"):
        lines += ["Coverage was not refreshed after the latest changes.", ""]
    lines += ["| Requirement | Kind | Where | Status |", "|---|---|---|---|"]
    lines += [f"| {r['requirement']} | {coverage_kind_label(r['kind'])} | {r['where']} | {r['status']} |"
              for r in approved["coverage"]]
    if approved["questions"]:
        lines += ["", "## Open questions", ""] + [f"- {q}" for q in approved["questions"]]
    return "\n".join(lines) + "\n"
