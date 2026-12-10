"""Résumé files: read them, pick the closest one to a posting, and flag risky claims.

Reads .docx (including text boxes, which many résumé templates use), .md and .txt.
"""
from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree as ET

from werkzeug.utils import secure_filename

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
RESUME_TYPES = (".docx", ".md", ".txt")
STOP = set("""a an and are as at be by for from has have in into is it its of on or our that the their this to we
will with you your who what how all any can more our across about within through over using use used work""".split())


def resume_export_stem(candidate: str, company: str, role: str) -> str:
    role = re.sub(r"\bproduct manager\b", "PM", role, flags=re.IGNORECASE)
    role = re.sub(r"\bsenior\b", "Sr", role, flags=re.IGNORECASE)
    parts = ((candidate, "Resume"), (company, "Company"), (role, "Role"))
    return "_".join(secure_filename(text)[:48].rstrip("_.-") or fallback for text, fallback in parts)


def read_resume(path: str | Path) -> str:
    path = Path(path)
    if path.suffix.lower() != ".docx":
        return path.read_text(encoding="utf-8", errors="replace")
    return read_word_text(path)


def read_word_text(source: Path | BytesIO, *, max_xml_bytes: int | None = None) -> str:
    with zipfile.ZipFile(source) as z:
        if max_xml_bytes is not None and z.getinfo("word/document.xml").file_size > max_xml_bytes:
            raise ValueError("The Word file is too large to read.")
        root = ET.fromstring(z.read("word/document.xml"))
    paras, seen_recent = [], []
    for p in root.iter(f"{W}p"):
        # skip paragraphs that only contain nested text-box paragraphs; their inner paragraphs are visited anyway
        if p.find(f".//{W}txbxContent") is not None:
            continue
        text = "".join(t.text or "" for t in p.iter(f"{W}t")).strip()
        if not text:
            continue
        # Word stores text boxes twice (a modern copy and a fallback); drop the repeated copy
        if text in seen_recent:
            continue
        seen_recent = (seen_recent + [text])[-200:]
        paras.append(text)
    return "\n".join(paras)


def list_resumes(folder: str | Path) -> list[Path]:
    folder = Path(folder)
    if not folder.exists():
        return []
    return sorted(p for p in folder.iterdir() if p.suffix.lower() in RESUME_TYPES and not p.name.startswith("~$"))


def _terms(text: str) -> set[str]:
    words = re.findall(r"[a-z][a-z0-9+#.-]{2,}", text.lower())
    return {w.strip(".-") for w in words if w not in STOP}


@dataclass
class Ranked:
    path: Path
    score: float  # word overlap with the posting (fallback, and tie-breaker)
    covered: list[str] = field(default_factory=list)  # requirements this résumé covers (D030)
    missing: list[str] = field(default_factory=list)
    total: int = 0  # requirements checked; 0 = job not evaluated, word overlap only
    musts_covered: int = 0
    made_for_company: bool = False


# Words that appear in almost every requirement and résumé, so they say nothing about a match (D030).
REQ_FILLER = set("""experience experienced years year ability able strong proven track record skills skill knowledge
understanding excellent working work team teams including include etc good great demonstrated familiarity familiar
expertise deep solid hands-on background plus preferred required requirement must minimum least ideally role
product products manager management""".split())
COVERED_SHARE = 0.5  # a requirement counts as covered when at least half its key words are in the résumé


def requirement_terms(text: str) -> set[str]:
    return _terms(text) - REQ_FILLER


def requirement_coverage(resume_terms: set[str], requirements: list[dict]) -> tuple[list[str], list[str], int]:
    """(covered, missing, must-haves covered) for one résumé. Requirements: [{"text", "must_have"}]."""
    covered, missing, musts = [], [], 0
    for r in requirements:
        key = requirement_terms(r.get("text", ""))
        if not key:
            continue
        hits = len(key & resume_terms)
        # half the key words, and at least two of them (one word alone, e.g. "SaaS", is too weak a signal)
        if hits / len(key) >= COVERED_SHARE and hits >= min(2, len(key)):
            covered.append(r["text"])
            musts += bool(r.get("must_have"))
        else:
            missing.append(r["text"])
    return covered, missing, musts


def rank_resumes(posting: str, company: str, files: list[Path], requirements: list[dict] | None = None) -> list[Ranked]:
    """Closest résumé first (D030). With the job's requirements (from JOE's evaluation): most must-haves
    covered, then most requirements covered, then a file named for the company, then word overlap.
    Without them: word overlap with the posting, plus a bonus for a file named for the company."""
    post = _terms(posting)
    slug = re.sub(r"[^a-z0-9]", "", (company or "").lower())
    out = []
    for f in files:
        try:
            terms = _terms(read_resume(f))
        except Exception:
            continue
        made_for = bool(slug) and slug in re.sub(r"[^a-z0-9]", "", f.stem.lower())
        score = len(post & terms) / max(len(post), 1) + (0.25 if made_for and not requirements else 0)
        r = Ranked(f, round(score, 3), made_for_company=made_for)
        if requirements:
            r.covered, r.missing, r.musts_covered = requirement_coverage(terms, requirements)
            r.total = len(r.covered) + len(r.missing)
        out.append(r)
    return sorted(out, key=lambda r: (-r.musts_covered, -len(r.covered), -r.made_for_company, -r.score))


NEGATION = re.compile(r"\b(no|not|without|lacks?|never|doesn't|does not|isn't|gap)\b")


def count_words(text: str) -> int:
    return sum(any(char.isalnum() for char in word) for word in text.split())


def integrity_flags(proposed: str, sources: list[str], do_not_claim: list[str]) -> list[str]:
    """Cheap, deterministic checks on one proposed piece of text:
    - a number that appears nowhere in the résumé or the confirmed facts (possible invented metric)
    - a phrase from the do-not-claim list, not negated
    """
    flags = []
    source = " ".join(sources)
    for num in sorted(set(re.findall(r"\d[\d,.]*\+?%?", proposed))):
        bare = num.rstrip("+%").rstrip(".,")
        if bare and bare not in source:
            flags.append(f"number “{num}” isn't in your résumé or confirmed facts")
    low = proposed.lower()
    for claim in do_not_claim:
        for m in re.finditer(re.escape(claim.lower()), low):
            if not NEGATION.search(low[max(0, m.start() - 40): m.start()]):
                flags.append(f"mentions “{claim}”, which is on your do-not-claim list")
                break
    return flags
