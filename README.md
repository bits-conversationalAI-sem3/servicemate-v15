# ServiceMate V15 — milestone 1

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m servicemate.foundation_demo --date 2026-10-31
python -m servicemate.foundation_demo --date 2026-11-01
python -m pytest -q
```
Frozen test plan: `eval/test_plan.yaml`. Runner arrives in D. Review and extend the starter before claiming contribution.

## B
`python -m servicemate.workflow_demo` then type `yes`. No natural language yet.

## C
`python -m servicemate.cli --provider stub --resident R-101 --date 2026-11-05 --reset-db` or `python demo.py`. Prompt v1. `python -m eval.memory_experiment --log logs/memory-c.jsonl`.
