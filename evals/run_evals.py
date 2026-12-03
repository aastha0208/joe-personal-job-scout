"""Run the evaluator over a labeled dataset, apply checks and (optionally) the judge, save everything.

    python -m evals.run_evals --dataset private            # real cases (git-ignored)
    python -m evals.run_evals --dataset private --no-gates # ablation: model decides alone
    python -m evals.run_evals --dataset examples           # fictional cases, safe to publish

Outputs:
    evals/traces/<run>/<case_id>.json   full trace per case (git-ignored for private data)
    evals/results/<run>.json            per-case summary, no posting text or role names
    evals/review/<run>.csv              sheet for error analysis (open coding)
"""
from __future__ import annotations

import argparse
import csv
import json
import time
from pathlib import Path

from joe import prompts
from joe.evaluate import evaluate
from joe.llm import AnthropicLLM
from joe.models import Profile

from .checks import run_checks
from .judge import JUDGE_VERSION, judge

ROOT = Path(__file__).resolve().parent.parent
DATASETS = {
    "private": (ROOT / "data/private/cases.jsonl", ROOT / "data/private/profile.yaml"),
    "examples": (ROOT / "data/examples/cases.jsonl", ROOT / "data/profile.example.yaml"),
}


def load_cases(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", choices=DATASETS, default="private")
    ap.add_argument("--no-gates", action="store_true", help="ablation: model decides without the rules")
    ap.add_argument("--judge", action="store_true", help="also run the grounding judge")
    ap.add_argument("--model", default=None)
    ap.add_argument("--only", nargs="*", help="case ids to run")
    args = ap.parse_args(argv)

    cases_path, profile_path = DATASETS[args.dataset]
    profile = Profile.load(str(profile_path))
    llm = AnthropicLLM(**({"model": args.model} if args.model else {}))
    cases = [c for c in load_cases(cases_path) if not args.only or c["id"] in args.only]

    run = f"{args.dataset}-{'nogates' if args.no_gates else 'gated'}"
    trace_dir = ROOT / "evals/traces" / run
    trace_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for c in cases:
        t0 = time.time()
        try:
            ev = evaluate(c["posting"], profile, llm, use_gates=not args.no_gates)
        except Exception as exc:
            print(f"{c['id']}: ERROR {type(exc).__name__}: {exc}")
            rows.append({"id": c["id"], "label": c["label"], "error": f"{type(exc).__name__}: {exc}"})
            continue
        checks = run_checks(ev, c["posting"], profile)
        verdict = judge(ev, profile, llm) if args.judge else None
        trace = {"case": c, "evaluation": ev.model_dump(), "checks": checks,
                 "judge": verdict.model_dump() if verdict else None}
        (trace_dir / f"{c['id']}.json").write_text(json.dumps(trace, indent=1, ensure_ascii=False), encoding="utf-8")
        row = {
            "id": c["id"],
            "label": c["label"],
            "label_source": c.get("label_source", "explicit"),
            "pred": ev.recommendation,
            "model_pred": ev.model_recommendation,
            "allowed": ev.allowed_outcomes,
            "overridden": ev.overridden,
            "gates": {k: g.status for k, g in ev.gates.items()},
            "scores": ev.scores.model_dump(),
            "coverage": ev.coverage,
            "checks": {k: v[0] for k, v in checks.items()},
            "check_details": {k: v[1] for k, v in checks.items() if not v[0]},
            "judge": verdict.verdict if verdict else None,
            "seconds": round(time.time() - t0, 1),
        }
        rows.append(row)
        mark = "✓" if row["pred"] == row["label"] else "✗"
        print(f"{c['id']}: {mark} label={c['label']:7} pred={ev.recommendation:7} gates={row['gates']}")

    meta = {"run": run, "model": llm.model, "prompt_version": prompts.PROMPT_VERSION,
            "judge_version": JUDGE_VERSION if args.judge else None, "n": len(rows),
            "date": time.strftime("%Y-%m-%d")}
    (ROOT / "evals/results").mkdir(parents=True, exist_ok=True)
    (ROOT / "evals/results" / f"{run}.json").write_text(json.dumps({"meta": meta, "rows": rows}, indent=1), encoding="utf-8")

    review_dir = ROOT / "evals/review"
    review_dir.mkdir(exist_ok=True)
    with (review_dir / f"{run}.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["case_id", "label", "pred", "failed_checks", "judge", "open_code_note", "failure_category"])
        for r in rows:
            failed = "; ".join(k for k, ok in r.get("checks", {}).items() if not ok)
            w.writerow([r["id"], r["label"], r.get("pred", "ERROR"), failed, r.get("judge") or "", "", ""])
    print(f"\nSaved {len(rows)} traces to {trace_dir.relative_to(ROOT)}; now run: python -m evals.report")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
