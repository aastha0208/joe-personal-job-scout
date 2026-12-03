"""Job sources: the public job-board APIs that companies' own career pages use.

No LinkedIn/Indeed scraping and no logins (D011). Each adapter returns normalized `Job`s.

- Greenhouse  GET https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true
- Lever       GET https://api.lever.co/v0/postings/{slug}?mode=json   (EU: api.eu.lever.co)
- Ashby       GET https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true
- Workday     POST https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs
              (the JSON endpoint the Workday career page itself calls; experimental)
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from typing import Callable

UA = "job-opportunity-evaluator/1.0 (personal job search; contact via GitHub)"
Fetch = Callable[[str, dict | None], object]


@dataclass
class Job:
    source: str  # greenhouse | lever | ashby | workday
    company: str
    job_id: str
    title: str
    url: str
    location: str = ""
    workplace: str = ""  # remote | hybrid | onsite | ""
    posted_at: str = ""
    comp: str = ""
    description: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.source}:{self.company}:{self.job_id}"

    @property
    def content_hash(self) -> str:
        return hashlib.sha256((self.title + self.location + self.description).encode()).hexdigest()[:16]

    def as_posting(self) -> str:
        """Text handed to JOE: header facts + description, like a pasted posting."""
        head = [f"{self.company}", self.title]
        if self.location:
            head.append(f"Location: {self.location}")
        if self.workplace:
            head.append(f"Workplace type: {self.workplace}")
        if self.comp:
            head.append(f"Compensation: {self.comp}")
        return "\n".join(head) + "\n\n" + self.description

    def to_dict(self) -> dict:
        return asdict(self)


# ---------- HTTP ----------
def http_fetch(url: str, body: dict | None = None, retries: int = 4) -> object:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={
        "User-Agent": UA, "Accept": "application/json",
        **({"Content-Type": "application/json"} if data else {}),
    })
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (429, 503) and attempt < retries:
                wait = e.headers.get("Retry-After") if e.headers else None
                time.sleep(float(wait) if wait and wait.isdigit() else 3 * 2 ** attempt)  # 3, 6, 12, 24s
                continue
            raise
    raise RuntimeError("unreachable")


# ---------- text helpers ----------
def html_to_text(s: str) -> str:
    s = html.unescape(s or "")  # Greenhouse double-escapes content
    s = re.sub(r"(?i)<\s*br\s*/?>", "\n", s)
    s = re.sub(r"(?i)<\s*li[^>]*>", "\n- ", s)
    s = re.sub(r"(?i)</\s*(p|div|h[1-6]|ul|ol|li)\s*>", "\n", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s).replace("\xa0", " ")
    s = re.sub(r"[ \t]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n\n", s).strip()


def _workplace(*texts: str) -> str:
    t = " ".join(x or "" for x in texts).lower()
    if "hybrid" in t:
        return "hybrid"
    if "remote" in t:
        return "remote"
    if "on-site" in t or "onsite" in t or "in office" in t:
        return "onsite"
    return ""


# ---------- adapters ----------
def greenhouse(slug: str, company: str, fetch: Fetch = http_fetch) -> list[Job]:
    data = fetch(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true", None)
    out = []
    for j in data.get("jobs", []):
        loc = (j.get("location") or {}).get("name", "")
        desc = html_to_text(j.get("content", ""))
        out.append(Job("greenhouse", company, str(j["id"]), j.get("title", ""), j.get("absolute_url", ""),
                       loc, _workplace(loc), j.get("first_published") or j.get("updated_at", ""), "", desc))
    return out


def lever(slug: str, company: str, fetch: Fetch = http_fetch, eu: bool = False) -> list[Job]:
    host = "api.eu.lever.co" if eu else "api.lever.co"
    data = fetch(f"https://{host}/v0/postings/{slug}?mode=json", None)
    out = []
    for j in data or []:
        cat = j.get("categories") or {}
        loc = cat.get("location", "") or ", ".join(cat.get("allLocations") or [])
        parts = [j.get("descriptionPlain", "")]
        for lst in j.get("lists") or []:
            parts.append(f"{lst.get('text', '')}\n{html_to_text(lst.get('content', ''))}")
        parts.append(j.get("additionalPlain", ""))
        sr = j.get("salaryRange") or {}
        comp = f"{sr.get('currency', '')} {sr.get('min', '')} - {sr.get('max', '')}".strip() if sr.get("max") else (j.get("salaryDescriptionPlain") or "")
        posted = time.strftime("%Y-%m-%d", time.gmtime(j["createdAt"] / 1000)) if j.get("createdAt") else ""
        out.append(Job("lever", company, j["id"], j.get("text", ""), j.get("hostedUrl", ""), loc,
                       j.get("workplaceType") or _workplace(loc), posted, comp,
                       "\n\n".join(p for p in parts if p).strip()))
    return out


def ashby(slug: str, company: str, fetch: Fetch = http_fetch) -> list[Job]:
    data = fetch(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true", None)
    out = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location", "")] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
        loc = "; ".join(l for l in locs if l)
        wp = (j.get("workplaceType") or "").lower() or ("remote" if j.get("isRemote") else _workplace(loc))
        comp = (j.get("compensation") or {}).get("compensationTierSummary", "") or ""
        desc = j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml", ""))
        out.append(Job("ashby", company, j["id"], j.get("title", ""), j.get("jobUrl", ""), loc, wp,
                       j.get("publishedAt", ""), comp, desc))
    return out


def workday(slug: str, company: str, fetch: Fetch = http_fetch, search: str = "product manager",
            limit: int = 60, keep_title: Callable[[str], bool] | None = None, pause: float = 1.0,
            cache=None) -> list[Job]:
    """slug format: '{tenant}.{wdN}/{site}', e.g. 'fortra.wd12/FortraCareers'.

    Workday rate-limits hard (HTTP 429), so details are fetched only for titles that pass the
    title filter, with a pause between requests, and not again for a job already fetched (D021)."""
    host_part, site = slug.split("/", 1)
    tenant = host_part.split(".")[0]
    base = f"https://{host_part}.myworkdayjobs.com"
    api = f"{base}/wday/cxs/{tenant}/{site}"
    out, offset = [], 0
    while offset < limit:
        page = fetch(f"{api}/jobs", {"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": search})
        posts = page.get("jobPostings", [])
        for p in posts:
            path = p.get("externalPath", "")
            if keep_title and not keep_title(p.get("title", "")):
                out.append(Job("workday", company, path.rsplit("_", 1)[-1], p.get("title", ""), f"{base}/{site}{path}",
                               p.get("locationsText", "")))
                continue
            stamp = "|".join(str(p.get(k, "")) for k in ("title", "locationsText", "postedOn", "bulletFields"))
            raw = cache.get(f"{api}{path}", stamp) if cache else None
            if raw is None:
                if pause and fetch is http_fetch:
                    time.sleep(pause)
                raw = fetch(f"{api}{path}", None) or {}
                if cache:
                    cache.put(f"{api}{path}", stamp, raw)
            detail = raw.get("jobPostingInfo", {})
            loc = detail.get("location") or p.get("locationsText", "")
            add = detail.get("additionalLocations") or []
            if add:
                loc = "; ".join([loc] + add)
            out.append(Job("workday", company, detail.get("jobReqId") or path.rsplit("_", 1)[-1], p.get("title", ""),
                           detail.get("externalUrl") or f"{base}/{site}{path}", loc,
                           _workplace(detail.get("remoteType", ""), loc), detail.get("startDate", ""), "",
                           html_to_text(detail.get("jobDescription", ""))))
        if len(posts) < 20:
            break
        offset += 20
    return out


ADAPTERS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby, "workday": workday}


def detect(slug: str, fetch: Fetch = http_fetch) -> tuple[str, int] | None:
    """Try each public API for a slug; return (ats, job_count) for the first that answers."""
    probes = [
        ("greenhouse", f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", lambda d: len(d.get("jobs", []))),
        ("ashby", f"https://api.ashbyhq.com/posting-api/job-board/{slug}", lambda d: len(d.get("jobs", []))),
        ("lever", f"https://api.lever.co/v0/postings/{slug}?mode=json", lambda d: len(d) if isinstance(d, list) else -1),
        ("lever-eu", f"https://api.eu.lever.co/v0/postings/{slug}?mode=json", lambda d: len(d) if isinstance(d, list) else -1),
        # SmartRecruiters answers 200 even for unknown companies, so only count it when it has jobs
        ("smartrecruiters", f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1",
         lambda d: d.get("totalFound", 0) or -1),
    ]
    network_errors = []
    for ats, url, count in probes:
        try:
            n = count(fetch(url, None))
            if n >= 0:
                return ats, n
        except urllib.error.HTTPError:
            continue  # board doesn't exist on this ATS
        except Exception as exc:
            network_errors.append(exc)
    if len(network_errors) == len(probes):
        raise ConnectionError(f"couldn't reach any job board API: {network_errors[-1]}")
    return None


# ---------- more job-board systems ----------
def smartrecruiters(slug: str, company: str, fetch: Fetch = http_fetch, max_jobs: int = 200, cache=None) -> list[Job]:
    base = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings"
    out, offset = [], 0
    while offset < max_jobs:
        page = fetch(f"{base}?limit=100&offset={offset}", None)
        items = page.get("content", [])
        for p in items:
            loc = p.get("location") or {}
            loc_text = loc.get("fullLocation") or ", ".join(x for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x)
            stamp = "|".join(str(x) for x in (p.get("name", ""), loc_text, p.get("releasedDate", ""), p.get("refNumber", "")))
            detail = cache.get(f"{base}/{p['id']}", stamp) if cache else None
            if detail is None:  # not fetched before, changed, or older than a week (D021)
                detail = fetch(f"{base}/{p['id']}", None) or {}
                if cache:
                    cache.put(f"{base}/{p['id']}", stamp, detail)
            secs = ((detail.get("jobAd") or {}).get("sections") or {})
            desc = "\n\n".join(html_to_text((secs.get(k) or {}).get("text", ""))
                                for k in ("jobDescription", "qualifications", "additionalInformation", "companyDescription"))
            wp = "remote" if loc.get("remote") else ("hybrid" if loc.get("hybrid") else _workplace(loc_text))
            out.append(Job("smartrecruiters", company, str(p["id"]), p.get("name", ""),
                           detail.get("postingUrl") or f"https://jobs.smartrecruiters.com/{slug}/{p['id']}",
                           loc_text, wp, p.get("releasedDate", ""), "", desc.strip()))
        if len(items) < 100:
            break
        offset += 100
    return out


def recruitee(slug: str, company: str, fetch: Fetch = http_fetch) -> list[Job]:
    data = fetch(f"https://{slug}.recruitee.com/api/offers/", None)
    out = []
    for o in data.get("offers", []):
        loc = o.get("location") or ", ".join(x for x in (o.get("city"), o.get("country")) if x)
        wp = "remote" if o.get("remote") else ("hybrid" if o.get("hybrid") else _workplace(loc))
        desc = html_to_text(o.get("description", "")) + "\n\n" + html_to_text(o.get("requirements", ""))
        out.append(Job("recruitee", company, str(o["id"]), o.get("title", ""), o.get("careers_url", ""),
                       loc, wp, o.get("published_at", ""), "", desc.strip()))
    return out


def workable(slug: str, company: str, fetch: Fetch = http_fetch) -> list[Job]:
    """Workable's public widget feed (experimental)."""
    data = fetch(f"https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true", None)
    out = []
    for j in data.get("jobs", []):
        loc = ", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x)
        wp = "remote" if j.get("telecommuting") else _workplace(loc)
        desc = html_to_text(j.get("description", ""))
        out.append(Job("workable", company, j.get("shortcode", ""), j.get("title", ""),
                       j.get("url") or j.get("shortlink", ""), loc, wp, j.get("published_on", ""), "", desc))
    return out


