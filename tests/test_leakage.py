"""Eval hygiene: my own scoring notes must never leak into the postings the tool sees.

The private dataset was built from job-search cards that mixed the posting text with my
scores and priority calls. If any of that leaks into the input, agreement numbers are
meaningless. This test runs against the private set when it exists, and against the
examples otherwise.
"""
import json
import re
from pathlib import Path

import pytest

LEAK = re.compile(
    r"(?i)(application priority|job match|archetype (fit|match)|career[- ]direction (fit|alignment)|"
    r"attainability\s*\**\s*\d|/110\b|your rationale|resume version|top priority|selective stretch|"
    r"low priority|decided (to )?not to apply)"
)
# Personal words (your name, employers) live in a private, git-ignored file, not in this public test.
PRIVATE_TERMS = Path("data/private/leak_terms.txt")
if PRIVATE_TERMS.exists():
    _words = [w.strip() for w in PRIVATE_TERMS.read_text(encoding="utf-8").splitlines() if w.strip() and not w.startswith("#")]
    if _words:
        LEAK = re.compile(LEAK.pattern[:-1] + "|" + "|".join(re.escape(w) for w in _words) + ")", re.I)


def datasets():
    for p in (Path("data/private/cases.jsonl"), Path("data/examples/cases.jsonl")):
        if p.exists():
            yield p


@pytest.mark.parametrize("path", list(datasets()), ids=str)
def test_no_label_leakage(path):
    leaks = []
    for line in path.read_text(encoding="utf-8").splitlines():
        c = json.loads(line)
        for m in LEAK.finditer(c["posting"]):
            leaks.append(f"{c['id']}: …{c['posting'][max(0, m.start() - 30): m.end() + 30]!r}…")
    assert not leaks, "\n".join(leaks)


@pytest.mark.parametrize("path", list(datasets()), ids=str)
def test_labels_valid(path):
    for line in path.read_text(encoding="utf-8").splitlines():
        assert json.loads(line)["label"] in {"APPLY", "EXPLORE", "SKIP"}
