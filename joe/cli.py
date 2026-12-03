"""Command line.

  joe evaluate posting.txt            evaluate one posting
  joe serve                           local web app
  joe detect gitlab okta ...          find which job board each company uses
  joe find                            pull new postings, filter, run JOE, write a digest
  joe decide <key> APPLY "note"       record your own call on a surfaced job
  joe export-labels                   turn your recorded calls into new eval cases
  joe gmail-login                     one-time, read-only Gmail sign-in for job-alert emails
  joe set-key                         store your Anthropic API key in the system credential store
"""
from __future__ import annotations

import argparse
import json
import sys
import webbrowser
from pathlib import Path

PRIVATE = Path("data/private")


def _profile(path: str):
    """The profile plus saved answers to JOE's questions, kept next to it in answers.yaml (D023)."""
    from .answers import load_profile

    return load_profile(path, Path(path).parent / "answers.yaml")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="joe", description="Job Opportunity Evaluator")
    sub = p.add_subparsers(dest="cmd", required=True)

    e = sub.add_parser("evaluate", help="Evaluate one posting")
    e.add_argument("posting", help="Path to posting text, or - for stdin")
    e.add_argument("--profile", default=str(PRIVATE / "profile.yaml"))

    s = sub.add_parser("serve", help="Run the local web app")
    s.add_argument("--profile", default=str(PRIVATE / "profile.yaml"))
    s.add_argument("--port", type=int, default=5050)

    d = sub.add_parser("detect", help="Find which job board a company uses (give slugs or careers/job links)")
    d.add_argument("slugs", nargs="+", help="company slugs (gitlab) or links (https://jobs.lever.co/acme/...)")

    f = sub.add_parser("find", help="Pull new postings, filter, evaluate, write a digest")
    f.add_argument("--config", default=str(PRIVATE / "finder.yaml"))
    f.add_argument("--profile", default=str(PRIVATE / "profile.yaml"))
    f.add_argument("--db", default=str(PRIVATE / "jobs.sqlite"))
    f.add_argument("--out", default=str(PRIVATE / "digests"))
    f.add_argument("--no-eval", action="store_true", help="find and filter only; no model calls")
    f.add_argument("--max-evals", type=int, help="override the per-run evaluation cap")
    f.add_argument("--no-open", action="store_true", help="don't open the digest in the browser")

    dc = sub.add_parser("decide", help="Record your own decision on a job from the digest")
    dc.add_argument("key")
    dc.add_argument("decision", choices=["APPLY", "EXPLORE", "SKIP", "apply", "explore", "skip"])
    dc.add_argument("note", nargs="?", default="")
    dc.add_argument("--db", default=str(PRIVATE / "jobs.sqlite"))

    rf = sub.add_parser("refilter", help="Re-apply the finder's filters to stored jobs after changing them (free, no network)")
    rf.add_argument("--config", default=str(PRIVATE / "finder.yaml"))
    rf.add_argument("--db", default=str(PRIVATE / "jobs.sqlite"))

    rc = sub.add_parser("recompute", help="Re-apply the current outcome rules to saved evaluations (free, no model calls)")
    rc.add_argument("--db", default=str(PRIVATE / "jobs.sqlite"))

    x = sub.add_parser("export-labels", help="Append your recorded decisions to the eval dataset")
    x.add_argument("--db", default=str(PRIVATE / "jobs.sqlite"))
    x.add_argument("--cases", default=str(PRIVATE / "cases.jsonl"))

    sub.add_parser("gmail-login", help="One-time read-only Gmail sign-in (for job-alert emails)")
    sub.add_parser("set-key", help="Store your Anthropic API key in the system credential store")
    sub.add_parser("check-key", help="Show which API key is in use (safely) and test it")
    sub.add_parser("set-workspace", help="Store a workspace ID (only for organization-scoped keys)")

    args = p.parse_args(argv)

    if args.cmd == "check-key":
        from .secrets import ANTHROPIC_KEY, WORKSPACE_ID, client_kwargs, describe_key, get_secret

        d = describe_key()
        if not d["source"]:
            print("No API key found. Run: joe set-key")
            return 1
        print(f"Key in use: {d['fingerprint']}  ({d['length']} characters)\nFrom: {d['source']}")
        print(f"Key type: {d['kind']}")
        if get_secret(WORKSPACE_ID):
            print(f"Workspace header: {get_secret(WORKSPACE_ID)}")
        if d["whitespace"]:
            print("Warning: the stored key has spaces or line breaks around it. Run joe set-key again.")
        if not d["looks_valid"]:
            print("Warning: this doesn't look like a complete Anthropic key. Run joe set-key again.")
        try:
            import anthropic

            anthropic.Anthropic(**client_kwargs(get_secret(ANTHROPIC_KEY))).models.list(limit=1)
            print("Anthropic accepted this key. ✓")
            return 0
        except Exception as exc:
            msg = str(exc)
            print(f"Anthropic rejected this key: {type(exc).__name__}: {msg[:300]}")
            if "401" in msg or "authentication" in msg.lower():
                print("\nThings to check in console.anthropic.com → Settings → API keys:\n"
                      "  1. The key's Status is Active and it hasn't expired.\n"
                      "  2. Its Scope. If it says Organization, every request must name a workspace:\n"
                      "     copy the workspace ID (wrkspc_…) from Settings → Workspaces, then run: joe set-workspace\n"
                      "     (or create a new key scoped to one workspace, e.g. Default).\n"
                      "  3. You copied the whole key with the copy button, then ran: joe set-key")
            return 1

    if args.cmd == "set-workspace":
        from .secrets import WORKSPACE_ID, delete_secret, set_secret

        ws = input("Workspace ID (wrkspc_…), or press Enter to clear: ").strip()
        if not ws:
            delete_secret(WORKSPACE_ID)
            print("Workspace ID cleared.")
        elif not ws.startswith("wrkspc_"):
            print("Workspace IDs start with wrkspc_. Nothing saved.")
            return 1
        else:
            set_secret(WORKSPACE_ID, ws)
            print(f"Saved. Requests will include anthropic-workspace-id: {ws}")
        return 0

    if args.cmd == "set-key":
        from .secrets import prompt_and_store_api_key

        prompt_and_store_api_key()
        if Path(".env").exists():
            print("A .env file still exists in this folder. It is no longer read; delete it so the key isn't synced.")
        return 0

    if args.cmd == "gmail-login":
        from .finder.alerts import CLIENT_SECRET, gmail_credentials

        gmail_credentials(interactive=True)
        print("Signed in with read-only Gmail access. The sign-in is stored in your system credential store.")
        if CLIENT_SECRET.exists():
            print(f"You can now delete {CLIENT_SECRET}; a copy is in the credential store.")
        print("Remove access any time at https://myaccount.google.com/permissions")
        return 0

    if args.cmd == "evaluate":
        from .evaluate import evaluate
        from .llm import AnthropicLLM
        from .models import Profile

        text = sys.stdin.read() if args.posting == "-" else open(args.posting, encoding="utf-8").read()
        print(evaluate(text, _profile(args.profile), AnthropicLLM()).model_dump_json(indent=2))
        return 0

    if args.cmd == "serve":
        from .web import create_app

        create_app(args.profile).run(host="127.0.0.1", port=args.port, debug=False)
        return 0

    if args.cmd == "detect":
        from .finder.sources import detect, detect_url

        print("# paste the lines that worked into data/private/finder.yaml under companies:")
        for slug in args.slugs:
            if slug.startswith("http"):
                ats, info = detect_url(slug)
                if ats:
                    print(f"  - {{name: CHANGE_ME, ats: {ats}, slug: {info}}}")
                else:
                    print(f"  # {slug}: {info}")
                continue
            try:
                r = detect(slug)
            except ConnectionError as exc:
                print(f"  # {slug}: {exc}")
                continue
            if r:
                print(f"  - {{name: {slug}, ats: {r[0]}, slug: {slug}}}   # {r[1]} open roles")
            else:
                print(f"  # {slug}: not found on Greenhouse/Ashby/Lever. Check its careers page URL "
                      f"(Workday URLs look like <tenant>.wdN.myworkdayjobs.com/<site>)")
        return 0

    if args.cmd == "find":
        from .finder.pipeline import FinderConfig, run, write_digest
        from .finder.store import Store

        cfg = FinderConfig.load(args.config)
        if args.max_evals is not None:
            cfg.max_evals_per_run = args.max_evals
        store = Store(args.db)
        profile = llm = None
        if not args.no_eval:
            from .llm import AnthropicLLM
            from .models import Profile

            profile, llm = _profile(args.profile), AnthropicLLM()
        print(f"Checking {len(cfg.companies)} companies...")
        res = run(cfg, store, profile, llm)
        path = write_digest(res, store, args.out)
        print(f"\n{len(res.new)} new, {len(res.changed)} changed, {len(res.evaluated)} evaluated, "
              f"{len(res.errors)} errors.\nDigest: {path}")
        if not args.no_open:
            webbrowser.open(path.resolve().as_uri())
        return 0

    if args.cmd == "decide":
        from .finder.store import Store

        ok = Store(args.db).record_decision(args.key, args.decision, args.note)
        print("Saved." if ok else f"No job with key {args.key!r}. Copy the key from the digest.")
        return 0 if ok else 1

    if args.cmd == "refilter":
        from .finder.filters import prefilter
        from .finder.pipeline import FinderConfig
        from .finder.store import Store

        cfg = FinderConfig.load(args.config)
        flipped = Store(args.db).refilter(lambda j: prefilter(j, cfg.filters))
        for key, ok, why in flipped:
            print(f"  {'back ' if ok else 'hidden'}  {key}  ({why})")
        print(f"Re-checked stored jobs: {sum(not ok for _, ok, _ in flipped)} hidden, {sum(bool(ok) for _, ok, _ in flipped)} back.")
        return 0

    if args.cmd == "recompute":
        from .finder.store import Store

        changed = Store(args.db).recompute_outcomes()
        for key, old, new in changed:
            print(f"  {key}: {old} -> {new}")
        print(f"Recomputed saved verdicts; {len(changed)} changed.")
        return 0

    if args.cmd == "export-labels":
        from .finder.store import Store

        store = Store(args.db)
        cases_path = Path(args.cases)
        existing = set()
        if cases_path.exists():
            for line in cases_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    existing.add(json.loads(line).get("source_key"))
        rows = store.db.execute("SELECT * FROM jobs WHERE my_decision IS NOT NULL").fetchall()
        n = 0
        with cases_path.open("a", encoding="utf-8") as out:
            for r in rows:
                if r["key"] in existing or not r["evaluation"]:
                    continue
                ev = json.loads(r["evaluation"])
                posting = ev.get("_posting")
                if not posting:
                    continue
                n += 1
                out.write(json.dumps({
                    "id": f"found_{r['key'].replace(':', '_')}", "label": r["my_decision"],
                    "label_source": "explicit", "raw_label": r["my_note"], "role": f"{r['company']} — {r['title']}",
                    "source_key": r["key"], "posting": posting,
                }, ensure_ascii=False) + "\n")
        print(f"Added {n} new labeled case(s) to {cases_path}.")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
