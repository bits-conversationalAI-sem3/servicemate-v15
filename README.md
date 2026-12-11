# ServiceMate V15 — Group 122

**AIMLCZG521 · Conversational AI · Group Assignment 1**  
Apartment society helpdesk with tool-backed actions, conversation memory, and effective-dated society policies (Challenge 5: changing rules).

ServiceMate checks clubhouse availability, books/cancels slots, retrieves maintenance dues and late fees, and registers/tracks complaints. It validates structured model output, asks before writing, refuses unrelated requests, and uses only synthetic resident data. The CLI resident ID is a test identity, **not production authentication**.

## 1. Quick start (Python 3.11+)

Run from the repository root. No model server or API key is needed for offline testing.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pytest -q
python -m servicemate.cli --provider stub --resident R-101 --date 2026-11-05 --db smoke.db --reset-db
```

On Windows PowerShell, use `py -3 -m venv .venv` and `.venv\Scripts\Activate.ps1`, then the same `python` commands. `--reset-db` **deletes and reseeds the selected database**; use only with a disposable demo database. The seeded calendar is in 2026–27; pass an explicit date to reproduce demonstrations.

Try these separate messages (enter `yes` only after the requested action has been previewed):

```text
What are my dues and is the clubhouse free on 2026-11-20?
I prefer morning slots
yes
Book the clubhouse on 2026-11-20
yes
What do you remember about me?
Cancel my booking
yes
exit
```

The deterministic `stub` is a test double, not an LLM. Its results verify software behavior and must not be presented as real-model accuracy. For an actual model, use the next section.

## 2. Real LLM mode (Ollama)

Install Ollama on the execution machine using the official installation instructions (https://ollama.com/). Start `ollama serve` in another terminal if the server is not already running. Pull both models; no paid API key is needed.

```bash
ollama pull llama3.2:3b
ollama pull qwen2.5:3b
ollama list
ollama --version
python -m servicemate.cli --provider ollama --model llama3.2:3b --prompt v2 --planner scripted --resident R-101 --date 2026-11-05 --db ollama-demo.db --reset-db
```

For a model-proposed ReAct plan, pass `--planner llm`. The scripted planner is the default for controlled experiments: it holds orchestration constant when comparing the two models or prompts. The real model still performs language understanding. Both planners use the same tool validation and confirmation gate.

The default local endpoint is `http://localhost:11434`. For a different endpoint, copy `.env.example` to `.env` and configure `LLM_BASE_URL` and, if required, `LLM_API_KEY`. Never commit `.env` or real customer data. A missing requested model now causes a clear failure, not a silent fallback to the stub.

## 3. Architecture and ownership

```mermaid
flowchart TD
    UI[CLI: cli.py main] --> CM[ConversationManager.handle]
    CM --> LLM[LLMClient / structured validation]
    CM <--> STATE[ConversationState / short and long-term memory]
    CM --> R[choose_route]
    R --> D[DIRECT: response without business tools]
    R --> S[SINGLE_TOOL / run_baseline]
    R --> RE[run_react: plan / act / observe]
    S --> G[Tool registry: validation / confirmation]
    RE --> G
    G --> BT[Clubhouse and service tools]
    BT --> RULE[RuleResolver.resolve]
    BT --> DB[(SQLite)]
    RULE --> DB
    STATE --> DB
    CM --> LOG[Structured JSONL evidence]
    LLM --> LOG
    G --> LOG
```

| Component | Actual module / entry point | Milestone |
|---|---|---|
| CLI | `servicemate/cli.py: main()` | C |
| Orchestration and routing | `servicemate/conversation.py: ConversationManager.handle(), choose_route()` | C |
| LLM and structured output | `servicemate/llm/client.py: LLMClient.complete()`, `schemas.py`, `validate.py` | C/D |
| ReAct | `servicemate/react.py: run_react(), ScriptedPlanner, LLMPlanner, run_baseline()` | B |
| Tools | `servicemate/tools/registry.py: call()`, `clubhouse.py`, `service.py` | B |
| Database and seed | `servicemate/data/db.py: init_db(), connect()`, `seed_data.py: seed()` | A |
| Rules | `servicemate/rules/engine.py: RuleResolver.resolve(), assert_healthy()` | A/B |
| State | `servicemate/memory/state.py: ConversationState.save(), load()` | C |
| Memory and budget | `servicemate/memory/long_term.py`, `short_term.py` | C |
| Prompt and evaluation | `servicemate/llm/prompts/`, `eval/run_eval.py`, `eval/experiments.py`, `servicemate/obs/metrics.py` | D |

