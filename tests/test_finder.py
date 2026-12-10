"""Job finder: adapters on recorded-shape fixtures, prefilter, dedupe, pipeline. No network."""
import copy
import json

from joe.finder.filters import FilterConfig, prefilter
from joe.finder.pipeline import Company, FinderConfig, run, write_digest
from joe.finder.sources import Job, ashby, detect, greenhouse, html_to_text, lever, workday
from joe.finder.store import Store
from joe.llm import ScriptedLLM
from joe.models import Profile

GH = {"jobs": [{
    "id": 101, "title": "Senior Product Manager, AI Platform",
    "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/101",
    "location": {"name": "Remote - Canada"}, "updated_at": "2026-11-28T10:00:00-05:00",
    "content": "&lt;p&gt;Own the &lt;strong&gt;evaluation&lt;/strong&gt; roadmap.&lt;/p&gt;&lt;ul&gt;&lt;li&gt;5+ years PM&lt;/li&gt;&lt;/ul&gt;"
               + "&lt;p&gt;" + "You will define quality bars for AI features and partner with engineering. " * 6 + "&lt;/p&gt;",
}, {
    "id": 102, "title": "Product Marketing Manager", "absolute_url": "u", "location": {"name": "Remote - Canada"},
    "updated_at": "", "content": "",
}, {
    "id": 103, "title": "Product Manager, Payments", "absolute_url": "u", "location": {"name": "Remote - US"},
    "updated_at": "", "content": "",
}]}
LEVER = [{
    "id": "abc-1", "text": "Senior Product Manager, EDR", "hostedUrl": "https://jobs.lever.co/acme/abc-1",
    "categories": {"location": "Canada", "team": "Product", "allLocations": ["Canada"]},
    "workplaceType": "remote", "createdAt": 1764000000000, "descriptionPlain": "Lead detection products.",
    "lists": [{"text": "You have", "content": "<li>7+ years PM</li>"}], "additionalPlain": "Benefits.",
    "salaryRange": {"currency": "CAD", "min": 150000, "max": 190000},
}]
ASHBY = {"jobs": [{
    "id": "as-9", "title": "Staff Product Manager, Trust", "jobUrl": "https://jobs.ashbyhq.com/acme/as-9",
    "location": "Toronto", "secondaryLocations": [{"location": "Remote (Canada)"}], "workplaceType": "Remote",
    "isRemote": True, "publishedAt": "2026-11-20", "descriptionPlain": "Trust and safety for AI agents.",
    "compensation": {"compensationTierSummary": "CA$200K – CA$240K"}, "isListed": True,
}]}


def fake_fetch(routes):
    def f(url, body=None):
        for k, v in routes.items():
            if k in url:
                if isinstance(v, Exception):
                    raise v
                return copy.deepcopy(v)
        raise RuntimeError(f"404 {url}")
    return f


def test_html_to_text_unescapes_greenhouse_content():
    t = html_to_text(GH["jobs"][0]["content"])
    assert "Own the evaluation roadmap." in t and "- 5+ years PM" in t and "<" not in t


def test_greenhouse_adapter():
    jobs = greenhouse("acme", "Acme", fake_fetch({"greenhouse": GH}))
    j = jobs[0]
    assert (j.source, j.job_id, j.location, j.workplace) == ("greenhouse", "101", "Remote - Canada", "remote")
    assert "evaluation roadmap" in j.description


def test_lever_adapter_includes_lists_and_salary():
    j = lever("acme", "Acme", fake_fetch({"lever": LEVER}))[0]
    assert j.workplace == "remote" and j.comp == "CAD 150000 - 190000"
    assert "7+ years PM" in j.description and j.posted_at.startswith("2025")


def test_ashby_adapter_merges_secondary_locations_and_comp():
    j = ashby("acme", "Acme", fake_fetch({"ashbyhq": ASHBY}))[0]
    assert j.location == "Toronto; Remote (Canada)" and j.workplace == "remote" and "CA$200K" in j.comp


