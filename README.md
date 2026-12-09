# ServiceMate V15 — milestone A
AI-assisted reconstruction from the verified project, not individual authorship evidence. Read-only foundation; later patches add tools, conversation and evaluation.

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