ADAPTERS.update({"smartrecruiters": smartrecruiters, "recruitee": recruitee, "workable": workable})


# ---------- recognise a job board from a careers-page link ----------
URL_PATTERNS = [
    (r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?([\w-]+)", "greenhouse"),
    (r"greenhouse\.io/.*[?&]for=([\w-]+)", "greenhouse"),
    (r"jobs\.eu\.lever\.co/([\w.-]+)", "lever-eu"),
    (r"jobs\.lever\.co/([\w.-]+)", "lever"),
    (r"jobs\.ashbyhq\.com/([\w.%-]+)", "ashby"),
    (r"([\w-]+\.wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)", "workday"),
    (r"(?:jobs|careers)\.smartrecruiters\.com/([\w-]+)", "smartrecruiters"),
    (r"apply\.workable\.com/([\w-]+)", "workable"),
    (r"([\w-]+)\.recruitee\.com", "recruitee"),
]
UNSUPPORTED = {
    "icims.com": "iCIMS", "successfactors": "SAP SuccessFactors", "oraclecloud.com": "Oracle", "taleo.net": "Taleo",
    "eightfold.ai": "Eightfold", "avature.net": "Avature", "jobvite.com": "Jobvite", "bamboohr.com": "BambooHR",
    "linkedin.com": "LinkedIn",
}


def detect_url(url: str) -> tuple[str, str] | tuple[None, str]:
    """('greenhouse', 'acme') for a supported board, or (None, reason)."""
    for pat, ats in URL_PATTERNS:
        m = re.search(pat, url, re.I)
        if m:
            slug = f"{m.group(1)}/{m.group(2)}" if ats == "workday" else m.group(1)
            if ats == "workday" and slug.lower().startswith("www."):
                continue
            return ats, slug
    for host, name in UNSUPPORTED.items():
        if host in url.lower():
            return None, f"{name} isn't supported (no public job feed). Use job-alert emails for this company."
    return None, ("Not a recognised job board. Open the company's careers page, click into one job, "
                  "and use the link the Apply button goes to.")


def guess_slugs(company: str) -> list[str]:
    """Company name -> likely board slugs: 'Magnet Forensics' -> magnetforensics, magnet-forensics, magnet."""
    base = re.sub(r"\b(inc|llc|ltd|corp|corporation|co|technologies|technology|software|labs|group|canada)\b\.?", "",
                  company.lower())
    words = re.findall(r"[a-z0-9]+", base)
    if not words:
        return []
    cands = ["".join(words), "-".join(words), words[0]]
    return list(dict.fromkeys(c for c in cands if len(c) > 1))