def test_workday_adapter_pages_and_details():
    list_page = {"jobPostings": [{"title": "Technical Product Manager - AI", "externalPath": "/job/Canada/TPM-AI_R26-0333",
                                  "locationsText": "Canada"}]}
    detail = {"jobPostingInfo": {"jobReqId": "R26-0333", "location": "Canada", "remoteType": "Remote",
                                 "jobDescription": "<p>Define AI products.</p>", "startDate": "2026-10-01",
                                 "externalUrl": "https://fortra.wd12.myworkdayjobs.com/FortraCareers/job/x"}}
    calls = []

    def f(url, body=None):
        calls.append((url, body))
        return list_page if url.endswith("/jobs") else detail

    j = workday("fortra.wd12/FortraCareers", "Fortra", f)[0]
    assert calls[0][0] == "https://fortra.wd12.myworkdayjobs.com/wday/cxs/fortra/FortraCareers/jobs"
    assert calls[0][1]["searchText"] == "product manager"
    assert (j.job_id, j.workplace, j.description) == ("R26-0333", "remote", "Define AI products.")


def test_detect_tries_boards_in_order():
    assert detect("acme", fake_fetch({"ashbyhq": ASHBY})) == ("ashby", 1)
    assert detect("acme", fake_fetch({"api.lever.co": LEVER})) == ("lever", 1)
    import urllib.error

    def not_found(url, body=None):
        raise urllib.error.HTTPError(url, 404, "nf", None, None)
    assert detect("nope", not_found) is None


CFG = FilterConfig(
    title_include=[r"product (manager|owner|lead)"], title_exclude=[r"product marketing"],
    location_allow=["canada"], location_block=[r"\b(us|usa|united states)\b"], allow_remote=True,
)


def J(title, loc, wp=""):
    return Job("greenhouse", "Acme", "1", title, "u", loc, wp)


def test_prefilter_rules():
    assert prefilter(J("Senior Product Manager", "Remote - Canada"), CFG)[0]
    assert prefilter(J("Senior Product Manager", "Remote (United States | Canada)"), CFG)[0]  # canada wins
    assert not prefilter(J("Senior Product Manager", "Remote - US"), CFG)[0]
    assert prefilter(J("Senior Product Manager", "Remote"), CFG)[0]
    assert not prefilter(J("Senior Product Manager", "San Francisco, CA"), CFG)[0]
    assert not prefilter(J("Product Marketing Manager", "Remote - Canada"), CFG)[0]
    assert not prefilter(J("Software Engineer", "Remote - Canada"), CFG)[0]
    assert prefilter(J("Product Manager", ""), CFG)[0]  # blank location goes to JOE


def test_store_new_seen_changed_closed(tmp_path):
    s = Store(tmp_path / "j.sqlite")
    j = Job("greenhouse", "Acme", "1", "PM", "u", "Canada", description="v1")
    assert s.upsert(j, True, "") == "new"
    assert s.upsert(j, True, "") == "seen"
    j.description = "v2"
    assert s.upsert(j, True, "") == "changed"
    assert s.mark_closed("Acme", set()) == [j.key]
    assert s.record_decision(j.key, "apply", "great fit") and s.get(j.key)["my_decision"] == "APPLY"


def test_all_inbox_promotes_new_and_changed_but_not_unchanged_jobs(tmp_path):
    store = Store(tmp_path / "j.sqlite")
    older = Job("greenhouse", "Acme", "1", "PM", "u", "Canada", description="v1")
    newer = Job("greenhouse", "Acme", "2", "PM", "u", "Canada", description="v1")
    store.upsert(older, True, "ok")
    store.save_eval(older.key, "APPLY", {})
    store.db.execute(
        "UPDATE jobs SET first_seen='2000-01-01 00:00', posting_activity_at=NULL WHERE key=?", (older.key,)
    )
    store.upsert(newer, True, "ok")
    store.upsert(older, True, "ok")
    assert [row["key"] for row in store.inbox()] == [newer.key, older.key]

    store.db.execute(
        "UPDATE jobs SET posting_activity_at='2001-01-01 00:00' WHERE key=?", (newer.key,)
    )
    older.description = "v2"
    store.upsert(older, True, "ok")
    assert [row["key"] for row in store.inbox()] == [older.key, newer.key]


