"""Local web app (D007): the end-to-end flow in one place. Binds to 127.0.0.1; nothing leaves your machine
except the calls to Claude and to public job boards.

    Inbox → job → evaluate (JOE) → decide → tailor résumé → review change by change → approve → export → applied
"""
from __future__ import annotations

import json
import os
import sys
import re
import secrets as pysecrets
import threading
import time
from pathlib import Path

from flask import Flask, abort, redirect, render_template, request, send_file, session, url_for

from .answers import load_answers, load_profile, save_answers
from .evaluate import evaluate, is_repeat_question
from .finder.pipeline import FinderConfig, run as run_finder, write_digest
from .finder.dedupe import UNKNOWN, find_same, guess_company, guess_title
from .finder.store import PLACES, STATUSES, Store

# How outcomes read to the owner (D021). Stored values stay APPLY / EXPLORE / SKIP.
OUTCOME_LABELS = {"APPLY": "Pursue", "EXPLORE": "Explore", "SKIP": "Skip"}
PLACE_LABELS = {"new": "New", "pursue": "Pursue", "explore": "Explore", "skip": "Skip", "applied": "Applied"}
PLACE_BADGE = {"pursue": "APPLY", "explore": "EXPLORE", "skip": "SKIP", "applied": "APPLY", "new": ""}
from .llm import LLM, AnthropicLLM
from .models import Profile
from .rules import expectation_points
from .resume import list_resumes, rank_resumes, read_resume
from .tailor import apply_review, render_package, split_title, tailor
from .docx_export import apply_changes, to_pdf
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

    def job_or_404(key: str):
        row = store.get(key)
        if row is None:
            abort(404)
        return row

    @app.template_filter("fromjson")
    def fromjson(s):
        return json.loads(s) if s else None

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
            return redirect(url_for("job", key=key, error=err))
        return redirect(url_for("job", key=key))

    # ---------- one job ----------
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
        return render_template("job.html", j=row, suspicious=suspicious_instructions(row["posting"] or ""), ev=ev, tailoring=fromjson(row["tailoring"]),
                               approved=fromjson(row["approved"]), ranked=ranked,
                               active_resumes=active_resumes, archived_resumes=[p for p in resumes if p.name in archived],
                               undo_archive=undo_archive if undo_archive in archived else None,
                               candidate_questions=candidate_questions, role_questions=role_questions, joe_total=joe_total,
                               recruiter_questions=recruiter_questions,
                               profile_answers_saved=request.args.get("profile_answers_saved") == "1",
                               role_answers_saved=request.args.get("role_answers_saved") == "1",
                               folder_path=_folder_path(row), folder_opened=bool(request.args.get("folder_opened")),
                               apply_url=safe_url(row["url"]),
                               error=request.args.get("error"), notice=request.args.get("notice"))

    @app.post("/job/<path:key>/resume")
    def add_resume(key):
        """D029: upload another starting résumé; it's offered for every role and selected for this one."""
        job_or_404(key)
        f = request.files.get("file")
        try:
            name = save_resume_upload(f, Path(resumes_dir))
        except ValueError as exc:
            return redirect(url_for("job", key=key, error=str(exc)) + "#tailor")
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
            abort(400)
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
            return redirect(url_for("job", key=key, error="Paste the full link to the job posting, starting with https://")
                            + "#apply")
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
            return redirect(url_for("job", key=key, error="Paste the full posting (at least a few paragraphs)."))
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
        return redirect(url_for("job", key=key, error=err) if err else url_for("job", key=key))

    @app.post("/job/<path:key>/ratings")
    def save_ratings(key):
        row = job_or_404(key)
        ev = fromjson(row["evaluation"]) or {}
        expectations = (ev.get("assessment") or {}).get("expectations") or []
        if not expectations or any("rating" not in e for e in expectations):
            return redirect(url_for("job", key=key, error="Evaluate this role with the current rubric first."))
        choices = {"0": 0, "0.5": 0.5, "1": 1, "unknown": None}
        ratings = {}
        evidence = {}
        for expectation in expectations:
            name = expectation["expectation"]
            value = request.form.get(name, "joe")
            if value != "joe":
                if value not in choices:
                    abort(400)
                ratings[name] = choices[value]
            note = request.form.get(f"evidence_{name}", "").strip()
            if len(note) > 2000:
                abort(400, "Expectation evidence must be 2000 characters or fewer.")
            if note:
                evidence[name] = note
        if not store.save_expectation_overrides(key, row["evaluation"], ratings, evidence):
            return redirect(url_for("job", key=key, error="The assessment changed. Review the latest ratings and try again."))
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
            return redirect(url_for("job", key=key, error="Type at least one answer first."))
        saved = " and ".join(x for x in (f"{n_mine} answer(s) about you to your profile" if n_mine else "",
                                         f"{n_company} about the company with this job" if n_company else "") if x)
        err = run_eval(key)
        links = {"profile_answers_saved": 1 if n_mine else None, "role_answers_saved": 1 if n_company else None}
        if err:
            return redirect(url_for("job", key=key, error=f"Saved {saved}, but {err[0].lower()}{err[1:]}", **links))
        return redirect(url_for("job", key=key, notice=f"Saved {saved}; JOE re-evaluated with them.", **links))

    @app.post("/job/<path:key>/decide")
    def decide(key):
        job_or_404(key)
        decision = request.form.get("decision", "").upper()
        if decision not in ("APPLY", "EXPLORE", "SKIP"):
            abort(400)
        store.record_decision(key, decision, request.form.get("note", "").strip())
        return redirect(url_for("job", key=key))

    @app.post("/job/<path:key>/tailor")
    def tailor_job(key):
        row = job_or_404(key)
        files = {p.name: p for p in list_resumes(resumes_dir)}
        name = request.form.get("resume")
        if not row["posting"]:
            return redirect(url_for("job", key=key, error="Add the job description first."))
        if name == "__add__":
            return redirect(url_for("job", key=key, error="Choose a résumé to start from, or add one with “+ Add a résumé”.")
                            + "#tailor")
        if name not in files:
            return redirect(url_for("job", key=key, error=f"Put your résumés (.docx, .md or .txt) in {resumes_dir}."))
        if store.db.execute("SELECT 1 FROM archived_resumes WHERE name=?", (name,)).fetchone():
            return redirect(url_for("job", key=key, error="Restore this résumé before using it for a new draft.")
                            + "#tailor")
        ev = fromjson(row["evaluation"])
        summary = ""
        if ev:
            summary = (f"Recommendation {ev['recommendation']}. Biggest reason: {ev['biggest_reason']} "
                       f"Biggest risk: {ev['biggest_risk']}\n" +
                       "\n".join(f"- [{r['status']}] {r['text']}" for r in ev["requirements"]))
        try:
            t = tailor(row["posting"], read_resume(files[name]), profile(), get_llm(), summary)
        except Exception as exc:
            return redirect(url_for("job", key=key, error=f"Tailoring failed: {type(exc).__name__}: {exc}"))
        store.save_tailoring(key, name, t)
        return redirect(url_for("job", key=key) + "#review")

    @app.post("/job/<path:key>/approve")
    def approve(key):
        row = job_or_404(key)
        t = fromjson(row["tailoring"])
        if not t:
            abort(400)
        decisions = {}
        for ch in t["changes"]:
            i = ch["id"]
            decisions[i] = {"action": request.form.get(f"action_{i}", "reject"), "text": request.form.get(f"text_{i}", "")}
        approved = apply_review(t, decisions)
        out = Path(exports_dir) / f"{time.strftime('%Y-%m-%d')}-{_slug(row['company'])}-{_slug(row['title'])}"
        out.mkdir(parents=True, exist_ok=True)
        ev = fromjson(row["evaluation"])
        (out / "resume-changes.md").write_text(render_package(dict(row), approved, ev), encoding="utf-8")
        (out / "posting.txt").write_text(row["posting"] or "", encoding="utf-8")
        if ev:
            ev = {k: v for k, v in ev.items() if k != "_posting"}
            (out / "joe-evaluation.json").write_text(json.dumps(ev, indent=1), encoding="utf-8")
        approved["export"] = build_resume_files(row, approved, out)
        store.save_approval(key, approved, str(out))
        return redirect(url_for("job", key=key) + "#approved")

    def build_resume_files(row, approved, out: Path) -> dict:
        """Tailored .docx from the starting résumé, plus a PDF when Word (or LibreOffice) is available."""
        src = Path(resumes_dir) / (row["resume_file"] or "")
        if src.suffix.lower() != ".docx" or not src.is_file():
            return {"docx": None, "pdf": None, "message": "The starting résumé isn't a Word file, so only the text changes were exported."}
        approved["headline"] = split_title(approved["title_used"])[0]
        prefix = src.stem.rsplit("_", 1)[0] + "_" if "_" in src.stem else src.stem + "_"
        name = prefix + re.sub(r"[^A-Za-z0-9]", "", row["company"].title()) + ".docx"
        dest = out / name
        try:
            report = apply_changes(src, dest, approved)
        except PermissionError:
            return {"docx": None, "pdf": None, "message": f"Couldn't write {name}: close it in Word and approve again."}
        pdf, msg = to_pdf(dest)
        report.update(docx=dest.name, pdf=pdf.name if pdf else None, message=msg)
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

    @app.post("/job/<path:key>/open-folder")
    def open_folder(key):
        folder = export_folder(job_or_404(key))
        if sys.platform.startswith("win"):
            os.startfile(folder)  # opens File Explorer on this PC
        elif sys.platform == "darwin":
            import subprocess; subprocess.Popen(["open", str(folder)])
        else:
            abort(501, f"Open this folder yourself: {folder}")
        # Windows won't let a background program bring a window to the front, so the folder often opens
        # behind the browser. Say so, and show the path to paste into an upload dialog.
        return redirect(url_for("job", key=key, folder_opened=1) + "#approved")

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
