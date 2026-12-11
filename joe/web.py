"""Local web app (D007): the end-to-end flow in one place. Binds to 127.0.0.1; nothing leaves your machine
except the calls to Claude and to public job boards.

    Inbox → job → evaluate (JOE) → decide → tailor résumé → review change by change → approve → export → applied
"""
from __future__ import annotations

import json
from hashlib import sha256
import os
import re
import secrets as pysecrets
import threading
import time
from itertools import count
from pathlib import Path

from flask import Flask, abort, jsonify, redirect, render_template, request, send_file, session, url_for

from .answers import load_answers, load_profile, save_answers
from .cover_letter import (
    MAX_LETTER_CHARS, WORD_MIMETYPE, clean_letter, draft_cover_letter, letter_as_word, read_letter_upload,
)
from .evaluate import evaluate, is_repeat_question
from .finder.pipeline import FinderConfig, run as run_finder, write_digest
from .finder.dedupe import UNKNOWN, find_same, guess_company, guess_title
from .finder.store import PLACES, STATUSES, Store
from .grammar import grammar_findings

# How outcomes read to the owner (D021). Stored values stay APPLY / EXPLORE / SKIP.
OUTCOME_LABELS = {"APPLY": "Pursue", "EXPLORE": "Explore", "SKIP": "Skip"}
PLACE_LABELS = {"new": "New", "pursue": "Pursue", "explore": "Explore", "skip": "Skip", "applied": "Applied"}
PLACE_BADGE = {"pursue": "APPLY", "explore": "EXPLORE", "skip": "SKIP", "applied": "APPLY", "new": ""}
from .llm import LLM, AnthropicLLM, OutputTruncated
from .models import Profile
from .rules import expectation_points
from .resume import count_words, list_resumes, rank_resumes, read_resume, resume_export_stem
from .tailor import (
    analyze_coverage, apply_review, concise_findings, coverage_items, coverage_kind_label, coverage_signature,
    posting_matches, refine_change, refinement_history, render_package, requested_posting_phrases, review_wording,
    split_title, tailor,
)
from .docx_export import apply_changes
from .untrusted import suspicious_instructions

PRIVATE = Path("data/private")


MAX_RESUME_BYTES = 5 * 1024 * 1024


def save_resume_upload(f, folder: Path) -> str:
    """Save an uploaded résumé safely (D029). Returns the saved file name; raises ValueError with a plain message."""
    import io
    import zipfile

    from werkzeug.utils import secure_filename

    from .resume import RESUME_TYPES

    if f is None or not f.filename:
        raise ValueError("Choose a résumé file first.")
    stem, suffix = Path(f.filename).stem, Path(f.filename).suffix.lower()
    if suffix not in RESUME_TYPES:
        raise ValueError("Use a Word (.docx), Markdown (.md) or text (.txt) file. Save older .doc files as .docx first.")
    data = f.read(MAX_RESUME_BYTES + 1)
    if len(data) > MAX_RESUME_BYTES:
        raise ValueError("That file is over 5 MB. A résumé should be much smaller; try saving it again from Word.")
    if not data.strip():
        raise ValueError("That file is empty.")
    if suffix == ".docx":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                z.getinfo("word/document.xml")
        except (zipfile.BadZipFile, KeyError):
            raise ValueError("That isn't a readable Word file. Open it in Word and save it as .docx again.")
    stem = secure_filename(stem) or "Resume"
    folder.mkdir(parents=True, exist_ok=True)
    name, n = f"{stem}{suffix}", 2
    while (folder / name).exists():  # never overwrite an existing résumé
        name, n = f"{stem}_{n}{suffix}", n + 1
    (folder / name).write_bytes(data)
    return name


def safe_url(url: str | None) -> str | None:
    """Only http(s) links are shown as links: posting URLs come from job boards and are untrusted (D028)."""
    url = (url or "").strip()
    return url if re.match(r"^https?://[^\s\"'<>]+$", url, re.I) else None


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60]


