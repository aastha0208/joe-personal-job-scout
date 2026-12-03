"""find -> prefilter -> dedupe -> JOE -> digest."""
from __future__ import annotations

import html
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from ..evaluate import evaluate
from ..llm import LLM
from ..models import Profile
from . import alerts as alerts_mod
from .filters import FilterConfig, prefilter, title_ok
from .sources import ADAPTERS, Fetch, Job, detect, guess_slugs, http_fetch, lever
from .store import Store
from .dedupe import find_same

MIN_DESCRIPTION = 300  # characters; below this JOE has too little to judge


@dataclass
class Company:
    name: str
    ats: str  # greenhouse | lever | lever-eu | ashby | workday
    slug: str


@dataclass
class FinderConfig:
    companies: list[Company]
    filters: FilterConfig
    max_evals_per_run: int = 25
    workday_search: str = "product manager"
    alerts_enabled: bool = False
    alerts_source: str = "gmail"  # gmail | file
    alerts_path: str = "data/examples/alerts"
    alerts_days: int = 14

    @classmethod
    def load(cls, path: str | Path) -> "FinderConfig":
        d = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        return cls(
            companies=[Company(**c) for c in d["companies"]],
            filters=FilterConfig(**d.get("filters", {})),
            max_evals_per_run=d.get("max_evals_per_run", 25),
            workday_search=d.get("workday_search", "product manager"),
            alerts_enabled=(d.get("alerts") or {}).get("enabled", False),
            alerts_source=(d.get("alerts") or {}).get("source", "gmail"),
            alerts_path=(d.get("alerts") or {}).get("path", "data/examples/alerts"),
            alerts_days=(d.get("alerts") or {}).get("days", 14),
        )


@dataclass
class RunResult:
    fetched: int = 0
    passed: int = 0
    new: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    closed: list[str] = field(default_factory=list)
    evaluated: list[str] = field(default_factory=list)
    skipped_evals: list[str] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)
    jobs: dict[str, Job] = field(default_factory=dict)
    eval_off: bool = False
    alert_jobs: int = 0
    alerts_matched: int = 0
    needs_jd: list[str] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)


def followed_companies(cfg: FinderConfig, store: Store) -> list[Company]:
    """D027: the companies in finder.yaml, minus ones switched off in the app, plus ones followed in the app."""
    off = store.unfollowed()
    out = [c for c in cfg.companies if c.name.lower() not in off]
    have = {c.name.lower() for c in out}
    out += [Company(r["name"], r["ats"], r["slug"]) for r in store.followed_in_app() if r["company"] not in have]
    return out


def store_posting(store: Store, key: str) -> str:
    row = store.db.execute("SELECT posting FROM jobs WHERE key=?", (key,)).fetchone()
    return (row[0] if row else "") or ""


def store_company(store: Store, key: str) -> str:
    row = store.db.execute("SELECT company FROM jobs WHERE key=?", (key,)).fetchone()
    return (row[0] if row else "") or ""


def fetch_company(c: Company, fetch: Fetch, workday_search: str, filters: FilterConfig | None = None,
                  cache=None) -> list[Job]:
    if c.ats == "lever-eu":
        return lever(c.slug, c.name, fetch, eu=True)
    if c.ats == "workday":
        keep = (lambda t: title_ok(t, filters)) if filters else None
        return ADAPTERS["workday"](c.slug, c.name, fetch, search=workday_search, keep_title=keep, cache=cache)
    if c.ats == "smartrecruiters":
        return ADAPTERS["smartrecruiters"](c.slug, c.name, fetch, cache=cache)
    return ADAPTERS[c.ats](c.slug, c.name, fetch)


def _track(job: Job, store: Store, cfg: FinderConfig, res: RunResult) -> bool:
    ok, why = prefilter(job, cfg.filters)
    status = store.upsert(job, ok, why)
    if ok:
        res.jobs[job.key] = job
        if status == "new":
            res.new.append(job.key)
        elif status == "changed":
            res.changed.append(job.key)
    return ok


def _resolve_board(company: str, cfg: FinderConfig, store: Store, fetch: Fetch) -> Company | None:
    for c in cfg.companies:
        if c.name.lower() == company.lower():
            return c
    cached = store.board_for(company)
    if cached is not None:
        return Company(company, cached[0], cached[1]) if cached[0] else None
    for slug in guess_slugs(company):
        try:
            hit = detect(slug, fetch)
        except ConnectionError:
            return None  # offline: don't cache a false "no board"
        if hit:
            store.save_board(company, hit[0], slug)
            return Company(company, hit[0], slug)
    store.save_board(company, None, None)
    return None


def default_reader(cfg: FinderConfig):
    if cfg.alerts_source == "file":
        return lambda days, seen_ids: alerts_mod.read_folder(cfg.alerts_path, seen_ids)
    return alerts_mod.read_gmail


