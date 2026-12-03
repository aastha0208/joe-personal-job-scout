"""Does the finder's title filter keep the roles I actually cared about?

Recall over every role title I tracked on my job-search board (data/private/tracked_titles.txt).
A dropped title is a role the finder would never have shown me: the worst kind of miss, because
nothing downstream can recover it.

    python -m evals.filter_recall
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

from joe.finder.filters import FilterConfig


def main(config="data/private/finder.yaml", titles="data/private/tracked_titles.txt") -> int:
    cfg = FilterConfig(**yaml.safe_load(Path(config).read_text(encoding="utf-8"))["filters"])
    names = [t.strip() for t in Path(titles).read_text(encoding="utf-8").splitlines() if t.strip()]
    dropped = [t for t in names
               if not any(re.search(p, t, re.I) for p in cfg.title_include)
               or any(re.search(p, t, re.I) for p in cfg.title_exclude)]
    kept = len(names) - len(dropped)
    print(f"Title filter recall: {kept}/{len(names)} ({kept / len(names):.0%})")
    for t in dropped:
        print(f"  dropped: {t}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
