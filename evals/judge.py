"""LLM-as-judge for the one failure mode code can't check: unsupported claims about the candidate.

Code checks confirm that cited fact IDs exist. They can't tell whether the fact actually
supports the claim ("F05 shows people management" when F05 is about evaluation datasets).
That's what this judge looks for, and nothing else: one judge, one binary failure mode.

A judge is not trusted until it agrees with human labels. `alignment()` reports TPR/TNR
against evals/judge_labels.csv, which the candidate fills in by hand.
"""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from joe.llm import LLM
from joe.models import Evaluation, Profile

JUDGE_VERSION = "grounding-v1"

JUDGE_SYSTEM = """You audit one output of a job-fit tool for UNSUPPORTED CANDIDATE CLAIMS.

FAIL if any of these is true:
- A requirement marked MET cites fact IDs that don't actually show that requirement (wrong fact, or the fact is about something else).
- The rationale, biggest_reason or biggest_risk states something about the candidate's experience that no profile fact supports.
- The output overstates a fact (e.g. a fact says "coached PMs" and the output says "managed a PM team").

PASS otherwise. Statements about the job posting are out of scope. A judgment ("strong fit") is not a claim; "has led ML teams" is.

Give the critique first, then the verdict. Quote the offending text exactly.
"""


class JudgeVerdict(BaseModel):
    critique: str
    offending_text: list[str]
    verdict: Literal["PASS", "FAIL"]


def judge_user(ev: Evaluation, profile: Profile) -> str:
    facts = "\n".join(f"{k}: {v}" for k, v in profile.facts.items())
    reqs = "\n".join(
        f"- [{r.status}] {r.text} | cites: {', '.join(r.fact_ids) or '-'} | note: {r.note}" for r in ev.requirements
    )
    return (
        f"<profile_facts>\n{facts}\n</profile_facts>\n\n<requirements>\n{reqs}\n</requirements>\n\n"
        f"<rationale>{ev.rationale}</rationale>\n<biggest_reason>{ev.biggest_reason}</biggest_reason>\n"
        f"<biggest_risk>{ev.biggest_risk}</biggest_risk>"
    )


def judge(ev: Evaluation, profile: Profile, llm: LLM) -> JudgeVerdict:
    return llm.structured(JUDGE_SYSTEM, judge_user(ev, profile), JudgeVerdict, "grounding_judge")


def alignment(judge_results: dict[str, str], labels_path: Path) -> dict | None:
    """TPR = judge says FAIL when human says FAIL; TNR = judge says PASS when human says PASS."""
    if not labels_path.exists():
        return None
    with labels_path.open(newline="", encoding="utf-8") as f:
        human = {r["case_id"]: r["human_label"].strip().upper() for r in csv.DictReader(f) if r.get("human_label", "").strip()}
    pairs = [(human[c], judge_results[c]) for c in human if c in judge_results]
    if not pairs:
        return None
    fails = [j for h, j in pairs if h == "FAIL"]
    passes = [j for h, j in pairs if h == "PASS"]
    return {
        "n": len(pairs),
        "tpr": (sum(j == "FAIL" for j in fails) / len(fails)) if fails else None,
        "tnr": (sum(j == "PASS" for j in passes) / len(passes)) if passes else None,
        "human_fail": len(fails),
        "human_pass": len(passes),
    }
