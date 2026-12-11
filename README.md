# ServiceMate V15 — Person A (updated foundation)

Group 122 | Ajay | 2025ab05261. AI-assisted milestone with the mandatory-rule startup validation patch already applied. This is not the complete team chatbot. Use only synthetic data.

## Setup and demo

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m servicemate.foundation_demo --date 2026-10-31 --resident R-101
python -m servicemate.foundation_demo --date 2026-11-01 --resident R-101
python demo_required_rule.py
python -m pytest -v tests/test_required_rules.py
python -m pytest -q
```

Expected reference result: 26 passing tests (20 original + 6 new). The fault demo intentionally removes a policy in a temporary DB and exits successfully when validation rejects it. No Ollama required.

Open `PERSON_A_VIDEO_GUIDE.html` for full technical explanation, command output, 3:30 script, Git integration and submission evidence instructions. Raw reference outputs are under `evidence/person-a/`. The original two-file patch is under `patches/` for use on integrated main, not this already patched ZIP. Preserve original tags and teammates’ work. Review, reproduce and disclose AI assistance; reference runs are not individual authorship evidence.
