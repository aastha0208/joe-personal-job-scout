"""Spot the same job appearing twice: pasted by hand after the finder found it, reposted under a new ID,
or found both on a board and in a job alert.

Two postings count as the same job when most of the shorter one's text appears in the longer one
(5-word phrases, so reworded boilerplate doesn't count), and, when both have them, the companies match.
"""
from __future__ import annotations

import re

SAME_JOB = 0.85  # share of the shorter posting's 5-word phrases found in the other
ROLE_WORDS = re.compile(r"\b(manager|director|head|lead|engineer|designer|analyst|scientist|architect|specialist|"
                        r"owner|officer|consultant|strategist|president|vp|principal|staff)\b", re.I)
UNKNOWN = {"", "unknown company", "untitled role"}


def shingles(text: str, n: int = 5) -> set[str]:
    w = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {" ".join(w[i:i + n]) for i in range(max(0, len(w) - n + 1))}


def overlap(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def _same_company(a: str | None, b: str | None) -> bool:
    a, b = (a or "").strip().lower(), (b or "").strip().lower()
    if a in UNKNOWN or b in UNKNOWN:
        return True  # unknown company can't rule it out; the text decides
    return a == b or a in b or b in a


def _title(t: str | None) -> str:
    t = re.sub(r"\bsr\b\.?", "senior", (t or "").lower())
    return " ".join(re.findall(r"[a-z0-9]+", t))


def _same_title(a: str | None, b: str | None) -> bool:
    """Different known titles mean different jobs, even with near-identical text (e.g. Senior vs Staff
    on one shared description). An unknown title can't rule it out."""
    a, b = _title(a), _title(b)
    if not a or not b or a in UNKNOWN or b in UNKNOWN:
        return True
    return a == b or a in b or b in a


def find_same(posting: str, company: str | None, candidates, exclude: set[str] = frozenset(),
              title: str | None = None) -> str | None:
    """candidates: rows with key, company, title, posting. Returns the key of the same job, if any."""
    mine = shingles(posting)
    if len(mine) < 40:
        return None
    best, best_key = 0.0, None
    for r in candidates:
        if (r["key"] in exclude or not r["posting"] or not _same_company(company, r["company"])
                or not _same_title(title, r["title"])):
            continue
        s = overlap(mine, shingles(r["posting"]))
        if s > best:
            best, best_key = s, r["key"]
    return best_key if best >= SAME_JOB else None


def guess_title(posting: str) -> str | None:
    """A short line near the top that reads like a job title."""
    for line in (posting or "").splitlines()[:40]:
        line = line.strip(" \t•*#:-")
        if 6 <= len(line) <= 90 and ROLE_WORDS.search(line) and not line.endswith(".") and line.count(" ") <= 12:
            return line
    return None


def guess_company(posting: str) -> str | None:
    text = posting or ""
    for pat in (r"\bAt ([A-Z][\w&.'-]*(?: [A-Z][\w&.'-]*){0,3}),", r"^About ([A-Z][\w&.'-]*(?: [A-Z][\w&.'-]*){0,3})\s*$",
                r"\bJoin ([A-Z][\w&.'-]*(?: [A-Z][\w&.'-]*){0,3})\b", r"^([A-Z][\w&.'-]*(?: [A-Z][\w&.'-]*){0,2}) is (?:a|an|the) "):
        m = re.search(pat, text, re.M)
        if m and m.group(1).lower() not in ("the", "our", "we", "this", "us", "about us", "the role", "the team"):
            return m.group(1)
    return None