def run_alerts(cfg: FinderConfig, store: Store, res: RunResult, fetch: Fetch,
               read_emails=None, log=print) -> None:
    read_emails = read_emails or default_reader(cfg)
    try:
        emails = read_emails(days=cfg.alerts_days, seen_ids=store.seen_email_ids())
    except Exception as exc:
        res.errors["job-alert emails"] = f"{type(exc).__name__}: {exc}"
        log(f"  job-alert emails: ERROR {res.errors['job-alert emails']}")
        return
    board_cache: dict[str, list[Job]] = {}
    for mid, _subject, text in emails:
        found = alerts_mod.parse_linkedin_alert(text, mid)
        res.alert_jobs += len(found)
        for a in found:
            alert_job = a.to_job()
            if not prefilter(alert_job, cfg.filters)[0]:
                store.upsert(alert_job, False, prefilter(alert_job, cfg.filters)[1])
                continue
            board = _resolve_board(a.company, cfg, store, fetch)
            match = None
            if board:
                if board.name not in board_cache:
                    try:
                        board_cache[board.name] = fetch_company(board, fetch, cfg.workday_search,
                                                                cache=store.detail_cache())
                    except Exception as exc:
                        res.errors[f"{board.name} (from alert)"] = f"{type(exc).__name__}: {exc}"
                        board_cache[board.name] = []
                match = alerts_mod.match_on_board(a, board_cache[board.name])
            if match:
                res.alerts_matched += 1
                _track(match, store, cfg, res)
            else:
                _track(alert_job, store, cfg, res)
        store.mark_email_seen(mid, len(found))
    log(f"  job-alert emails: {len(emails)} new emails, {res.alert_jobs} jobs, "
        f"{res.alerts_matched} found on the company's own board")


def run(cfg: FinderConfig, store: Store, profile: Profile | None, llm: LLM | None,
        fetch: Fetch = http_fetch, log=print, read_emails=None) -> RunResult:
    res = RunResult()
    # D036: today's filter settings apply to jobs stored under older ones too
    flipped = store.refilter(lambda j: prefilter(j, cfg.filters))
    if flipped:
        log(f"  re-checked stored jobs with current filters: {sum(not ok for _, ok, _ in flipped)} hidden, "
            f"{sum(bool(ok) for _, ok, _ in flipped)} back")
    cache = store.detail_cache()
    for c in followed_companies(cfg, store):
        try:
            jobs = fetch_company(c, fetch, cfg.workday_search, cfg.filters, cache=cache)
        except Exception as exc:
            res.errors[c.name] = f"{type(exc).__name__}: {exc}"
            log(f"  {c.name}: ERROR {res.errors[c.name]}")
            continue
        res.fetched += len(jobs)
        keys = set()
        n_pass = 0
        for j in jobs:
            keys.add(j.key)
            ok, why = prefilter(j, cfg.filters)
            n_pass += ok
            status = store.upsert(j, ok, why)
            if ok:
                res.jobs[j.key] = j
                if status == "new":
                    res.new.append(j.key)
                elif status == "changed":
                    res.changed.append(j.key)
        res.passed += n_pass
        if not jobs:
            res.errors[c.name] = (f"returned 0 open roles from {c.ats} '{c.slug}'. If the company is hiring, "
                                  f"the board may have moved: run joe detect <a job link>")
            log(f"  {c.name}: WARNING 0 roles returned")
            continue  # don't mark everything closed on an empty response
        res.closed += store.mark_closed(c.name, keys)
        log(f"  {c.name}: {len(jobs)} open, {n_pass} match filters")

    if cache.hits:
        log(f"  reused {cache.hits} saved job descriptions instead of fetching them again")

    if cfg.alerts_enabled:
        run_alerts(cfg, store, res, fetch, read_emails, log)

    # Same job seen twice (reposted under a new ID, on a board and in an alert, or pasted by hand earlier):
    # keep the copy already in the inbox, hide the new one.
    for k in list(res.new):
        same = find_same(store_posting(store, k), store_company(store, k), store.open_with_postings(), exclude={k},
                         title=res.jobs[k].title)
        if same:
            store.mark_duplicate(k, same)
            res.new.remove(k)
            res.duplicates.append(k)
            log(f"  {res.jobs[k].company}: '{res.jobs[k].title}' is the same job as one already in your inbox; skipped")

    # Evaluate only roles seen for the first time in this run (D020). Roles already in the inbox,
    # evaluated or not, are left alone; they can be evaluated one by one from their page.
    queue = [k for k in res.new if store.needs_eval(k)]
    res.needs_jd = [k for k in queue if len(res.jobs[k].description) < MIN_DESCRIPTION]
    queue = [k for k in queue if k not in res.needs_jd]
    if profile is None or llm is None:
        res.skipped_evals = queue
        res.eval_off = True
        return res
    for k in queue:
        if len(res.evaluated) >= cfg.max_evals_per_run:
            res.skipped_evals.append(k)
            continue
        job = res.jobs[k]
        try:
            posting = job.as_posting()
            ev = evaluate(posting, profile, llm)
            # keep the exact text JOE saw, so `joe export-labels` can turn it into an eval case
            store.save_eval(k, ev.recommendation, {**ev.model_dump(), "_posting": posting})
            res.evaluated.append(k)
            log(f"  JOE: {ev.recommendation:7} {job.company} - {job.title}")
        except Exception as exc:
            res.errors[k] = f"{type(exc).__name__}: {exc}"
            log(f"  JOE error on {k}: {res.errors[k]}")
    return res


