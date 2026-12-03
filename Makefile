.PHONY: install test eval eval-ablation eval-examples report serve

install:
	pip install -e ".[dev]"

test:
	pytest -q

eval:            ## real cases, rules on, plus the grounding judge
	python -m evals.run_evals --dataset private --judge

eval-ablation:   ## same cases, model decides alone
	python -m evals.run_evals --dataset private --no-gates

eval-examples:   ## fictional cases, safe to publish
	python -m evals.run_evals --dataset examples --judge

report:
	python -m evals.report

serve:
	joe serve