def test_all_inbox_moves_owner_decisions_below_jobs_awaiting_review(tmp_path):
    store = Store(tmp_path / "jobs.sqlite")
    jobs = [Job("greenhouse", "Acme", str(i), "PM", "u", "Canada", description="v1") for i in range(6)]
    for i, job in enumerate(jobs):
        store.upsert(job, True, "ok")
        store.db.execute("UPDATE jobs SET posting_activity_at=? WHERE key=?", (f"2026-12-0{i + 1}", job.key))
    store.save_eval(jobs[2].key, "APPLY", {})
    store.save_eval(jobs[3].key, "SKIP", {})
    store.record_decision(jobs[3].key, "APPLY")
    store.record_decision(jobs[4].key, "EXPLORE")
    store.record_decision(jobs[5].key, "SKIP")

    assert [row["key"] for row in store.inbox()] == [jobs[i].key for i in (1, 0, 2, 5, 4, 3)]


from tests.test_pipeline import ASSESS  # noqa: E402
FACTS = {"title": "Senior PM", "work_arrangement": {"value": "remote", "quote": "Remote - Canada"},
         "eligible_locations": {"value": "Canada", "quote": "Remote - Canada"}}


def test_pipeline_end_to_end(tmp_path):
    cfg = FinderConfig(companies=[Company("Acme", "greenhouse", "acme"), Company("Broken", "ashby", "broken")],
                       filters=CFG, max_evals_per_run=10)
    fetch = fake_fetch({"greenhouse": GH, "ashbyhq": RuntimeError("boom")})
    store = Store(tmp_path / "j.sqlite")
    profile = Profile.load("data/profile.example.yaml")
    llm = ScriptedLLM({"posting_facts": FACTS, "assessment": ASSESS})

    r1 = run(cfg, store, profile, llm, fetch=fetch, log=lambda *_: None)
    assert r1.fetched == 3 and r1.passed == 1  # marketing + US-only filtered out
    assert len(r1.new) == 1 and len(r1.evaluated) == 1 and "Broken" in r1.errors
    assert store.db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
    row = store.get(r1.new[0])
    assert row["recommendation"] == "APPLY"
    assert "evaluation roadmap" in json.loads(row["evaluation"])["_posting"]

    page = write_digest(r1, store, tmp_path / "out").read_text()
    assert "APPLY" in page and "Senior Product Manager, AI Platform" in page and "boom" in page

    r2 = run(cfg, store, profile, llm, fetch=fetch, log=lambda *_: None)
    assert r2.new == [] and r2.evaluated == []  # nothing new -> no model calls
    assert len(llm.calls) == 2  # extract + assess, once


def test_only_new_roles_are_evaluated(tmp_path):
    """Roles already in the inbox (e.g. from a dry run) are not evaluated by later runs; cap applies to new ones."""
    many = {"jobs": [dict(GH["jobs"][0], id=i) for i in range(5)]}
    cfg = FinderConfig(companies=[Company("Acme", "greenhouse", "acme")], filters=CFG, max_evals_per_run=2)
    store = Store(tmp_path / "j.sqlite")
    llm = ScriptedLLM({"posting_facts": FACTS, "assessment": ASSESS})
    profile = Profile.load("data/profile.example.yaml")

    dry = run(cfg, store, None, None, fetch=fake_fetch({"greenhouse": many}), log=lambda *_: None)
    assert len(dry.new) == 5
    again = run(cfg, store, profile, llm, fetch=fake_fetch({"greenhouse": many}), log=lambda *_: None)
    assert again.evaluated == [] and llm.calls == []  # already listed -> left alone

    more = {"jobs": many["jobs"] + [dict(GH["jobs"][0], id=i) for i in range(5, 8)]}
    r = run(cfg, store, profile, llm, fetch=fake_fetch({"greenhouse": more}), log=lambda *_: None)
    assert len(r.new) == 3 and len(r.evaluated) == 2 and len(r.skipped_evals) == 1


