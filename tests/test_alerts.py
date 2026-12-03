"""Job-alert emails, link detection and the extra job-board systems. No network, no email account."""
import copy

import base64

from joe.finder.alerts import AlertJob, match_on_board, parse_linkedin_alert, read_folder, read_gmail
from joe.finder.filters import FilterConfig
from joe.finder.pipeline import Company, FinderConfig, run
from joe.finder.sources import Job, detect_url, guess_slugs, recruitee, smartrecruiters
from joe.finder.store import Store

# Same layout as a real LinkedIn alert's plain-text part; companies and IDs are fictional.
ALERT = """Your job alert for "Group Product Manager" OR "Head of Product" in Canada
3 new jobs match your preferences.

Senior Product Manager - AI Agents
Northwind Analytics
Toronto, ON
Fast growing
Apply with resume & profile
View job: https://www.linkedin.com/comm/jobs/view/4000000001/?trackingId=abc&trk=eml

---------------------------------------------------------

Principal Product Manager, Evaluation
Bluefin Bank
Canada

This company is actively hiring
View job: https://www.linkedin.com/comm/jobs/view/4000000002/?trackingId=def

---------------------------------------------------------

Innovation Manager
Some Dealer Group
Canada
View job: https://www.linkedin.com/comm/jobs/view/4000000003/?trackingId=ghi

---------------------------------------------------------

See all jobs on LinkedIn: https://www.linkedin.com/comm/jobs/search-results/?keywords=x
Manage your job alerts: https://www.linkedin.com/comm/jobs/alerts?x
"""


def test_parse_linkedin_alert():
    jobs = parse_linkedin_alert(ALERT, "m1")
    assert [(j.job_id, j.title, j.company, j.location) for j in jobs] == [
        ("4000000001", "Senior Product Manager - AI Agents", "Northwind Analytics", "Toronto, ON"),
        ("4000000002", "Principal Product Manager, Evaluation", "Bluefin Bank", "Canada"),
        ("4000000003", "Innovation Manager", "Some Dealer Group", "Canada"),
    ]
    assert jobs[0].to_job().url == "https://www.linkedin.com/jobs/view/4000000001/"  # tracking stripped


def test_match_on_board():
    a = AlertJob("1", "Sr. Product Manager - AI Agents", "Northwind", "")
    board = [Job("greenhouse", "Northwind", "9", "Senior Product Manager, AI Agents", "u"),
             Job("greenhouse", "Northwind", "8", "Product Designer", "u")]
    assert match_on_board(a, board).job_id == "9"
    assert match_on_board(AlertJob("2", "Head of Sales", "Northwind", ""), board) is None


def test_detect_url():
    assert detect_url("https://job-boards.greenhouse.io/honeycomb/jobs/1") == ("greenhouse", "honeycomb")
    assert detect_url("https://jobs.eu.lever.co/acme/123") == ("lever-eu", "acme")
    assert detect_url("https://acme.wd5.myworkdayjobs.com/en-US/Careers/job/x") == ("workday", "acme.wd5/Careers")
    assert detect_url("https://apply.workable.com/acme/j/ABC/") == ("workable", "acme")
    assert detect_url("https://acme.recruitee.com/o/pm") == ("recruitee", "acme")
    assert detect_url("https://careers-acme.icims.com/jobs/1")[0] is None
    assert detect_url("https://www.acme.com/careers")[0] is None


def test_guess_slugs():
    assert guess_slugs("Magnet Forensics") == ["magnetforensics", "magnet-forensics", "magnet"]
    assert guess_slugs("Docker, Inc") == ["docker"]


def test_smartrecruiters_and_recruitee_adapters():
    sr_list = {"content": [{"id": "77", "name": "Product Manager, AI", "releasedDate": "2026-11-01",
                            "location": {"city": "Toronto", "country": "ca", "remote": True}}]}
    sr_detail = {"postingUrl": "https://jobs.smartrecruiters.com/acme/77",
                 "jobAd": {"sections": {"jobDescription": {"text": "<p>Own AI quality.</p>"},
                                        "qualifications": {"text": "<ul><li>5+ years</li></ul>"}}}}

    def sr_fetch(url, body=None):
        return sr_list if "postings?" in url else sr_detail

    j = smartrecruiters("acme", "Acme", sr_fetch)[0]
    assert (j.job_id, j.workplace, j.url) == ("77", "remote", "https://jobs.smartrecruiters.com/acme/77")
    assert "Own AI quality." in j.description and "5+ years" in j.description

    rc = {"offers": [{"id": 5, "title": "Head of Product", "location": "Halifax, NS", "remote": False, "hybrid": True,
                      "careers_url": "https://acme.recruitee.com/o/head-of-product",
                      "description": "<p>Lead product.</p>", "requirements": "<p>10 years.</p>"}]}
    j = recruitee("acme", "Acme", lambda u, b=None: rc)[0]
    assert j.workplace == "hybrid" and "Lead product." in j.description