### V15 policy decision (assignment §5.2)

Use the policy **effective on the session date** when answering current-policy queries and computing a new cancellation or late-fee estimate. Rule intervals are `[effective_from, effective_to)`. The historical amount already paid and the versions recorded when booking are retained for audit; the historical deposit is not repriced. Thus a booking made on 20 October for Rs 4,000 and cancelled on 5 November 2026 is charged Rs 2,000 (50%, v2), not Rs 1,000 (25%, v1). This changes the previous grandfathered-booking interpretation to match the explicit assignment wording. Invalid or ambiguous rule timelines fail closed. Startup also rejects a missing mandatory rule ID or an empty policy catalogue (six regression tests).

## 4. Repeatable verification and demonstration

```bash
python -m pytest -q
python -m servicemate.foundation_demo --date 2026-10-31
python -m servicemate.foundation_demo --date 2026-11-01
python -m servicemate.workflow_demo
python demo_required_rule.py
python demo.py --out evidence/team-demo-01
python -m eval.restart_demo --out evidence/team-restart-01
python -m eval.memory_experiment --log evidence/team-memory-01.jsonl
```

In the workflow demo, respond `yes` to confirm. `demo.py` shows actual database changes, a version-boundary cancellation, rejection of an invalid reference, occupied-slot recovery, and renewed confirmation for an alternative. `eval.restart_demo` starts five independent CLI processes on four simulated dates with a shared database, checks consent and pending-action persistence, recalls/changes preferences, then verifies that deletion survives restart. It is stronger evidence than merely constructing a new conversation-manager object in one process.

## 5. Frozen workload and experiments

`eval/test_plan.yaml` defines 30 synthetic cases: missing details (4), multiple asks (3), out-of-scope (3), multi-step (6), rule refusals (4), memory (5), and changing rules (5). Each case uses a fresh fixture DB. Assertions check actual replies, intent, persisted records, fees and rule versions as applicable. The earlier `eval/test_plan_original.yaml` is historical. The final plan corrects the TR-04 expectation to session-date policy and should be frozen before final runs. Do not edit expectations to turn model failures into passes.

```bash
# Full offline plan (new filenames only)
python -m eval.run_eval --provider stub --log evidence/team-offline-01.jsonl
python -m eval.experiments --provider stub --out evidence/team-offline-comparison-01

# Real-model smoke test, then full controlled comparisons
python -m eval.run_eval --provider ollama --model llama3.2:3b --only MD-01,MA-01 --log evidence/llama-smoke-01.jsonl
python -m eval.experiments --provider ollama --models llama3.2:3b qwen2.5:3b --planner scripted --out evidence/team-real-01
```

The full experiment compares ReAct vs single-shot, v1 vs few-shot v2, temperature 0 vs 0.3, two model tags, confirmation optimization, window vs summary memory, priority vs proportional budget, and TF-IDF vs recency. For shorter real runs, select specific arms with `--arms react-v2 model-2 prompt-v1 temperature-03 confirmation-unoptimized baseline`; for independent repetitions, add `--repeat 2` and choose a new output directory. Real model failures are retained, not removed; a nonzero exit status is evidence to investigate. Baseline failures are expected where dependent steps are required. A smoke test is not a full benchmark.

Each run preserves raw `*.jsonl` events (including model configuration and model metadata, token source, tool calls, validation, turn timing and assertions), `*.cases.json` replies, `*.summary.json` and `comparison.json` for experiment suites. The runner refuses to overwrite evidence. Provider token counts are used when reported; otherwise the explicit UTF-8 bytes/3 estimate is recorded. Offline estimates are not actual model tokens. Latency depends on the environment; record hardware, Ollama version, model digest/quantization and repeat count for your team's report. Local Ollama per-token API charges are Rs 0; electricity, hardware, hosting and staff costs are excluded. Hosted pricing constants are illustrative and not a current quotation.