def test_workday_fetches_details_only_for_matching_titles():
    listing = {"jobPostings": [
        {"title": "Senior Product Manager, AI", "externalPath": "/job/Canada/SPM_R1", "locationsText": "Canada"},
        {"title": "Account Executive", "externalPath": "/job/Canada/AE_R2", "locationsText": "Canada"},
    ]}
    detail_calls = []

    def f(url, body=None):
        if url.endswith("/jobs"):
            return listing
        detail_calls.append(url)
        return {"jobPostingInfo": {"jobReqId": "R1", "jobDescription": "<p>x</p>"}}

    jobs = workday("acme.wd1/Careers", "Acme", f, keep_title=lambda t: "product" in t.lower())
    assert len(jobs) == 2 and len(detail_calls) == 1 and detail_calls[0].endswith("/job/Canada/SPM_R1")


def test_empty_board_is_flagged_and_nothing_marked_closed(tmp_path):
    store = Store(tmp_path / "j.sqlite")
    cfg = FinderConfig(companies=[Company("Acme", "greenhouse", "acme")], filters=CFG)
    run(cfg, store, None, None, fetch=fake_fetch({"greenhouse": GH}), log=lambda *_: None)
    r = run(cfg, store, None, None, fetch=fake_fetch({"greenhouse": {"jobs": []}}), log=lambda *_: None)
    assert "returned 0 open roles" in r.errors["Acme"] and r.closed == []


def test_seen_job_backfills_missing_posting(tmp_path):
    s = Store(tmp_path / "j.sqlite")
    j = Job("greenhouse", "Acme", "1", "PM", "u", "Canada", description="")
    s.upsert(j, True, "")
    assert s.get(j.key)["posting"] is None
    j.description = "Full description now available."
    j2 = Job("greenhouse", "Acme", "1", "PM", "u", "Canada", description="Full description now available.")
    s.db.execute("UPDATE jobs SET content_hash=? WHERE key=?", (j2.content_hash, j2.key)); s.db.commit()
    assert s.upsert(j2, True, "") == "seen" and "Full description" in s.get(j2.key)["posting"]


def _posting(company, extra=""):
    body = " ".join(f"Responsibility number {i} for the {company} platform team covering area {i}." for i in range(60))
    return f"At {company}, we build things.\nSenior Product Manager, Platform\n{body}\n{extra}"


def test_same_job_pasted_by_hand_is_not_added_again(tmp_path):
    from joe.finder.dedupe import find_same
    from joe.finder.store import Store
    store = Store(str(tmp_path / "j.sqlite"))
    a = store.add_manual("Acme", "Senior PM", "", "", _posting("Acme"))
    # same text with small edits, no company typed in: matched
    assert find_same(_posting("Acme", "Apply now!"), "", store.open_with_postings()) == a
    # a different job at the same company is not a match
    other = " ".join(f"Totally different duty {i} about billing systems and invoices {i}." for i in range(60))
    assert find_same(other, "Acme", store.open_with_postings()) is None
    # same text but a different, known company is not a match
    assert find_same(_posting("Acme"), "Globex", store.open_with_postings()) is None
    # same shared description, different level: Senior vs Staff are different jobs
    assert find_same(_posting("Acme"), "Acme", store.open_with_postings(), title="Staff PM") is None
    assert find_same(_posting("Acme"), "Acme", store.open_with_postings(), title="Sr. PM") == a


