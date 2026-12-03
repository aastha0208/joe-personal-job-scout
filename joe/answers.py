"""The owner's answers to JOE's questions, remembered across jobs (D023).

Kept in their own file next to the profile (data/private/answers.yaml, git-ignored) so the
hand-written profile is never rewritten. Each answer gets an ID (C01, C02…) and is handed to
JOE and to tailoring as a confirmed fact, through Profile.clarifications.
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path

import yaml

from .models import Profile

MAX_ANSWER = 1500

# "Not sure" is not an answer: saving it would tell JOE the point is settled, when it's still unknown.
_NON_ANSWER = re.compile(r"^\W*(not sure|unsure|don'?t know|do not know|dunno|no idea|idk|n/?a|unknown|tbd|\?+)\W*$", re.I)


def is_answer(text: str) -> bool:
    return bool(text and text.strip()) and not _NON_ANSWER.match(text.strip())


def load_answers(path: str | Path) -> dict[str, dict]:
    p = Path(path)
    if not p.exists():
        return {}
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict) and is_answer(str(v.get("answer", "")))}


def save_answers(path: str | Path, answers: list[tuple[str, str]], job: str = "") -> list[str]:
    """Add (question, answer) pairs; a question answered before gets the new answer. Returns the IDs written."""
    p = Path(path)
    saved = load_answers(p)
    by_question = {v.get("question", "").strip().lower(): k for k, v in saved.items()}
    ids = []
    for question, answer in answers:
        question, answer = question.strip(), answer.strip()[:MAX_ANSWER]
        if not question or not is_answer(answer):
            continue
        key = by_question.get(question.lower())
        if key is None:
            n = max((int(k[1:]) for k in saved if k[:1] == "C" and k[1:].isdigit()), default=0) + 1
            key = f"C{n:02d}"
            by_question[question.lower()] = key
        saved[key] = {"question": question, "answer": answer, "job": job, "date": time.strftime("%Y-%m-%d")}
        ids.append(key)
    if ids:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        text = ("# Your answers to JOE's questions (D023). Safe to edit or delete entries.\n"
                + yaml.safe_dump(saved, sort_keys=True, allow_unicode=True))
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, p)
    return ids


def with_answers(profile: Profile, path: str | Path) -> Profile:
    """The profile plus saved answers as clarifications (confirmed facts JOE can cite by ID)."""
    extra = {k: f"Asked: {v['question']} Answered: {v['answer']}" for k, v in sorted(load_answers(path).items())}
    if not extra:
        return profile
    return profile.model_copy(update={"clarifications": {**profile.clarifications, **extra}})


def load_profile(profile_path: str | Path, answers_path: str | Path | None = None) -> Profile:
    profile = Profile.load(str(profile_path))
    return with_answers(profile, answers_path) if answers_path else profile
