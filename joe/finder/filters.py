"""Cheap pre-filter before JOE (D012). Purpose: don't spend model calls on obvious non-matches.

Deliberately lenient. It only drops what is clearly irrelevant (wrong title family, or a location
that obviously can't work). Anything borderline goes through to JOE, whose gates decide properly.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .sources import Job


@dataclass
class FilterConfig:
    title_include: list[str] = field(default_factory=list)
    title_exclude: list[str] = field(default_factory=list)
    location_allow: list[str] = field(default_factory=list)  # strong: any hit keeps the job (e.g. canada)
    location_block: list[str] = field(default_factory=list)  # drops the job unless a strong allow term also hits
    allow_remote: bool = True  # plain "remote" keeps the job unless a block term hits ("Remote - US")
    keep_blank_location: bool = True
    home_province: str | None = None  # e.g. "NS": Canadian locations limited to other provinces are dropped (D036)
    home_city: str | None = None  # e.g. "Halifax": always counts as home
    block_us_states: bool = True  # "Eden Prairie, MN" with no Canadian option is dropped (D036)


US_STATE = re.compile(r",\s*(AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|"
                      r"NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\b")  # case-sensitive on purpose


def _canada_ok(loc: str, cfg: FilterConfig) -> tuple[bool | None, str]:
    """D036: does the Canadian part of a listing work for someone in the home province?
    None = no Canadian location named. True = Canada-wide or includes home. False = only other provinces."""
    from ..rules import _provinces_in

    home = (cfg.home_province or "").lower()
    city = (cfg.home_city or "").lower()
    segments = [s for s in re.split(r"[;|]", loc) if s.strip()]
    canadian, others = [], set()
    for seg in segments:
        provs = _provinces_in(seg)
        if not provs and not re.search(r"canada|\bCAN\b", seg, re.I):
            continue
        canadian.append(seg)
        if (city and city in seg.lower()) or (home and home in provs) or not provs:
            return True, seg.strip()
        others |= provs
    if not canadian:
        return None, ""
    return False, ", ".join(sorted(p.upper() for p in others))


def _any(patterns: list[str], text: str) -> str | None:
    for p in patterns:
        if re.search(p, text, re.I):
            return p
    return None


def title_ok(title: str, cfg: FilterConfig) -> bool:
    return (not cfg.title_include or bool(_any(cfg.title_include, title))) and not _any(cfg.title_exclude, title)


def prefilter(job: Job, cfg: FilterConfig) -> tuple[bool, str]:
    if cfg.title_include and not _any(cfg.title_include, job.title):
        return False, "title not in target family"
    hit = _any(cfg.title_exclude, job.title)
    if hit:
        return False, f"title excluded ({hit})"

    loc = f"{job.location} {job.workplace}".strip()
    if not job.location:
        return (True, "no location stated; JOE decides") if cfg.keep_blank_location else (False, "no location")
    if cfg.home_province:
        ok, detail = _canada_ok(job.location, cfg)
        if ok is False:
            return False, f"Canada, but only {detail} (home is {cfg.home_province.upper()})"
        if ok:
            return True, f"location ok (Canada: {detail[:40]})"
    allow = _any(cfg.location_allow, loc)
    if allow:
        return True, f"location ok ({allow})"
    block = _any(cfg.location_block, loc)
    if block:
        return False, f"location blocked ({block})"
    m = US_STATE.search(job.location) if cfg.block_us_states else None
    if m:
        return False, f"location in the US ({m.group(1)})"
    if cfg.allow_remote and re.search(r"remote", loc, re.I):
        return True, "remote, no blocked region named"
    return False, "location not in allowed list"