def test_sweep_keeps_board_copy_and_carries_work_over(tmp_path):
    import json
    from joe.finder.store import Store
    store = Store(str(tmp_path / "j.sqlite"))
    m = store.add_manual("Unknown company", "Untitled role", "", "", _posting("Acme"))
    store.save_eval(m, "APPLY", {"recommendation": "APPLY"})
    store.record_decision(m, "APPLY", "great")
    store.db.execute("INSERT INTO jobs (key,company,source,title,url,location,content_hash,first_seen,last_seen,"
                     "prefilter_pass,prefilter_reason,posting,status) VALUES ('greenhouse:Acme:1','Acme','greenhouse',"
                     "'Senior Product Manager','u','Remote','h','2026-01-01 00:00','2026-01-01 00:00',1,'',?,'new')",
                     (_posting("Acme"),))
    store.db.commit()
    assert store.remove_duplicates() == [(m, "greenhouse:Acme:1")]
    keys = [r["key"] for r in store.inbox()]
    assert keys == ["greenhouse:Acme:1"]
    kept = store.db.execute("SELECT * FROM jobs WHERE key='greenhouse:Acme:1'").fetchone()
    assert kept["my_decision"] == "APPLY" and kept["status"] == "pursuing" and json.loads(kept["evaluation"])
    assert store.remove_duplicates() == []  # nothing left to merge


def test_guess_names_from_pasted_text():
    from joe.finder.dedupe import guess_company, guess_title
    text = "At Arctic Wolf, we're on a mission to end cyber risk.\n\nSenior Product Manager - MSP\nAbout the role..."
    assert guess_company(text) == "Arctic Wolf" and guess_title(text) == "Senior Product Manager - MSP"


def test_fill_names_only_replaces_placeholders(tmp_path):
    from joe.finder.store import Store
    store = Store(str(tmp_path / "j.sqlite"))
    k = store.add_manual("Unknown company", "My own title", "", "", _posting("Acme"))
    store.fill_names(k, "Acme", "Senior Product Manager, Platform")
    row = store.db.execute("SELECT company, title FROM jobs WHERE key=?", (k,)).fetchone()
    assert (row["company"], row["title"]) == ("Acme", "My own title")


def test_detail_calls_are_reused_on_rerun(tmp_path):
    """Reuse job details under 30 days old while the listing fields match."""
    from joe.finder.sources import smartrecruiters
    store = Store(tmp_path / "j.sqlite")
    listing = {"content": [{"id": "7", "name": "Senior Product Manager", "releasedDate": "2026-11-20",
                            "location": {"city": "Toronto", "country": "ca", "remote": True}}]}
    detail_calls = []

    def f(url, body=None):
        if "?limit=" in url:
            return listing
        detail_calls.append(url)
        return {"jobAd": {"sections": {"jobDescription": {"text": "<p>Own the roadmap.</p>"}}}}

    cache = store.detail_cache()
    first = smartrecruiters("acme", "Acme", f, cache=cache)
    again = smartrecruiters("acme", "Acme", f, cache=store.detail_cache())
    assert len(detail_calls) == 1 and again[0].description == first[0].description

    listing["content"][0]["name"] = "Principal Product Manager"  # the listing changed: fetch again
    smartrecruiters("acme", "Acme", f, cache=store.detail_cache())
    assert len(detail_calls) == 2

    store.db.execute("UPDATE details SET fetched_at = fetched_at - ?", (29 * 86400,))
    smartrecruiters("acme", "Acme", f, cache=store.detail_cache())
    assert len(detail_calls) == 2

    store.db.execute("UPDATE details SET fetched_at = fetched_at - ?", (86400,))
    smartrecruiters("acme", "Acme", f, cache=store.detail_cache())
    assert len(detail_calls) == 3