CFG = FilterConfig(title_include=[r"product (manager|owner|lead)"], location_allow=["canada", "toronto"],
                   location_block=[r"\b(us|usa)\b"], allow_remote=True)
LONG = "Define how AI agent output quality is measured and improved across the platform. " * 6
BOARD = {"jobs": [{"id": 9, "title": "Senior Product Manager, AI Agents", "absolute_url": "https://gh/9",
                   "location": {"name": "Toronto, ON"}, "updated_at": "", "content": LONG}]}


def test_pipeline_with_alerts(tmp_path):
    """Northwind is found on Greenhouse by slug guess -> full posting. Bluefin Bank has no board ->
    'paste JD'. 'Innovation Manager' fails the title filter. A second run re-reads nothing."""
    def fetch(url, body=None):
        if "greenhouse.io/v1/boards/northwindanalytics/jobs" in url:
            return copy.deepcopy(BOARD)
        import urllib.error
        raise urllib.error.HTTPError(url, 404, "nf", None, None)

    read_calls = []

    def read_emails(days, seen_ids):
        read_calls.append(set(seen_ids))
        return [] if "m1" in seen_ids else [("m1", "alert", ALERT)]

    cfg = FinderConfig(companies=[], filters=CFG, alerts_enabled=True)
    store = Store(tmp_path / "j.sqlite")
    r = run(cfg, store, None, None, fetch=fetch, log=lambda *_: None, read_emails=read_emails)

    assert r.alert_jobs == 3 and r.alerts_matched == 1
    assert "greenhouse:Northwind Analytics:9" in r.jobs  # the board's version, with full description
    assert r.needs_jd == ["linkedin-alert:Bluefin Bank:4000000002"]
    assert store.board_for("Northwind Analytics") == ("greenhouse", "northwindanalytics")
    assert store.board_for("Bluefin Bank") == (None, None)  # cached "no board"

    r2 = run(cfg, store, None, None, fetch=fetch, log=lambda *_: None, read_emails=read_emails)
    assert r2.alert_jobs == 0 and "m1" in read_calls[-1]


def test_alert_errors_dont_stop_the_run(tmp_path):
    def broken(days, seen_ids):
        raise RuntimeError("Set GMAIL_ADDRESS and GMAIL_APP_PASSWORD in .env")

    cfg = FinderConfig(companies=[Company("Acme", "greenhouse", "acme")], filters=CFG, alerts_enabled=True)
    r = run(cfg, Store(tmp_path / "j.sqlite"), None, None, fetch=lambda u, b=None: copy.deepcopy(BOARD),
            log=lambda *_: None, read_emails=broken)
    assert "job-alert emails" in r.errors and r.fetched == 1


def test_read_folder_uses_sample_alerts_and_skips_seen():
    msgs = read_folder("data/examples/alerts")
    assert len(msgs) == 1
    jobs = parse_linkedin_alert(msgs[0][2])
    assert [j.company for j in jobs] == ["Northwind Analytics", "Bluefin Bank", "Some Dealer Group"]
    assert read_folder("data/examples/alerts", seen_ids={msgs[0][0]}) == []


class FakeGmail:
    """Mimics service.users().messages().list/get(...).execute() with two pages."""

    def __init__(self):
        self.listed = []

    def users(self):
        return self

    def messages(self):
        return self

    def list(self, userId, q, maxResults, pageToken=None):
        self.listed.append(q)
        page = {None: {"messages": [{"id": "a"}], "nextPageToken": "p2"}, "p2": {"messages": [{"id": "b"}]}}[pageToken]
        return type("R", (), {"execute": lambda _self: page})()

    def get(self, userId, id, format):
        body = base64.urlsafe_b64encode(ALERT.encode()).decode().rstrip("=")
        msg = {"payload": {"headers": [{"name": "Subject", "value": f"alert {id}"}], "mimeType": "multipart/alternative",
                           "parts": [{"mimeType": "text/html", "body": {"data": ""}},
                                     {"mimeType": "text/plain", "body": {"data": body}}]}}
        return type("R", (), {"execute": lambda _self: msg})()


def test_read_gmail_pages_and_decodes_plain_text():
    svc = FakeGmail()
    out = read_gmail(days=7, seen_ids={"b"}, service=svc)
    assert svc.listed[0] == "from:jobalerts-noreply@linkedin.com newer_than:7d"
    assert [m[0] for m in out] == ["a"]  # "b" already seen
    assert len(parse_linkedin_alert(out[0][2])) == 3


def test_gmail_scope_is_read_only():
    from joe.finder.alerts import GMAIL_SCOPES
    assert GMAIL_SCOPES == ["https://www.googleapis.com/auth/gmail.readonly"]
