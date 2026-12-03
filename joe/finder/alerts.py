"""Job-alert emails as a source (D016, D017).

Covers companies whose career portals have no public feed (banks, big consultancies, custom
portals). LinkedIn already emails the matches; this reads those emails.

Two ways in:
- **gmail**: the Gmail API with the `gmail.readonly` scope (D017). Google itself prevents this
  program from sending, deleting or changing anything. One-time sign-in: `joe gmail-login`.
- **file**: a folder of saved alert emails (.txt or .eml). No account needed; used for demos and tests.

Each alert job is then *enriched*: if the company has a supported job board, the full posting is
pulled from there (so JOE has a real description). Otherwise the digest asks the user to paste it.
"""
from __future__ import annotations

import base64
import email
import re
from dataclasses import dataclass
from pathlib import Path

from .sources import Job

LINKEDIN_SENDER = "jobalerts-noreply@linkedin.com"
GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
CLIENT_SECRET = Path("data/private/google_client_secret.json")
SEPARATOR = re.compile(r"^-{10,}\s*$", re.M)
JOB_ID = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(\d+)")
BADGES = re.compile(r"(?i)^(fast growing|top applicant|actively recruiting|this company is actively hiring|"
                    r"apply with resume.*|easy apply|promoted|be an early applicant|\d+ (school|company) alumni?.*|"
                    r"\d+ connections?.*)$")


@dataclass
class AlertJob:
    job_id: str
    title: str
    company: str
    location: str
    message_id: str = ""

    def to_job(self) -> Job:
        return Job("linkedin-alert", self.company, self.job_id, self.title,
                   f"https://www.linkedin.com/jobs/view/{self.job_id}/", self.location)


def parse_linkedin_alert(text: str, message_id: str = "") -> list[AlertJob]:
    """Parse the plain-text part of a LinkedIn job-alert email."""
    out = []
    for block in SEPARATOR.split(text):
        m = JOB_ID.search(block)
        if not m:
            continue
        lines = []
        for line in block.splitlines():
            line = line.strip()
            if line.startswith("View job:"):
                break
            if not line or line.startswith(("See all jobs", "Manage your job alerts", "Your job alert for")):
                continue
            if re.match(r"^\d+ new jobs? match", line) or BADGES.match(line):
                continue
            lines.append(line)
        if len(lines) >= 2:
            out.append(AlertJob(m.group(1), lines[0], lines[1], lines[2] if len(lines) > 2 else "", message_id))
    return out


# ---------- source: Gmail API, read-only ----------
def gmail_credentials(interactive: bool = False):
    """Read-only Gmail credentials, kept in the system credential store (not in files).

    With interactive=True, runs the one-time browser sign-in. The downloaded client file is read once,
    stored in the credential store, and can then be deleted."""
    import json

    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    from ..secrets import GMAIL_CLIENT, GMAIL_TOKEN, get_secret, set_secret

    saved = get_secret(GMAIL_TOKEN)
    creds = Credentials.from_authorized_user_info(json.loads(saved), GMAIL_SCOPES) if saved else None
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            set_secret(GMAIL_TOKEN, creds.to_json())
            return creds
        except Exception:
            pass  # Testing-mode refresh tokens expire after ~7 days
    if not interactive:
        raise RuntimeError("Not signed in to Gmail, or the sign-in expired. Run: joe gmail-login")

    client = get_secret(GMAIL_CLIENT)
    if CLIENT_SECRET.exists():
        client = CLIENT_SECRET.read_text(encoding="utf-8")
        set_secret(GMAIL_CLIENT, client)
    if not client:
        raise RuntimeError(f"Missing {CLIENT_SECRET}. See docs/gmail-setup.md.")
    from google_auth_oauthlib.flow import InstalledAppFlow

    creds = InstalledAppFlow.from_client_config(json.loads(client), GMAIL_SCOPES).run_local_server(port=0)
    set_secret(GMAIL_TOKEN, creds.to_json())
    return creds


def _gmail_text(payload: dict) -> str:
    """Find the text/plain part in a Gmail API message payload."""
    stack = [payload]
    while stack:
        part = stack.pop(0)
        if part.get("mimeType") == "text/plain" and (part.get("body") or {}).get("data"):
            return base64.urlsafe_b64decode(part["body"]["data"] + "==").decode("utf-8", errors="replace")
        stack.extend(part.get("parts") or [])
    return ""


def read_gmail(days: int = 14, seen_ids: set[str] | None = None, service=None) -> list[tuple[str, str, str]]:
    """(message_id, subject, text) for LinkedIn alert emails from the last `days` days."""
    if service is None:
        from googleapiclient.discovery import build

        service = build("gmail", "v1", credentials=gmail_credentials(), cache_discovery=False)
    seen_ids = seen_ids or set()
    q = f"from:{LINKEDIN_SENDER} newer_than:{days}d"
    ids, token = [], None
    while True:
        resp = service.users().messages().list(userId="me", q=q, maxResults=100, pageToken=token).execute()
        ids += [m["id"] for m in resp.get("messages", [])]
        token = resp.get("nextPageToken")
        if not token:
            break
    out = []
    for mid in ids:
        if mid in seen_ids:
            continue
        msg = service.users().messages().get(userId="me", id=mid, format="full").execute()
        headers = {h["name"].lower(): h["value"] for h in (msg.get("payload") or {}).get("headers", [])}
        out.append((mid, headers.get("subject", ""), _gmail_text(msg.get("payload") or {})))
    return out


# ---------- source: a folder of saved alert emails ----------
def read_folder(path: str | Path, seen_ids: set[str] | None = None, **_) -> list[tuple[str, str, str]]:
    seen_ids = seen_ids or set()
    out = []
    for f in sorted(Path(path).glob("*")):
        if f.suffix.lower() not in (".txt", ".eml") or f.name in seen_ids:
            continue
        raw = f.read_text(encoding="utf-8", errors="replace")
        if f.suffix.lower() == ".eml":
            msg = email.message_from_string(raw)
            text = next((p.get_payload(decode=True).decode(p.get_content_charset() or "utf-8", errors="replace")
                         for p in msg.walk() if p.get_content_type() == "text/plain"), "")
            out.append((f.name, msg.get("Subject", ""), text))
        else:
            out.append((f.name, f.stem, raw))
    return out


def _norm_title(t: str) -> str:
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", t.lower())
    t = re.sub(r"\b(sr|senior)\b\.?", "senior", t)
    return " ".join(re.findall(r"[a-z0-9]+", t))


def match_on_board(alert: AlertJob, board_jobs: list[Job]) -> Job | None:
    """Find the alert's job on the company's own board by title (exact, then token overlap)."""
    target = _norm_title(alert.title)
    if not target:
        return None
    best, best_score = None, 0.0
    tset = set(target.split())
    for j in board_jobs:
        cand = _norm_title(j.title)
        if cand == target:
            return j
        cset = set(cand.split())
        score = len(tset & cset) / max(len(tset | cset), 1)
        if score > best_score:
            best, best_score = j, score
    return best if best_score >= 0.8 else None