def test_workday_reuses_saved_details(tmp_path):
    store = Store(tmp_path / "j.sqlite")
    listing = {"jobPostings": [{"title": "Senior Product Manager, AI", "externalPath": "/job/Canada/SPM_R1",
                                "locationsText": "Canada", "postedOn": "Posted Today"}]}
    detail_calls = []

    def f(url, body=None):
        if url.endswith("/jobs"):
            return listing
        detail_calls.append(url)
        return {"jobPostingInfo": {"jobReqId": "R1", "jobDescription": "<p>x</p>"}}

    for _ in range(2):
        jobs = workday("acme.wd1/Careers", "Acme", f, cache=store.detail_cache())
    assert len(detail_calls) == 1 and jobs[0].job_id == "R1"


def test_inbox_places(tmp_path):
    """D021: Applied wins, then the owner's decision, then JOE's verdict, else New."""
    store = Store(tmp_path / "j.sqlite")
    jobs = [Job("greenhouse", "Acme", str(i), f"PM {i}", "https://x", "Canada") for i in range(5)]
    for j in jobs:
        store.upsert(j, True, "ok")
    store.save_eval(jobs[1].key, "APPLY", {})
    store.save_eval(jobs[2].key, "APPLY", {})
    store.record_decision(jobs[2].key, "SKIP")
    store.save_eval(jobs[3].key, "EXPLORE", {})
    store.record_decision(jobs[4].key, "APPLY")
    store.set_status(jobs[4].key, "applied")
    place = {r["key"]: r["place"] for r in store.inbox()}
    assert [place[j.key] for j in jobs] == ["new", "pursue", "skip", "explore", "applied"]
    assert store.counts() == {"new": 1, "pursue": 1, "skip": 1, "explore": 1, "applied": 1}
    assert [r["key"] for r in store.inbox("skip")] == [jobs[2].key]


# ---------- D027: dismiss and follow ----------
def test_finder_skips_unfollowed_and_checks_app_followed(tmp_path):
    store = Store(tmp_path / "j.sqlite")
    cfg = FinderConfig(companies=[Company("Acme", "greenhouse", "acme"), Company("Beta", "lever", "beta")], filters=CFG)
    calls = []
    inner = fake_fetch({"greenhouse": GH, "lever": LEVER, "ashbyhq": ASHBY})
    def f(url, body=None):
        calls.append(url)
        return inner(url, body)
    store.follow("Beta", False)
    store.follow("Gamma", True, ats="ashby", slug="gamma", added_in_app=True)
    run(cfg, store, None, None, fetch=f, log=lambda *_: None)
    assert any("greenhouse" in u for u in calls) and any("ashbyhq.com" in u and "gamma" in u for u in calls)
    assert not any("lever" in u for u in calls)


def test_inbox_hides_dismissed_and_unfollowed_but_keeps_your_work(tmp_path):
    store = Store(tmp_path / "j.sqlite")
    a1, a2, a3 = (Job("greenhouse", "Acme", str(i), f"PM {i}", "https://x", "Canada") for i in range(3))
    b = Job("greenhouse", "Beta", "9", "PM 9", "https://x", "Canada")
    for j in (a1, a2, a3, b):
        store.upsert(j, True, "ok")
    keys = lambda: {r["key"] for r in store.inbox()}
    store.dismiss(b.key)
    assert b.key not in keys() and [r["key"] for r in store.dismissed()] == [b.key]
    store.dismiss(b.key, undo=True)
    assert b.key in keys() and store.dismissed() == []
    store.record_decision(a2.key, "APPLY")
    store.set_status(a3.key, "applied")
    store.follow("acme", False)
    assert keys() == {b.key, a2.key, a3.key}  # a1 hidden; the one you're pursuing and the applied one stay
    assert sum(store.counts().values()) == 3
    store.follow("Acme", True)
    assert a1.key in keys()
    following, off = store.companies([Company("Acme", "greenhouse", "acme")])
    assert [c["name"] for c in following] == ["Acme"] and following[0]["jobs"] == 3 and off == []