```bash
python -m servicemate.obs.metrics evidence/team-offline-01.jsonl
python -m eval.evidence_manifest evidence/team-real-01 --out evidence/team-real-01/manifest.json
```

## 6. Verified reference evidence (offline only)

The original [reference evidence](evidence/reference-offline/) is preserved unchanged. After integrating the mandatory-rule guard, [integrated offline evidence](evidence/integrated-offline/) reproduces the key results and includes fresh tests, failure demonstration, three experiment arms and restart logs. Neither directory is member-authored or a real LLM benchmark. See [report update notes](docs/REPORT_UPDATES.md) for paths and figures.

| Check | Result |
|---|---:|
| Python tests (integrated) | 93/93 |
| Frozen ReAct workload | 30/30 |
| Single-shot baseline | 21/30 |
| Fresh-process memory replay | 9/9 |
| False-success flags / unconfirmed tool commits | 0 / 0 |
| Confirmation optimization (estimated tokens) | 64,103 → 50,193 (21.70% reduction) |
| Real-model benchmark | Not yet run in this environment |

The legacy `eval/person_d_eval_results.*` files remain unchanged as historical milestone evidence. They are not the final report's source of truth. The integrated 93-test suite supersedes the earlier 87-test reference (and historical 81-test suite); use the latest 50,193-token offline figure, not 46,680. Your team should rerun the commands on the final tagged commit and report actual measurements.

For Pankaj’s exact Ollama setup, smoke test, controlled experiment commands, results display and timed narration, see [Pankaj’s video guide](docs/PANKAJ_VIDEO_GUIDE.html). Use `python -m eval.show_comparison evidence/integrated-offline/experiments/comparison.json` for a compact offline results view, or point it at the real-run comparison file.

## 7. Team contribution and submission

| Member | BITS ID | Responsibility | Code milestone |
|---|---|---|---|
| Ajay (A) | 2025ab05261 | Database, policies and architecture | [0.0.1](https://github.com/bits-conversationalAI-sem3/servicemate-v15/tree/0.0.1) |
| Sihaam (B) | 2025aa05354 | Tools and ReAct | [0.0.2](https://github.com/bits-conversationalAI-sem3/servicemate-v15/tree/0.0.2) |
| Ria (C) | 2025ab05125 | Conversation and memory | [0.0.3](https://github.com/bits-conversationalAI-sem3/servicemate-v15/tree/0.0.3) |
| Pankaj (D) | 2025aa05300 | Prompt and evaluation | [main](https://github.com/bits-conversationalAI-sem3/servicemate-v15/tree/main) |

Milestone URLs identify code snapshots, not verified individual commits or peer reviews. Include genuine commit/PR and review links in the report. Microsoft Stream video: **TBD**. Each student must own actual work, run a test and review another member's code. The patch is AI-assisted; disclose it and verify its results. No faculty access, Git tag, student identity evidence, screenshot or video is asserted by this README.

Follow [the final submission checklist](docs/SUBMISSION_CHECKLIST.md), [report update notes](docs/REPORT_UPDATES.md), and [response quality review](docs/QUALITY_REVIEW.md). Final submission requires a PDF report (max 10 pages excluding appendices), repository copy at tag `assignment-1`, test data, unedited final logs, contribution matrix, and a 12–20 minute Microsoft Stream video with faculty access. Only one member uploads the correctly named ZIP to LMS. The assignment's original deadline was 28 November 2026; verify an extension/reopened window if applicable.

## Limitations and references

This is a local educational CLI with synthetic data, not a production service. SQLite concurrency, stronger authentication, real payment handling, broader privacy analysis, repeated model trials, and more diverse datasets are future work. The context estimator is approximate and default summarization is deterministic, not generative. Inference and response quality vary by model. The repository uses Python, SQLite, Pydantic, Requests, PyYAML, Rich and pytest; consult the assignment brief and the official project documentation: https://docs.python.org/3/library/sqlite3.html, https://docs.pydantic.dev/, https://docs.ollama.com/, https://docs.pytest.org/. Cite these and acknowledge AI assistance in the final report as applicable.