# ---------- digest ----------
ORDER = {"APPLY": 0, "EXPLORE": 1, "SKIP": 2, None: 3}
COLORS = {"APPLY": "#1f7a4d", "EXPLORE": "#a16207", "SKIP": "#9f1239", None: "#6b6b70"}


def write_digest(res: RunResult, store: Store, out_dir: str | Path) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    keys = list(dict.fromkeys(res.new + res.changed + res.evaluated + res.skipped_evals + res.needs_jd))
    needs_jd = set(res.needs_jd)
    rows = [store.get(k) for k in keys]
    rows = [r for r in rows if r is not None]
    rows.sort(key=lambda r: (ORDER.get(r["recommendation"], 3), r["company"]))
    e = html.escape

    cards = []
    for r in rows:
        rec = r["recommendation"]
        ev = json.loads(r["evaluation"]) if r["evaluation"] else None
        label = rec or ("PASTE JOB DESCRIPTION" if r["key"] in needs_jd else "NOT EVALUATED")
        badge = f'<span class="b" style="background:{COLORS.get(rec)}">{label}</span>'
        body = ""
        if r["key"] in needs_jd:
            body = ('<p class="q">Found via a job alert; the full posting isn\'t on a job board I can read. '
                    'Open the link, copy the description, and paste it into <code>joe serve</code>.</p>')
        if ev:
            s = ev["scores"]
            qs = ev["questions"]["candidate_side"] + ev["questions"]["role_side"]
            tier = f'{e(ev["priority"])} · Job Match {ev["job_match"]}/10 · ' if ev.get("priority") else ""
            body = (f'<div class="s">{tier}fit {s["career_fit"]} · attainability {s["attainability"]} · feasibility {s["feasibility"]}'
                    f' · must-haves {e(ev["coverage"])}</div>'
                    f'<p><b>Why:</b> {e(ev["biggest_reason"])}<br><b>Risk:</b> {e(ev["biggest_risk"])}</p>'
                    + (f'<p class="q"><b>Open questions:</b> {e(" | ".join(qs[:3]))}</p>' if qs else ""))
        cards.append(f'<div class="c">{badge} <a href="{e(r["url"])}">{e(r["title"])}</a>'
                     f'<div class="m">{e(r["company"])} · {e(r["location"] or "location not stated")} · first seen {e(r["first_seen"])}'
                     f' · <code>{e(r["key"])}</code></div>{body}</div>')

    counts = {k: sum(1 for r in rows if r["recommendation"] == k) for k in ("APPLY", "EXPLORE", "SKIP")}
    errs = "".join(f"<li>{e(k)}: {e(v)}</li>" for k, v in res.errors.items())
    page = f"""<!doctype html><meta charset="utf-8"><title>Job digest {time.strftime('%Y-%m-%d')}</title>
<style>body{{font:15px/1.5 system-ui,sans-serif;max-width:860px;margin:32px auto;padding:0 16px;color:#1d1d1f}}
.c{{border:1px solid #e4e4e7;border-radius:10px;padding:14px 16px;margin:12px 0}}.b{{color:#fff;border-radius:99px;padding:2px 10px;font-size:12px;font-weight:600}}
.m,.s,.q{{color:#6b6b70;font-size:13px}}a{{font-weight:600;color:inherit}}code{{font-size:11px}}</style>
<h1>Job digest · {time.strftime('%Y-%m-%d %H:%M')}</h1>
<p>{res.fetched} open roles checked on company boards{f" · {res.alert_jobs} from job-alert emails ({res.alerts_matched} found on the company's own board)" if res.alert_jobs else ""} · {res.passed} match filters · <b>{len(res.new)} new</b>, {len(res.changed)} changed, {len(res.closed)} closed.
APPLY {counts['APPLY']} · EXPLORE {counts['EXPLORE']} · SKIP {counts['SKIP']}{(f" · AI evaluation switched off (dry run)" if res.eval_off else f" · {len(res.skipped_evals)} new roles over the per-run cap, not evaluated (use Evaluate on their page)") if res.skipped_evals else ""}</p>
{''.join(cards) or '<p>Nothing new since the last run.</p>'}
{f'<h3>Errors</h3><ul>{errs}</ul>' if errs else ''}
<p class="m">Record your call to grow the eval set: <code>joe decide &lt;key&gt; APPLY|EXPLORE|SKIP "note"</code></p>"""
    path = out_dir / f"digest-{time.strftime('%Y-%m-%d-%H%M')}.html"
    path.write_text(page, encoding="utf-8")
    return path