# ---------- D036: location rules match the candidate, and stored jobs are re-checked ----------
HOME = FilterConfig(title_include=CFG.title_include, title_exclude=CFG.title_exclude, location_allow=CFG.location_allow,
                    location_block=CFG.location_block, allow_remote=True, home_province="NS", home_city="Halifax")


def test_location_rules_for_a_nova_scotia_candidate():
    keep = ["Remote - Canada", "Canada", "Remote - US; Remote - Canada", "Canada - Remote (ON, AB, BC, or NS Only)",
            "San Francisco, CA, New York, NY, Portland, OR, or Remote within Canada or United States",
            "Remote - Canada; Waterloo, ON", "Halifax, NS", "Based out of Halifax", "Remote"]
    drop = {"Toronto, Ontario, Canada": "only ON", "Canada-Ontario": "only ON",
            "Bellevue, Washington; Chicago, Illinois; Toronto, Ontario, Canada; Washington, DC": "only ON",
            "Eden Prairie, MN": "in the US (MN)", "Remote - US": "blocked", "Vancouver, BC": "only BC"}
    for loc in keep:
        ok, why = prefilter(J("Senior Product Manager", loc, "remote"), HOME)
        assert ok, (loc, why)
    for loc, reason in drop.items():
        ok, why = prefilter(J("Senior Product Manager", loc, "remote"), HOME)
        assert not ok and reason in why, (loc, why)
    # without a home province, Canadian locations keep the old lenient behaviour
    assert prefilter(J("Senior Product Manager", "Toronto, Ontario, Canada"), CFG)[0]


def test_remote_naming_another_place_and_canadian_cities_d040():
    keep = ["Remote", "Remote, Global", "Remote - Anywhere", "Remote (EST time zone)", "Fully remote",
            "Canada (Remote)", "Toronto; Canada; United States", "Toronto; Vancouver; Remote - Canada; Remote - USA",
            "North America", "Halifax"]
    drop = {"Spain (Remote)": "only in Spain", "Sweden (Remote)": "only in Sweden", "Remote U.S.": "only in U.S",
            "Remote - Brazil": "only in Brazil", "Toronto, Canada": "only ON", "Toronto": "only ON",
            "Toronto; Ottawa": "only ON", "Montréal, Canada": "only QC", "Calgary; Vancouver": "AB, BC"}
    for loc in keep:
        ok, why = prefilter(J("Senior Product Manager", loc, "remote"), HOME)
        assert ok, (loc, why)
    for loc, reason in drop.items():
        ok, why = prefilter(J("Senior Product Manager", loc, "remote"), HOME)
        assert not ok and reason in why, (loc, why)
    # a city abroad that shares a Canadian city's name isn't read as Canadian
    assert "ON" not in prefilter(J("Senior Product Manager", "London (Remote)", "remote"), HOME)[1]


def test_refilter_applies_new_settings_but_keeps_your_work(tmp_path):
    store = Store(tmp_path / "j.sqlite")
    toronto = Job("greenhouse", "Acme", "1", "Senior Product Manager", "u", "Toronto, Ontario, Canada")
    decided = Job("greenhouse", "Acme", "2", "Staff Product Manager", "u", "Toronto, Ontario, Canada")
    remote = Job("greenhouse", "Acme", "3", "Senior Product Manager", "u", "Remote - Canada")
    for j in (toronto, decided, remote):
        store.upsert(j, *prefilter(j, CFG))  # stored under the old, lenient settings
    store.record_decision(decided.key, "APPLY")
    flipped = store.refilter(lambda j: prefilter(j, HOME))
    assert flipped == [(toronto.key, False, "Canada, but only ON (home is NS)")]
    assert {r["key"] for r in store.inbox()} == {decided.key, remote.key}  # your Pursue job stays
    assert store.refilter(lambda j: prefilter(j, HOME)) == []  # nothing changes the second time