def new_export_folder(root: Path, company: str, title: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    stem = f"{time.strftime('%Y-%m-%d')}-{_slug(company)}-{_slug(title)}"
    for version in count(1):
        folder = root / (stem if version == 1 else f"{stem}-{version}")
        try:
            folder.mkdir()
        except FileExistsError:
            continue
        return folder


def create_app(profile_path: str = str(PRIVATE / "profile.yaml"), llm: LLM | None = None,
               db_path: str = str(PRIVATE / "jobs.sqlite"), resumes_dir: str = str(PRIVATE / "resumes"),
               finder_config: str = str(PRIVATE / "finder.yaml"), exports_dir: str = str(PRIVATE / "applications"),
               fetch=None, answers_path: str = str(PRIVATE / "answers.yaml")) -> Flask:
    app = Flask(__name__)
    # Fresh random key each start: sessions only need to last while the app runs.
    app.secret_key = pysecrets.token_hex(32)
    app.config.update(SESSION_COOKIE_SAMESITE="Strict", SESSION_COOKIE_HTTPONLY=True)
    store = Store(db_path)
    store.remove_duplicates()  # tidy copies left from before duplicate checks existed

    # ---------- protection against other websites (SECURITY.md) ----------
    LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}

    @app.before_request
    def protect():
        # DNS-rebinding guard: only answer requests addressed to this machine by name.
        if request.host.split(":")[0] not in LOCAL_HOSTS and request.host != "localhost":
            abort(403)
        session.setdefault("csrf", pysecrets.token_urlsafe(32))
        if request.method == "POST":
            # Cross-site request guard: every form carries a per-session token another site can't read.
            sent = request.form.get("csrf") or request.headers.get("X-CSRF-Token", "")
            if not pysecrets.compare_digest(sent, session["csrf"]):
                abort(400, "Missing or invalid form token. Reload the page and try again.")
            origin = request.headers.get("Origin")
            if origin and origin.split("//")[-1].split(":")[0] not in LOCAL_HOSTS:
                abort(403)

    app.jinja_env.globals["split_title"] = split_title

    @app.context_processor
    def csrf_field():
        from markupsafe import Markup

        return {"csrf_field": Markup(f'<input type="hidden" name="csrf" value="{session.get("csrf", "")}">')}
    holder: dict[str, LLM] = {}
    finder_state = {"running": False, "log": [], "started": None, "finished": None, "digest": None, "error": None}

    def get_llm() -> LLM:
        if llm is not None:
            return llm
        if "llm" not in holder:
            holder["llm"] = AnthropicLLM()
        return holder["llm"]

    def profile() -> Profile:
        return load_profile(profile_path, answers_path)  # with saved answers to JOE's questions (D023)

    def target_resume_name(row) -> str:
        try:
            candidate = Profile.load(profile_path).name
        except (OSError, ValueError):
            candidate = "Resume"
        return resume_export_stem(candidate, row["company"], row["title"]) + ".docx"

    def job_or_404(key: str):
        row = store.get(key)
        if row is None:
            abort(404)
        return row

    @app.template_filter("fromjson")
    def fromjson(s):
        return json.loads(s) if s else None

    app.add_template_filter(posting_matches)
    app.add_template_filter(coverage_items)
    app.add_template_filter(coverage_kind_label)
    app.add_template_filter(refinement_history)
    app.add_template_filter(review_wording)

    @app.template_filter("word_count")
    def word_count(text: str) -> str:
        count = count_words(text)
        return f"{count} {'word' if count == 1 else 'words'}"

    def draft_version(draft: str) -> str:
        return sha256(draft.encode("utf-8")).hexdigest()

    @app.template_filter("diffwords")
    def diffwords(pair):
        """D035: (now, proposed) -> (now_html, proposed_html) with removed / added words wrapped."""
        import difflib
        from markupsafe import Markup, escape
        before, after = pair
        # words with their trailing space, so a run of changed words is marked as one block
        a, b = re.findall(r"\S+\s*|\s+", before or ""), re.findall(r"\S+\s*|\s+", after or "")
        left, right = [], []
        for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            old, new = escape("".join(a[i1:i2])), escape("".join(b[j1:j2]))
            if op == "equal":
                left.append(old); right.append(new)
                continue
            if old.strip():
                left.append(Markup('<del class="rm">') + old + Markup("</del>"))
            if new.strip():
                right.append(Markup('<ins class="add">') + new + Markup("</ins>"))
        return Markup("").join(left), Markup("").join(right)

    @app.template_filter("outcome")
    def outcome(s):
        return OUTCOME_LABELS.get((s or "").upper(), s)

    # ---------- inbox ----------
    def configured_companies() -> list:
        return FinderConfig.load(finder_config).companies if Path(finder_config).exists() else []

    @app.get("/")
    def inbox():
        place = request.args.get("tab") or None
        dismissed_view = place == "dismissed"
        if place not in PLACES:
            place = None
        following, _ = store.companies(configured_companies())
        return render_template("inbox.html", rows=store.dismissed() if dismissed_view else store.inbox(place),
                               counts=store.counts(), tab="dismissed" if dismissed_view else place,
                               n_dismissed=len(store.dismissed()), followed={c["name"].lower() for c in following},
                               notice=request.args.get("notice"), undo=request.args.get("undo"),
                               undo_company=request.args.get("undo_company"),
                               places=PLACES, place_labels=PLACE_LABELS, place_badge=PLACE_BADGE, finder=finder_state,
                               has_finder_config=Path(finder_config).exists())

    # ---------- keeping the inbox tidy (D027) ----------
    def back(**kw):
        tab = request.form.get("tab") or None
        if request.form.get("from") == "companies":
            return redirect(url_for("companies", **kw))
        return redirect(url_for("inbox", tab=tab, **kw))

    @app.post("/job/<path:key>/dismiss")
    def dismiss(key):
        row = job_or_404(key)
        undo = bool(request.form.get("undo"))
        store.dismiss(key, undo=undo)
        if undo:
            return back(notice=f"“{row['title']}” is back in your inbox.")
        return back(notice=f"Dismissed “{row['title']}”. It won't come back.", undo=key)

    @app.post("/companies/follow")
    def follow_company():
        name = request.form.get("name", "").strip()
        if not name:
            abort(400)
        on = request.form.get("on") == "1"
        store.follow(name, on)
        n = sum(1 for r in store.inbox() if (r["company"] or "").lower() == name.lower())
        if on:
            return back(notice=f"Following {name} again" + (f"; {n} job(s) back in your inbox." if n else "."))
        return back(notice=f"Stopped following {name}. Its jobs left your inbox, except ones you're pursuing "
                           "or applied to.", undo_company=name)

    @app.route("/companies", methods=["GET", "POST"])
    def companies():
        error = None
        if request.method == "POST":  # follow a new company from a job link
            from .finder.sources import detect_url

            name, link = request.form.get("name", "").strip(), request.form.get("link", "").strip()
            ats, info = detect_url(link) if link else (None, "Paste a link to one of the company's jobs.")
            if not name:
                error = "Type the company's name."
            elif not ats:
                error = info
            else:
                store.follow(name, True, ats=ats, slug=info, added_in_app=True)
                return redirect(url_for("companies", notice=f"Following {name} ({ats}). The next job finder run "
                                                            "will check its board."))
        following, not_following = store.companies(configured_companies())
        return render_template("companies.html", following=following, not_following=not_following, error=error,
                               notice=request.args.get("notice"), undo_company=request.args.get("undo_company"),
                               form=request.form)

    # ---------- add a posting by hand ----------
    @app.route("/add", methods=["GET", "POST"])
    def add():
        if request.method == "GET":
            return render_template("add.html", error=None, form={})
        f = request.form
        if len(f.get("posting", "").strip()) < 200:
            return render_template("add.html", error="Paste the full posting (at least a few paragraphs).", form=f)
        # One paste box (D021): company and title are read from the text, then corrected by JOE's facts.
        company = guess_company(f["posting"]) or "Unknown company"
        title = guess_title(f["posting"]) or "Untitled role"
        # Already in the list (found by the finder, or pasted before)? Go to that job instead of adding a copy.
        same = find_same(f["posting"], company, store.open_with_postings(), title=title)
        if same:
            return redirect(url_for("job", key=same, notice="You already have this job in your list, so it wasn't added again."))
        key = store.add_manual(company, title, "", "", f["posting"])
        err = run_eval(key)
        if err:
            return job_error(key, "assessment", err)
        return redirect(url_for("job", key=key))

    # ---------- one job ----------
    def job_error(key, location, message, **params):
        return redirect(url_for("job", key=key, error=message, error_at=location,
                                _anchor=f"error-{location}", **params))

    @app.post("/job/<path:key>/details")
    def save_job_details(key):
        row = job_or_404(key)
        if row["source"] != "manual":
            abort(404)
        title = request.form.get("title", "").strip()
        company = request.form.get("company", "").strip()
        if not title or not company or max(len(title), len(company)) > 200:
            return job_error(key, "job-details", "Enter a title and company, each up to 200 characters.")
        store.update_manual_names(key, title, company)
        return redirect(url_for("job", key=key, notice="Saved the job title and company."))

    @app.get("/job/<path:key>")
    def job(key):
        row = job_or_404(key)
        ev = fromjson(row["evaluation"])
        expectations = ((ev or {}).get("assessment") or {}).get("expectations") or []
        joe_total = None
        if any("_model_rating" in e for e in expectations):
            joe_total = sum(expectation_points(e.get("_model_rating", e["rating"])) for e in expectations) / 10
        saved_questions = (ev or {}).get("questions") or {}
        role_answers = store.role_answers(key)
        profile_answers = load_answers(answers_path).values()
        answered = [v["question"] for v in profile_answers] + list(role_answers)
        candidate_questions = [(i, q) for i, q in enumerate(saved_questions.get("candidate_side") or [])
                               if not is_repeat_question(q, answered)]
        role_questions = [(i, q) for i, q in enumerate(saved_questions.get("role_side") or [])
                          if not is_repeat_question(q, answered)]
        recruiter_questions = [q for q in ((ev or {}).get("assessment") or {}).get("recruiter_questions", [])
                               if not is_repeat_question(q, answered)]
        reqs = [{"text": r["text"], "must_have": r.get("must_have", True)}
                for r in (ev or {}).get("requirements") or []]  # D030
        resumes = list_resumes(resumes_dir)
        archived = {r["name"] for r in store.db.execute("SELECT name FROM archived_resumes")}
        undo_archive = request.args.get("undo_archive")
        active_resumes = [p for p in resumes if p.name not in archived]
        ranked = (rank_resumes(row["posting"] or "", row["company"], active_resumes, reqs)
                  if row["posting"] else [])
        tailoring = fromjson(row["tailoring"])
        coverage_stale = bool(tailoring and tailoring.get("coverage_signature") != coverage_signature(
            row["posting"] or "", row["resume_file"], tailoring
        ))
        return render_template("job.html", j=row, suspicious=suspicious_instructions(row["posting"] or ""), ev=ev, tailoring=tailoring,
                               cover_letter=fromjson(row["cover_letter"]) or {},
                               cover_letter_version=draft_version(row["cover_letter"] or ""),
                               cover_letter_notice=request.args.get("cover_letter_notice"),
                               coverage_stale=coverage_stale, coverage_updated=request.args.get("coverage_updated") == "1",
                               target_resume_name=target_resume_name(row) if tailoring and (row["resume_file"] or "").lower().endswith(".docx") else None,
                               draft_version=draft_version(row["tailoring"]) if row["tailoring"] else None,
                               approved=fromjson(row["approved"]), ranked=ranked,
                               active_resumes=active_resumes, archived_resumes=[p for p in resumes if p.name in archived],
                               undo_archive=undo_archive if undo_archive in archived else None,
                               candidate_questions=candidate_questions, role_questions=role_questions, joe_total=joe_total,
                               recruiter_questions=recruiter_questions,
                               profile_answers_saved=request.args.get("profile_answers_saved") == "1",
                               role_answers_saved=request.args.get("role_answers_saved") == "1",
                               folder_path=_folder_path(row),
                               apply_url=safe_url(row["url"]),
                               error=request.args.get("error"), error_at=request.args.get("error_at", "assessment"),
                               notice=request.args.get("notice"))

    @app.post("/job/<path:key>/cover-letter")
    def save_job_cover_letter(key):
        row = job_or_404(key)
        previous = row["cover_letter"]
        letter = fromjson(previous) or {}
        action = request.form.get("action")
        locations = {"upload": "cover-letter-base", "draft": "cover-letter-draft", "save": "cover-letter-editor"}
        if action not in locations:
            abort(400)
        location = locations[action]
        if request.form.get("cover_letter_version") != draft_version(previous or ""):
            return job_error(key, "cover-letter", "The cover letter changed. Review the current version and try again.")
        if action == "upload":
            try:
                name, base = read_letter_upload(request.files.get("file"))
            except ValueError as exc:
                return job_error(key, location, str(exc))
            letter.update(base_name=name, base=base)
            notice = "Base letter saved."
        elif action == "draft":
            if not letter.get("base") or not row["posting"]:
                return job_error(key, location, "Add a base letter and job description before drafting.")
            source = next((p for p in list_resumes(resumes_dir) if p.name == row["resume_file"]), None)
            try:
                text, flags = draft_cover_letter(row["company"], row["title"], row["posting"], letter["base"],
                                                 read_resume(source) if source else "", profile(), get_llm())
            except Exception as exc:
                return job_error(key, location, f"Cover letter drafting failed: {exc}")
            letter.update(draft=text, flags=flags)
            notice = "Draft ready to review."
        else:
            text = clean_letter(request.form.get("text", ""))
            if not letter.get("draft") or not text or len(text) > MAX_LETTER_CHARS:
                return job_error(key, location, "Save a draft containing 1 to 15,000 characters.")
            letter.update(draft=text, saved=text)
            notice = "Cover letter saved."
        if not store.save_cover_letter(row, letter):
            return job_error(key, "cover-letter", "The job or cover letter changed. Review the current version and try again.")
        return redirect(url_for("job", key=key, cover_letter_notice=notice, _anchor="cover-letter"))

    @app.get("/job/<path:key>/cover-letter/word")
    def download_cover_letter(key):
        row = job_or_404(key)
        letter = fromjson(row["cover_letter"]) or {}
        if not letter.get("saved"):
            return job_error(key, "cover-letter-editor", "Save the cover letter before downloading Word.")
        filename = target_resume_name(row).removesuffix(".docx") + "_Cover_Letter.docx"
        response = send_file(letter_as_word(letter["saved"]), mimetype=WORD_MIMETYPE,
                             as_attachment=True, download_name=filename)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/job/<path:key>/resume")
    def add_resume(key):
        """D029: upload another starting résumé; it's offered for every role and selected for this one."""
        job_or_404(key)
        f = request.files.get("file")
        try:
            name = save_resume_upload(f, Path(resumes_dir))
        except ValueError as exc:
            return job_error(key, "tailor", str(exc))
        store.db.execute("UPDATE jobs SET resume_file=? WHERE key=?", (name, key))
        store.db.commit()
        return redirect(url_for("job", key=key, notice=f"Added {name}. It's selected below and available for every role.")
                        + "#tailor")

    @app.post("/job/<path:key>/resume/visibility")
    def resume_visibility(key):
        job_or_404(key)
        name = request.form.get("resume")
        action = request.form.get("action")
        if name not in {p.name for p in list_resumes(resumes_dir)} or action not in ("archive", "restore"):
            return job_error(key, "tailor", "Choose a résumé from the current list and try again.")
        with store.db:
            if action == "archive":
                store.db.execute("INSERT OR IGNORE INTO archived_resumes (name) VALUES (?)", (name,))
                notice = f"Archived {name}. You can restore it from the dropdown."
            else:
                store.db.execute("DELETE FROM archived_resumes WHERE name=?", (name,))
                notice = f"Restored {name}. It's available in the dropdown."
        return redirect(url_for("job", key=key, notice=notice,
                                undo_archive=name if action == "archive" else None,
                                _anchor="tailor"))

    @app.post("/job/<path:key>/link")
    def save_link(key):
        """D028: the posting's link, for jobs pasted by hand."""
        job_or_404(key)
        url = request.form.get("url", "").strip()
        if not safe_url(url):
            return job_error(key, "apply", "Paste the full link to the job posting, starting with https://")
        store.set_url(key, url)
        return redirect(url_for("job", key=key) + "#apply")

    def _folder_path(row) -> str | None:
        """Full path of the job's export folder, for copying into an upload dialog; None if there isn't one."""
        if not row["export_dir"]:
            return None
        name = re.split(r"[\\/]", row["export_dir"].rstrip("\\/"))[-1]
        folder = (Path(exports_dir) / name).resolve()
        return str(folder) if folder.parent == Path(exports_dir).resolve() and folder.is_dir() else None

    @app.post("/job/<path:key>/posting")
    def save_posting(key):
        job_or_404(key)
        text = request.form.get("posting", "")
        if len(text.strip()) < 200:
            return job_error(key, "job-description", "Paste the full posting (at least a few paragraphs).")
        store.set_posting(key, text)
        return redirect(url_for("job", key=key, description_saved=1, notice="Saved the job description.") + "#job-description")

    def run_eval(key) -> str | None:
        row = job_or_404(key)
        if not row["posting"]:
            return "Add the job description first."
        company = "\n".join(f"- Asked: {q} Answered: {a}" for q, a in store.role_answers(key).items())  # D025
        try:
            ev = evaluate(row["posting"], profile(), get_llm(), company_answers=company)
        except Exception as exc:
            return f"Evaluation failed: {type(exc).__name__}: {exc}"
        store.save_eval(key, ev.recommendation, {**ev.model_dump(), "_posting": row["posting"],
                                                 **({"_company_answers": company} if company else {})})
        facts = getattr(ev, "facts", None)
        store.fill_names(key, getattr(facts, "company", None), getattr(facts, "title", None))
        return None

    @app.post("/job/<path:key>/evaluate")
    def evaluate_job(key):
        err = run_eval(key)
        return job_error(key, "assessment", err) if err else redirect(url_for("job", key=key))

    @app.post("/job/<path:key>/ratings")
    def save_ratings(key):
        row = job_or_404(key)
        ev = fromjson(row["evaluation"]) or {}
        expectations = (ev.get("assessment") or {}).get("expectations") or []
        if not expectations or any("rating" not in e for e in expectations):
            return job_error(key, "assessment", "Evaluate this role with the current rubric first.")
        choices = {"0": 0, "0.5": 0.5, "1": 1, "unknown": None}
        ratings = {}
        evidence = {}
        for expectation in expectations:
            name = expectation["expectation"]
            value = request.form.get(name, "joe")
            if value != "joe":
                if value not in choices:
                    return job_error(key, "expectation-ratings", "Choose a valid expectation rating.")
                ratings[name] = choices[value]
            note = request.form.get(f"evidence_{name}", "").strip()
            if len(note) > 2000:
                return job_error(key, "expectation-ratings", "Expectation evidence must be 2000 characters or fewer.")
            if note:
                evidence[name] = note
        if not store.save_expectation_overrides(key, row["evaluation"], ratings, evidence):
            return job_error(key, "assessment", "The assessment changed. Review the latest ratings and try again.")
        return redirect(url_for("job", key=key, notice="Saved your expectation edits.") + "#expectation-ratings")

    @app.get("/profile/answers.yaml")
    def profile_answers_file():
        path = Path(answers_path).resolve()
        if not path.is_file():
            abort(404)
        response = send_file(path, mimetype="text/plain", download_name="answers.yaml", conditional=False)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/job/<path:key>/answers")
    def saved_answers(key):
        row = job_or_404(key)
        return render_template("saved_answers.html", j=row, saved_role_answers=store.role_answers(key))

    @app.post("/job/<path:key>/answers")
    def answer_questions(key):
        """Save the owner's answers, then re-evaluate (one paid call).
        About you (D023): saved to the profile for every job. About the company (D025): saved with this job."""
        row = job_or_404(key)
        qs = (fromjson(row["evaluation"]) or {}).get("questions") or {}
        # Questions come from the stored evaluation, never from the form.
        mine = [(q, request.form.get(f"answer_{i}", "")) for i, q in enumerate(qs.get("candidate_side") or [])]
        company = {q: request.form.get(f"company_{i}", "") for i, q in enumerate(qs.get("role_side") or [])}
        n_mine = len(save_answers(answers_path, mine, job=key))
        n_company = store.save_role_answers(key, company)
        if not n_mine and not n_company:
            return job_error(key, "answers", "Type at least one answer first.")
        saved = " and ".join(x for x in (f"{n_mine} answer(s) about you to your profile" if n_mine else "",
                                         f"{n_company} about the company with this job" if n_company else "") if x)
        err = run_eval(key)
        links = {"profile_answers_saved": 1 if n_mine else None, "role_answers_saved": 1 if n_company else None}
        if err:
            return job_error(key, "answers", f"Saved {saved}, but {err[0].lower()}{err[1:]}", **links)
        return redirect(url_for("job", key=key, notice=f"Saved {saved}; JOE re-evaluated with them.", **links))

    @app.post("/job/<path:key>/decide")
    def decide(key):
        job_or_404(key)
        decision = request.form.get("decision", "").upper()
        if decision not in ("APPLY", "EXPLORE", "SKIP"):
            return job_error(key, "decision", "Choose Pursue, Explore, or Skip.")
        store.record_decision(key, decision, request.form.get("note", "").strip())
        return redirect(url_for("job", key=key))

    @app.post("/job/<path:key>/tailor")
    def tailor_job(key):
        row = job_or_404(key)
        files = {p.name: p for p in list_resumes(resumes_dir)}
        name = request.form.get("resume")
        if not row["posting"]:
            return job_error(key, "job-description", "Add the job description first.")
        if name == "__add__":
            return job_error(key, "tailor", "Choose a résumé to start from, or add one with “+ Add a résumé”.")
        if name not in files:
            return job_error(key, "tailor", "Choose an available résumé or use “+ Add a résumé”.")
        if store.db.execute("SELECT 1 FROM archived_resumes WHERE name=?", (name,)).fetchone():
            return job_error(key, "tailor", "Restore this résumé before using it for a new draft.")
        ev = fromjson(row["evaluation"])
        summary = ""
        if ev:
            summary = (f"Recommendation {ev['recommendation']}. Biggest reason: {ev['biggest_reason']} "
                       f"Biggest risk: {ev['biggest_risk']}\n" +
                       "\n".join(f"- [{r['status']}] {r['text']}" for r in ev["requirements"]))
        try:
            t = tailor(row["posting"], read_resume(files[name]), profile(), get_llm(), summary)
        except OutputTruncated:
            return job_error(key, "tailor", "The AI draft was cut off. You can choose a shorter starting résumé or try drafting again.")
        except Exception as exc:
            return job_error(key, "tailor", f"Tailoring failed: {type(exc).__name__}: {exc}")
        t["coverage_signature"] = coverage_signature(row["posting"], name, t)
        t["coverage_posting"] = draft_version(row["posting"])
        store.save_tailoring(key, name, t)
        return redirect(url_for("job", key=key) + "#review")

    @app.post("/job/<path:key>/coverage")
    def refresh_coverage(key):
        row = job_or_404(key)
        draft = row["tailoring"]
        if not draft:
            return job_error(key, "tailor", "Draft tailored changes before analyzing coverage.")
        if request.form.get("draft_version") != draft_version(draft):
            return job_error(key, "coverage", "The draft changed. Review the current wording before analyzing coverage.")
        if not row["posting"]:
            return job_error(key, "coverage", "Add the job description before analyzing coverage.")
        source = next((p for p in list_resumes(resumes_dir) if p.name == row["resume_file"]), None)
        if source is None:
            return job_error(key, "coverage", "The starting résumé is missing. Add it back before analyzing coverage.")
        tailoring = fromjson(draft)
        try:
            tailoring["coverage"] = analyze_coverage(row["posting"], read_resume(source), tailoring)
        except Exception as exc:
            return job_error(key, "coverage", f"Coverage analysis failed: {exc}")
        tailoring["coverage_signature"] = coverage_signature(row["posting"], row["resume_file"], tailoring)
        tailoring["coverage_posting"] = draft_version(row["posting"])
        tailoring["coverage_method"] = "local"
        if not store.save_tailoring_review(row, tailoring):
            return job_error(key, "coverage", "The posting or draft changed during analysis. Review the latest version and try again.")
        return redirect(url_for("job", key=key, coverage_updated=1, _anchor="coverage"))

    @app.post("/job/<path:key>/review/<int:change_id>/<check>")
    def check_change(key, change_id, check):
        if check not in ("grammar", "concise", "matches"):
            abort(404)
        row = job_or_404(key)
        draft = fromjson(row["tailoring"]) or {}
        change = next((c for c in draft.get("changes", []) if c["id"] == change_id), None)
        if change is None:
            abort(404)
        wording = request.form.get("text", "")
        if len(wording) > 15000:
            return jsonify(error="Check a shorter section of wording."), 400
        if check == "matches":
            return jsonify(matches=posting_matches(row["posting"] or "", wording))
        if check == "concise":
            refinement = change.get("refinement") or {}
            selected = refinement.get("phrases", []) + change.get("mirrored_phrases", [])
            return jsonify(findings=concise_findings(row["posting"] or "", wording, selected))
        return jsonify(findings=grammar_findings(
            wording, change["original"], row["posting"] or "",
            check_tense=change["section"] in ("profile", "role_summary", "bullet"),
        ))

    @app.post("/job/<path:key>/review/<int:change_id>")
    def save_change_review(key, change_id):
        row = job_or_404(key)
        draft = row["tailoring"]
        if not draft or request.form.get("draft_version") != draft_version(draft):
            return job_error(key, "review" if draft else "tailor", "The draft changed. Review the latest version and try again.")
        tailoring = fromjson(draft)
        change = next((c for c in tailoring["changes"] if c["id"] == change_id), None)
        action = request.form.get("action")
        restoring = "restore_version" in request.form
        if change is None or (not restoring and action not in ("accept", "edit", "refine", "keep")):
            abort(400)
        refinement = change.get("refinement")
        if refinement and "refinement_history" not in change:
            change["refinement_history"] = refinement_history(change)
        if restoring:
            versions = refinement_history(change)
            index = request.form.get("restore_version", type=int)
            if len(versions) < 2 or index is None or not 0 <= index < len(versions):
                return job_error(key, f"change-{change_id}", "Choose a version from the current history and try again.")
            change["refinement"] = {**versions[index], "restored": True}
        elif action == "refine":
            wording = request.form.get("text", "").strip()
            posting = row["posting"] or ""
            try:
                phrases = requested_posting_phrases(posting, request.form.get("posting_phrases", ""))
            except ValueError as exc:
                return job_error(key, f"refine-{change_id}", str(exc))
            source = next((p for p in list_resumes(resumes_dir) if p.name == row["resume_file"]), None)
            if source is None:
                return job_error(key, f"refine-{change_id}", "The starting résumé is missing. Add it back to refine this wording.")
            try:
                refined = refine_change(
                    posting, read_resume(source), profile(), get_llm(), change, wording, phrases,
                )
            except Exception as exc:
                return job_error(key, f"refine-{change_id}", str(exc))
            change["refinement_history"] = [*refinement_history(change), refined]
            change["refinement"] = refined
        elif action == "keep":
            change.pop("refinement", None)
        else:
            if refinement:
                change.update(proposed=refinement["proposed"], flags=refinement["flags"],
                              mirrored_phrases=refinement["phrases"])
            text = request.form.get("text", "").strip() if action == "edit" else change["proposed"]
            if not text and change["original"]:
                return job_error(key, f"change-{change_id}", "Enter the wording you want to keep.")
            change["review"] = {"action": action, "text": text}
            change.pop("refinement", None)
        if not store.save_tailoring_review(row, tailoring):
            return job_error(key, "review", "The draft changed. Review the latest version and try again.")
        return redirect(url_for("job", key=key, _anchor=f"change-{change_id}"))

    @app.post("/job/<path:key>/approve")
    def approve(key):
        row = job_or_404(key)
        t = fromjson(row["tailoring"])
        if not t:
            return job_error(key, "tailor", "Draft tailored changes before exporting.")
        if "draft_version" in request.form:
            if request.form["draft_version"] != draft_version(row["tailoring"]) or any(
                "review" not in c or "refinement" in c for c in t["changes"]
            ):
                return job_error(key, "export", "Save each change in the latest draft before exporting.")
            decisions = {c["id"]: c["review"] for c in t["changes"]}
        else:
            # Accept submissions from review forms opened before the review workflow changed.
            decisions = {c["id"]: {"action": request.form.get(f"action_{c['id']}", "reject"),
                                   "text": request.form.get(f"text_{c['id']}", "")} for c in t["changes"]}
        approved = apply_review(t, decisions)
        if "draft_version" in request.form:
            approved["coverage_stale"] = t.get("coverage_signature") != coverage_signature(
                row["posting"] or "", row["resume_file"], t
            )
            headline = next((c["after"] for c in approved["changes"] if c["section"] == "headline"), "")
            approved["headline"] = headline
            if headline:
                approved["title_used"] = headline
        try:
            out = new_export_folder(Path(exports_dir), row["company"], row["title"])
            ev = fromjson(row["evaluation"])
            (out / "resume-changes.md").write_text(render_package(dict(row), approved, ev), encoding="utf-8")
            (out / "posting.txt").write_text(row["posting"] or "", encoding="utf-8")
            if ev:
                ev = {k: v for k, v in ev.items() if k != "_posting"}
                (out / "joe-evaluation.json").write_text(json.dumps(ev, indent=1), encoding="utf-8")
            approved["export"] = build_resume_files(row, approved, out)
        except OSError:
            return job_error(key, "export", "Could not write the export. Check that the folder is available and the files are closed, then try again.")
        store.save_approval(key, approved, str(out))
        return redirect(url_for("job", key=key) + "#approved")

    def build_resume_files(row, approved, out: Path) -> dict:
        """Tailored .docx from the starting résumé for final manual review."""
        src = Path(resumes_dir) / (row["resume_file"] or "")
        if src.suffix.lower() != ".docx" or not src.is_file():
            return {"docx": None, "message": "The starting résumé isn't a Word file, so only the text changes were exported."}
        approved.setdefault("headline", split_title(approved["title_used"])[0])
        name = target_resume_name(row)
        dest = out / name
        try:
            report = apply_changes(src, dest, approved)
        except PermissionError:
            return {"docx": None, "message": f"Couldn't write {name}: close it in Word and approve again."}
        report["docx"] = dest.name
        return report

    # ---------- open the exported package ----------
    EXPORT_TYPES = {".md": "text/plain; charset=utf-8", ".txt": "text/plain; charset=utf-8",
                    ".json": "text/plain; charset=utf-8", ".pdf": "application/pdf",
                    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}

    def export_folder(row) -> Path:
        if not row["export_dir"]:
            abort(404)
        # The stored path may use Windows separators; only the folder name is trusted.
        name = re.split(r"[\\/]", row["export_dir"].rstrip("\\/"))[-1]
        folder = (Path(exports_dir) / name).resolve()
        if folder.parent != Path(exports_dir).resolve() or not folder.is_dir():
            abort(404)
        return folder

    @app.get("/job/<path:key>/export/<name>")
    def export_file(key, name):
        suffix = Path(name).suffix.lower()
        if suffix not in EXPORT_TYPES or "/" in name or "\\" in name or name.startswith("."):
            abort(404)
        f = export_folder(job_or_404(key)) / name
        if not f.is_file():
            abort(404)
        download = request.args.get("download") == "1" or suffix == ".docx"  # browsers can't show Word files
        return send_file(f, mimetype=EXPORT_TYPES[suffix], as_attachment=download, download_name=name)

    @app.post("/job/<path:key>/applied")
    def applied(key):
        job_or_404(key)
        store.set_status(key, "applied", applied_at=time.strftime("%Y-%m-%d %H:%M"))
        return redirect(url_for("job", key=key) + "#apply")

    @app.post("/job/<path:key>/status")
    def set_status(key):
        job_or_404(key)
        s = request.form.get("status")
        if s not in STATUSES:
            abort(400)
        store.set_status(key, s)
        return redirect(url_for("job", key=key))

    # ---------- job finder, run in the background ----------
    @app.post("/finder/run")
    def finder_run():
        if finder_state["running"]:
            return redirect(url_for("inbox"))
        def work():
            finder_state.update(running=True, log=[], started=time.strftime("%H:%M:%S"), finished=None, error=None)
            try:
                cfg = FinderConfig.load(finder_config)
                bg_store = Store(db_path)
                kw = {"fetch": fetch} if fetch else {}
                # D021: the web app's finder only lists roles; JOE runs one job at a time from its page.
                res = run_finder(cfg, bg_store, None, None, log=finder_state["log"].append, **kw)
                finder_state["digest"] = str(write_digest(res, bg_store, PRIVATE / "digests"))
                finder_state["log"].append(f"Done: {len(res.new)} new, {len(res.changed)} changed, "
                                           f"{len(res.errors)} errors.")
            except Exception as exc:
                finder_state["error"] = f"{type(exc).__name__}: {exc}"
            finally:
                finder_state.update(running=False, finished=time.strftime("%H:%M:%S"))

        threading.Thread(target=work, daemon=True).start()
        return redirect(url_for("inbox"))

    @app.get("/finder/status")
    def finder_status():
        return {k: finder_state[k] for k in ("running", "log", "started", "finished", "error")}

    return app
