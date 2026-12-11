"""Remembers every job seen, so each run only surfaces what's new or changed (D013).

SQLite file, local only. Lives in data/private/ by default (git-ignored).
"""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from .sources import Job

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  key TEXT PRIMARY KEY,
  company TEXT, source TEXT, title TEXT, url TEXT, location TEXT,
  content_hash TEXT,
  first_seen TEXT, last_seen TEXT, closed_at TEXT,
  prefilter_pass INTEGER, prefilter_reason TEXT,
  recommendation TEXT, evaluation TEXT, evaluated_at TEXT,
  my_decision TEXT, my_note TEXT
);
CREATE TABLE IF NOT EXISTS seen_emails (message_id TEXT PRIMARY KEY, seen_at TEXT, jobs INTEGER);
CREATE TABLE IF NOT EXISTS archived_resumes (name TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS boards (company TEXT PRIMARY KEY, ats TEXT, slug TEXT, checked_at TEXT);
CREATE TABLE IF NOT EXISTS details (url TEXT PRIMARY KEY, stamp TEXT, payload TEXT, fetched_at REAL);
CREATE TABLE IF NOT EXISTS follows (company TEXT PRIMARY KEY, name TEXT, ats TEXT, slug TEXT,
  following INTEGER, added_in_app INTEGER, changed_at TEXT);
"""


# Columns added for the end-to-end flow (posting text, status, tailoring). Added in place so
# existing databases keep working.
EXTRA_COLUMNS = {
    "posting": "TEXT", "status": "TEXT DEFAULT 'new'", "resume_file": "TEXT",
    "tailoring": "TEXT", "tailored_at": "TEXT", "approved": "TEXT", "approved_at": "TEXT",
    "export_dir": "TEXT", "applied_at": "TEXT",
    "role_answers": "TEXT",  # D025: what the owner found out from the company, {question: answer}
    "dismissed_at": "TEXT",  # D027: hidden by the owner; kept so the finder doesn't bring it back
    "posting_activity_at": "TEXT",  # D043: first saved or last changed by the finder
    "posting_edited": "INTEGER NOT NULL DEFAULT 0",
    "cover_letter": "TEXT",
}
STATUSES = ("new", "evaluated", "pursuing", "skipped", "tailored", "approved", "applied")

# Inbox tabs (D021): where a job sits. Applied wins; then the owner's decision; then JOE's verdict; else new.
PLACES = ("new", "pursue", "skip", "explore", "applied")
PLACE_SQL = ("CASE WHEN status='applied' THEN 'applied' "
             "WHEN my_decision='APPLY' THEN 'pursue' WHEN my_decision='EXPLORE' THEN 'explore' "
             "WHEN my_decision='SKIP' THEN 'skip' "
             "WHEN recommendation='APPLY' THEN 'pursue' WHEN recommendation='EXPLORE' THEN 'explore' "
             "WHEN recommendation='SKIP' THEN 'skip' ELSE 'new' END")

# D027: what the inbox shows. Dismissed jobs are hidden; so are jobs from companies you stopped following,
# unless you chose Pursue/Explore on them or are tailoring or applied.
# COALESCE: an empty decision or status must read as "not kept", not as unknown (SQL NULL), or NOT KEPT_SQL skips it
KEPT_SQL = ("(COALESCE(my_decision,'') IN ('APPLY','EXPLORE') "
            "OR COALESCE(status,'new') IN ('pursuing','tailored','approved','applied'))")
VISIBLE_SQL = ("prefilter_pass=1 AND closed_at IS NULL AND dismissed_at IS NULL AND (" + KEPT_SQL +
               " OR LOWER(company) NOT IN (SELECT company FROM follows WHERE following=0))")


class Store:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        have = {r[1] for r in self.db.execute("PRAGMA table_info(jobs)")}
        for col, typ in EXTRA_COLUMNS.items():
            if col not in have:
                self.db.execute(f"ALTER TABLE jobs ADD COLUMN {col} {typ}")
        self.db.commit()

    def upsert(self, job: Job, passed: bool, reason: str) -> str:
        """Track a posting, inserting only matches. Returns 'new', 'changed', 'seen' or 'filtered'."""
        now = time.strftime("%Y-%m-%d %H:%M")
        row = self.db.execute("SELECT content_hash FROM jobs WHERE key=?", (job.key,)).fetchone()
        if row is None:
            if not passed:
                return "filtered"
            self.db.execute(
                "INSERT INTO jobs (key,company,source,title,url,location,content_hash,first_seen,last_seen,"
                "prefilter_pass,prefilter_reason,posting,posting_activity_at,status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'new')",
                (job.key, job.company, job.source, job.title, job.url, job.location, job.content_hash, now, now,
                 int(passed), reason, job.as_posting() if job.description else None, datetime.now().isoformat(" ")))
            status = "new"
        elif row["content_hash"] != job.content_hash:
            self.db.execute(
                "UPDATE jobs SET title=?,location=?,content_hash=?,last_seen=?,closed_at=NULL,prefilter_pass=?,"
                "prefilter_reason=?,recommendation=CASE WHEN posting_edited=0 THEN NULL ELSE recommendation END,"
                "evaluation=CASE WHEN posting_edited=0 THEN NULL ELSE evaluation END,"
                "posting=CASE WHEN posting_edited=0 THEN COALESCE(?,posting) ELSE posting END,"
                "posting_activity_at=? WHERE key=?",
                (job.title, job.location, job.content_hash, now, int(passed), reason,
                 job.as_posting() if job.description else None, datetime.now().isoformat(" "), job.key))
            status = "changed"
        else:
            self.db.execute("UPDATE jobs SET last_seen=?, closed_at=NULL, posting=COALESCE(posting, ?) WHERE key=?",
                            (now, job.as_posting() if job.description else None, job.key))
            status = "seen"
        self.db.commit()
        return status

    def mark_closed(self, company: str, open_keys: set[str]) -> list[str]:
        rows = self.db.execute("SELECT key FROM jobs WHERE company=? AND closed_at IS NULL", (company,)).fetchall()
        closed = [r["key"] for r in rows if r["key"] not in open_keys]
        now = time.strftime("%Y-%m-%d %H:%M")
        self.db.executemany("UPDATE jobs SET closed_at=? WHERE key=?", [(now, k) for k in closed])
        self.db.commit()
        return closed

    def needs_eval(self, key: str) -> bool:
        r = self.db.execute("SELECT prefilter_pass, recommendation FROM jobs WHERE key=?", (key,)).fetchone()
        return bool(r and r["prefilter_pass"] and r["recommendation"] is None)

    def save_eval(self, key: str, recommendation: str, evaluation: dict) -> None:
        from ..rules import apply_expectation_overrides

        while True:
            row = self.get(key)
            if row is None:
                return
            if row["posting_edited"] and "_posting" in evaluation and evaluation["_posting"] != row["posting"]:
                return
            previous = json.loads(row["evaluation"]) if row["evaluation"] else {}
            expectations = previous.get("assessment", {}).get("expectations", [])
            ratings = {e["expectation"]: e["rating"] for e in expectations if "_model_rating" in e}
            evidence = {e["expectation"]: e["evidence"] for e in expectations if "_model_evidence" in e}
            result = evaluation
            if (ratings or evidence) and previous.get("_posting") == evaluation.get("_posting"):
                result = apply_expectation_overrides(evaluation, ratings, evidence)
            updated = self.db.execute(
                "UPDATE jobs SET recommendation=?, evaluation=?, evaluated_at=?, "
                "status=CASE WHEN status IN ('new','evaluated') OR status IS NULL THEN 'evaluated' ELSE status END "
                "WHERE key=? AND evaluation IS ? AND posting IS ?",
                (result.get("recommendation", recommendation), json.dumps(result), time.strftime("%Y-%m-%d %H:%M"),
                 key, row["evaluation"], row["posting"]),
            )
            self.db.commit()
            if updated.rowcount:
                return
            latest = self.get(key)
            if latest is None or latest["posting"] != row["posting"]:
                return

    def save_expectation_overrides(self, key: str, saved: str, ratings: dict[str, float | None],
                                   evidence: dict[str, str]) -> bool:
        from ..rules import apply_expectation_overrides

        result = apply_expectation_overrides(json.loads(saved), ratings, evidence)
        updated = self.db.execute(
            "UPDATE jobs SET recommendation=?, evaluation=? WHERE key=? AND evaluation IS ?",
            (result["recommendation"], json.dumps(result), key, saved),
        )
        self.db.commit()
        return bool(updated.rowcount)

    def refilter(self, check) -> list[tuple[str, bool, str]]:
        """D036: re-apply the prefilter to stored, open, finder-found jobs, so changed settings take effect.
        `check(job) -> (ok, reason)`. Never hides a job the owner decided on, is tailoring or applied to.
        Returns (key, now_ok, reason) for jobs whose result changed."""
        import re as _re
        from .sources import Job

        rows = self.db.execute(
            "SELECT key, source, company, title, location, posting, prefilter_pass FROM jobs WHERE closed_at IS NULL "
            "AND source != 'manual' AND COALESCE(prefilter_reason,'') NOT LIKE 'duplicate of%' AND NOT " + KEPT_SQL
        ).fetchall()
        changed = []
        for r in rows:
            wp = _re.search(r"^Workplace type:\s*(.+)$", r["posting"] or "", _re.M)
            ok, why = check(Job(r["source"], r["company"], r["key"], r["title"], "", r["location"] or "",
                                wp.group(1).strip() if wp else ""))
            if bool(ok) != bool(r["prefilter_pass"]):
                changed.append((r["key"], ok, why))
            self.db.execute("UPDATE jobs SET prefilter_pass=?, prefilter_reason=? WHERE key=?", (int(ok), why, r["key"]))
        self.db.commit()
        return changed

    def recompute_outcomes(self) -> list[tuple[str, str, str]]:
        """Re-apply the current outcome rules to every saved evaluation, from saved scores (free, no model call).
        Status, your decision and everything else stay as they are. Returns (key, old, new) for changed verdicts."""
        from ..rules import recompute_outcome

        changed = []
        for r in self.db.execute("SELECT key, recommendation, evaluation FROM jobs WHERE evaluation IS NOT NULL").fetchall():
            ev = json.loads(r["evaluation"])
            if "assessment" not in ev:
                continue
            new = recompute_outcome(ev)
            if new != ev:
                self.db.execute("UPDATE jobs SET recommendation=?, evaluation=? WHERE key=?",
                                (new["recommendation"], json.dumps(new), r["key"]))
                if new["recommendation"] != r["recommendation"]:
                    changed.append((r["key"], r["recommendation"], new["recommendation"]))
        self.db.commit()
        return changed

    # ---- end-to-end flow ----
    def add_manual(self, company: str, title: str, url: str, location: str, posting: str) -> str:
        """A posting pasted by hand. Keyed by content so pasting the same one twice doesn't duplicate it."""
        import hashlib

        key = "manual:" + hashlib.sha256(posting.strip().encode()).hexdigest()[:12]
        now = time.strftime("%Y-%m-%d %H:%M")
        self.db.execute(
            "INSERT OR IGNORE INTO jobs (key,company,source,title,url,location,content_hash,first_seen,last_seen,"
            "prefilter_pass,prefilter_reason,posting,posting_activity_at,status) "
            "VALUES (?,?,?,?,?,?,?,?,?,1,'added by hand',?,?,'new')",
            (key, company, "manual", title, url, location, key[7:], now, now, posting.strip(),
             datetime.now().isoformat(" ")))
        self.db.commit()
        return key

    def set_url(self, key: str, url: str) -> None:
        self.db.execute("UPDATE jobs SET url=? WHERE key=?", (url.strip(), key))
        self.db.commit()

    def set_posting(self, key: str, posting: str) -> None:
        text = posting.strip()
        self.db.execute(
            "UPDATE jobs SET posting=?,posting_edited=1,recommendation=NULL,evaluation=NULL "
            "WHERE key=? AND posting IS NOT ?", (text, key, text)
        )
        self.db.commit()

    def role_answers(self, key: str) -> dict[str, str]:
        """Answers to this job's company questions; 'not sure' ones don't count (they're still unknown)."""
        from ..answers import is_answer

        r = self.db.execute("SELECT role_answers FROM jobs WHERE key=?", (key,)).fetchone()
        saved = json.loads(r["role_answers"]) if r and r["role_answers"] else {}
        return {q: a for q, a in saved.items() if is_answer(a)}

    def save_role_answers(self, key: str, answers: dict[str, str]) -> int:
        """D025: add or replace answers to this job's company questions. Returns how many were given."""
        from ..answers import is_answer

        given = {q.strip(): a.strip()[:1500] for q, a in answers.items() if q.strip() and is_answer(a)}
        if given:
            self.db.execute("UPDATE jobs SET role_answers=? WHERE key=?",
                            (json.dumps({**self.role_answers(key), **given}), key))
            self.db.commit()
        return len(given)

    def set_status(self, key: str, status: str, **fields) -> None:
        assert status in STATUSES, status
        cols = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE jobs SET status=?{', ' + cols if cols else ''} WHERE key=?",
                        (status, *fields.values(), key))
        self.db.commit()

    def save_tailoring(self, key: str, resume_file: str, tailoring: dict) -> None:
        self.db.execute("UPDATE jobs SET resume_file=?, tailoring=?, tailored_at=?, status='tailored' WHERE key=?",
                        (resume_file, json.dumps(tailoring), time.strftime("%Y-%m-%d %H:%M"), key))
        self.db.commit()

    def save_approval(self, key: str, approved: dict, export_dir: str) -> None:
        self.db.execute("UPDATE jobs SET approved=?, approved_at=?, export_dir=?, status='approved' WHERE key=?",
                        (json.dumps(approved), time.strftime("%Y-%m-%d %H:%M"), export_dir, key))
        self.db.commit()

    def save_tailoring_review(self, row: sqlite3.Row, tailoring: dict) -> bool:
        result = self.db.execute(
            "UPDATE jobs SET tailoring=? WHERE key=? AND tailoring=? AND posting IS ? AND resume_file IS ?",
            (json.dumps(tailoring), row["key"], row["tailoring"], row["posting"], row["resume_file"]),
        )
        self.db.commit()
        return result.rowcount == 1

    def save_cover_letter(self, row: sqlite3.Row, letter: dict) -> bool:
        result = self.db.execute(
            "UPDATE jobs SET cover_letter=? WHERE key=? AND cover_letter IS ? AND posting IS ? AND resume_file IS ?",
            (json.dumps(letter), row["key"], row["cover_letter"], row["posting"], row["resume_file"]),
        )
        self.db.commit()
        return result.rowcount == 1

    def inbox(self, place: str | None = None) -> list[sqlite3.Row]:
        q = f"SELECT *, {PLACE_SQL} AS place FROM jobs WHERE {VISIBLE_SQL}"
        args: list = []
        if place:
            q += f" AND {PLACE_SQL}=?"
            args.append(place)
            q += (" ORDER BY CASE recommendation WHEN 'APPLY' THEN 0 WHEN 'EXPLORE' THEN 1 WHEN 'SKIP' THEN 3 ELSE 2 END,"
                  " first_seen DESC")
        else:
            q += (" ORDER BY CASE WHEN my_decision IN ('APPLY','EXPLORE','SKIP') THEN 2"
                  " WHEN evaluation IS NULL THEN 0 ELSE 1 END,"
                  " COALESCE(posting_activity_at, first_seen) DESC, rowid DESC")
        return self.db.execute(q, args).fetchall()

    def counts(self) -> dict[str, int]:
        """Jobs per inbox tab (D021)."""
        rows = self.db.execute(f"SELECT {PLACE_SQL} p, COUNT(*) n FROM jobs WHERE {VISIBLE_SQL} GROUP BY p").fetchall()
        return {r["p"]: r["n"] for r in rows}

    # ---- keeping the inbox tidy (D027) ----
    def dismiss(self, key: str, undo: bool = False) -> None:
        self.db.execute("UPDATE jobs SET dismissed_at=? WHERE key=?",
                        (None if undo else time.strftime("%Y-%m-%d %H:%M"), key))
        self.db.commit()

    def dismissed(self) -> list[sqlite3.Row]:
        return self.db.execute(f"SELECT *, {PLACE_SQL} AS place FROM jobs WHERE dismissed_at IS NOT NULL "
                               "AND prefilter_pass=1 ORDER BY dismissed_at DESC").fetchall()

    def follow(self, name: str, following: bool, ats: str | None = None, slug: str | None = None,
               added_in_app: bool = False) -> None:
        """Follow or stop following a company. Board details are only set when given (adding one in the app)."""
        k = name.strip().lower()
        old = self.db.execute("SELECT * FROM follows WHERE company=?", (k,)).fetchone()
        self.db.execute("INSERT OR REPLACE INTO follows VALUES (?,?,?,?,?,?,?)",
                        (k, name.strip(), ats or (old["ats"] if old else None), slug or (old["slug"] if old else None),
                         int(following), int(added_in_app or bool(old and old["added_in_app"])),
                         time.strftime("%Y-%m-%d %H:%M")))
        self.db.commit()

    def unfollowed(self) -> set[str]:
        return {r[0] for r in self.db.execute("SELECT company FROM follows WHERE following=0")}

    def followed_in_app(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM follows WHERE following=1 AND added_in_app=1 AND ats IS NOT NULL "
                               "ORDER BY name").fetchall()

    def companies(self, configured: list) -> tuple[list[dict], list[dict]]:
        """(following, not following) for the Companies page: configured ones plus ones added in the app."""
        counts = {r[0]: r[1] for r in self.db.execute(
            f"SELECT LOWER(company), COUNT(*) FROM jobs WHERE prefilter_pass=1 AND closed_at IS NULL "
            f"AND dismissed_at IS NULL GROUP BY LOWER(company)")}
        rows = {r["company"]: r for r in self.db.execute("SELECT * FROM follows")}
        out: dict[str, dict] = {}
        for c in configured:
            r = rows.get(c.name.lower())
            out[c.name.lower()] = {"name": c.name, "ats": c.ats, "following": not r or bool(r["following"])}
        for k, r in rows.items():
            if r["added_in_app"] and k not in out:
                out[k] = {"name": r["name"], "ats": r["ats"], "following": bool(r["following"])}
        for k, c in out.items():
            c["jobs"] = counts.get(k, 0)
        everyone = sorted(out.values(), key=lambda c: (-c["jobs"], c["name"].lower()))
        return [c for c in everyone if c["following"]], [c for c in everyone if not c["following"]]

    def record_decision(self, key: str, decision: str, note: str = "") -> bool:
        """Your own call on a surfaced job. These become new eval labels (feedback loop)."""
        status = "skipped" if decision.upper() == "SKIP" else "pursuing"
        cur = self.db.execute("UPDATE jobs SET my_decision=?, my_note=?, "
                              "status=CASE WHEN status IN ('tailored','approved','applied') THEN status ELSE ? END "
                              "WHERE key=?", (decision.upper(), note, status, key))
        self.db.commit()
        return cur.rowcount == 1

    # ---- duplicates ----
    MERGE_FIELDS = ("recommendation", "evaluation", "evaluated_at", "my_decision", "my_note", "resume_file",
                    "tailoring", "tailored_at", "approved", "approved_at", "export_dir", "applied_at", "role_answers",
                    "cover_letter")

    def open_with_postings(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT key, company, title, posting, source, first_seen FROM jobs WHERE prefilter_pass=1 "
                               "AND closed_at IS NULL AND posting IS NOT NULL ORDER BY first_seen, key").fetchall()

    def mark_duplicate(self, key: str, of_key: str) -> None:
        """Hide `key` from the inbox as a copy of `of_key`, carrying over any work done on the copy
        (evaluation, your decision, tailoring) that the kept job doesn't have yet."""
        dup = self.db.execute("SELECT * FROM jobs WHERE key=?", (key,)).fetchone()
        keep = self.db.execute("SELECT * FROM jobs WHERE key=?", (of_key,)).fetchone()
        if dup is None or keep is None or key == of_key:
            return
        moves = {f: dup[f] for f in self.MERGE_FIELDS if dup[f] is not None and keep[f] is None}
        rank = {"new": 0, "evaluated": 1, "skipped": 2, "pursuing": 3, "tailored": 4, "approved": 5, "applied": 6}
        if rank.get(dup["status"] or "new", 0) > rank.get(keep["status"] or "new", 0):
            moves["status"] = dup["status"]
        if moves:
            self.db.execute(f"UPDATE jobs SET {', '.join(f + '=?' for f in moves)} WHERE key=?", (*moves.values(), of_key))
        self.db.execute("UPDATE jobs SET prefilter_pass=0, prefilter_reason=? WHERE key=?", (f"duplicate of {of_key}", key))
        self.db.commit()

    def update_manual_names(self, key: str, title: str, company: str) -> None:
        self.db.execute("UPDATE jobs SET title=?, company=? WHERE key=? AND source='manual'", (title, company, key))
        self.db.commit()

    def fill_names(self, key: str, company: str | None, title: str | None) -> None:
        """Replace 'Unknown company' / 'Untitled role' with what JOE read from the posting."""
        from .dedupe import UNKNOWN

        row = self.db.execute("SELECT company, title FROM jobs WHERE key=?", (key,)).fetchone()
        if row is None:
            return
        if company and (row["company"] or "").strip().lower() in UNKNOWN:
            self.db.execute("UPDATE jobs SET company=? WHERE key=?", (company.strip(), key))
        if title and (row["title"] or "").strip().lower() in UNKNOWN:
            self.db.execute("UPDATE jobs SET title=? WHERE key=?", (title.strip(), key))
        self.db.commit()

    def remove_duplicates(self) -> list[tuple[str, str]]:
        """One-off sweep over the open inbox. The earlier, board-sourced copy is kept; hand-pasted copies go first."""
        from .dedupe import find_same

        rows = sorted(self.open_with_postings(), key=lambda r: (r["source"] == "manual", r["first_seen"] or "", r["key"]))
        kept, merged = [], []
        for r in rows:
            same = find_same(r["posting"], r["company"], kept, title=r["title"])
            if same:
                self.mark_duplicate(r["key"], same)
                merged.append((r["key"], same))
            else:
                kept.append(r)
        return merged

    # ---- job-alert emails ----
    def seen_email_ids(self) -> set[str]:
        return {r[0] for r in self.db.execute("SELECT message_id FROM seen_emails")}

    def mark_email_seen(self, message_id: str, n_jobs: int) -> None:
        self.db.execute("INSERT OR REPLACE INTO seen_emails VALUES (?,?,?)",
                        (message_id, time.strftime("%Y-%m-%d %H:%M"), n_jobs))
        self.db.commit()

    # ---- which job board a company uses (cached, including "none found") ----
    def board_for(self, company: str, max_age_days: int = 14) -> tuple[str | None, str | None] | None:
        r = self.db.execute("SELECT ats, slug, checked_at FROM boards WHERE company=?", (company.lower(),)).fetchone()
        if not r:
            return None
        age = time.time() - time.mktime(time.strptime(r["checked_at"], "%Y-%m-%d %H:%M"))
        if r["ats"] is None and age > max_age_days * 86400:
            return None  # re-check companies that had no board after a while
        return r["ats"], r["slug"]

    def save_board(self, company: str, ats: str | None, slug: str | None) -> None:
        self.db.execute("INSERT OR REPLACE INTO boards VALUES (?,?,?,?)",
                        (company.lower(), ats, slug, time.strftime("%Y-%m-%d %H:%M")))
        self.db.commit()

    # ---- full job details already fetched (Workday, SmartRecruiters), so re-runs skip those calls (D021) ----
    def detail_cache(self, max_age_days: float = 30) -> "DetailCache":
        return DetailCache(self, max_age_days)

    def get(self, key: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM jobs WHERE key=?", (key,)).fetchone()


class DetailCache:
    """Reuse a job's detail response while its listing stamp matches and the cache is fresh."""

    def __init__(self, store: Store, max_age_days: float = 30):
        self.db, self.max_age = store.db, max_age_days * 86400
        self.hits = self.misses = 0

    def get(self, url: str, stamp: str) -> dict | None:
        r = self.db.execute("SELECT stamp, payload, fetched_at FROM details WHERE url=?", (url,)).fetchone()
        if r and r["stamp"] == stamp and time.time() - r["fetched_at"] < self.max_age:
            self.hits += 1
            return json.loads(r["payload"])
        self.misses += 1
        return None

    def put(self, url: str, stamp: str, payload: dict) -> None:
        self.db.execute("INSERT OR REPLACE INTO details VALUES (?,?,?,?)", (url, stamp, json.dumps(payload), time.time()))
        self.db.commit()
