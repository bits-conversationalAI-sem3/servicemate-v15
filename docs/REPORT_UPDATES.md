# Report update notes — final submission patch

These reference results were generated from the patched uploaded repository with the deterministic stub on 10 December 2026. They are not real-model, Prayogshala, or student-authored run evidence. Replace them with final tagged team results where different.

## Changes to the earlier report

- Session-date policy replaces grandfathered cancellation and late-fee rates, to match assignment §5.2. TR-04 (20 October booking, 5 November cancellation) uses 50%, v2, fee Rs 2,000 on Rs 4,000 paid. The historical deposit stays unchanged. The late-fee estimate uses the current session rate (2% per month on/after 1 December). Update Task 6, tool descriptions, demo narration and expected-results tables. This is a deliberate specification change, not merely a prompt change.
- CLI defaults to v2. V1 remains the instruction-only comparison; v2 now includes explicit few-shot examples. Model quality is not inferred from stub behavior.
- The final evaluator retains raw events, checks actual database state and applied rule version, records model configuration, token source and timing, and rejects unavailable model names rather than silently using the stub.
- Earlier 81-test and 46,680/59,650 estimated-token figures refer to earlier code. Do not mix those with this patch.

## Newly executed reference results

| Experiment | Cases | Model-client calls | Estimated tokens | Turn p50 / p95 (ms) |
|---|---:|---:|---:|---:|
| react-v2 | 30/30 | 33 | 50,193 | 1.903 / 3.551 |
| baseline | 21/30 | 41 | 62,724 | 1.831 / 3.050 |
| confirmation-unoptimized | 30/30 | 42 | 64,103 | 2.260 / 4.182 |
| summary-memory | 30/30 | 33 | 50,181 | 1.944 / 3.882 |
| proportional-budget | 30/30 | 33 | 50,193 | 2.046 / 4.080 |
| recency-retriever | 30/30 | 33 | 50,283 | 2.291 / 4.292 |

87/87 Python tests passed; the restart replay passed all nine assertions. In the full ReAct workload: 42 assistant turns, 33 stub calls, 39 tool calls, 33/33 first-pass validations, zero repairs in this workload (separate injected-invalid-output tests cover repair), eight committed tools, zero false-success flags and zero unconfirmed tool commits. These safety counts describe the instrumented workload, not a universal guarantee.

| Category | ReAct | Baseline |
|---|---:|---:|
| memory | 5/5 | 5/5 |
| missing_details | 4/4 | 3/4 |
| multi_ask | 3/3 | 2/3 |
| multi_step | 6/6 | 4/6 |
| out_of_scope | 3/3 | 3/3 |
| rule_refusal | 4/4 | 4/4 |
| temporal | 5/5 | 0/5 |

The baseline matches ReAct on several simpler requests and has lower median turn latency in this small stub workload, but cannot complete several dependent operations. Do not present 30/30 vs 21/30 as a real-model comparison.

### Optimization and cost (Task 5)

The explicit confirmation shortcut reduces client calls from 42 to 33 (21.43%) and estimated tokens from 64,103 to 50,193 (21.70%). Both arms pass 30/30. Under the assumed 200 turns/day × 30 days = 6,000 turns/month, estimated-token workload decreases from 9,157,571 to 7,170,428 per month. These are stub-based estimates, not billed/provider token counts. Local API charges are Rs 0; compute, electricity, equipment and staff costs are excluded. Use measured provider counts and actual workload assumptions for the real-model report. Local compute cost can be estimated from measured average power × processing hours × tariff, if those data are available.

### Memory and budget (Task 4)

- Fixed short-term example: window and deterministic summary each use 103 estimated tokens; both retain recent lift/dues context and omit the earlier morning preference. Long-term consented facts preserve that preference.
- Tight synthetic context comparison: priority 477 estimated tokens, proportional 347; both retain rules and preference, proportional trims more blocks. These are stress-test values, not the normal workload average.
- Retrieval example: TF-IDF hit@1 true, recency false on one synthetic birthday-booking query; not a broad retrieval benchmark.
- Restart evidence: nine checks across five fresh processes and four dates; one booking persisted, no preference rows or saved-state payloads retained forgotten values.

### Real-model results still required

Run both local models and actual v1/v2, temperature and optimization arms. Record accuracy by category, validation/repair, provider vs estimated token counts, latency, failures, model digest/quantization, version, machine and repetition count. Compare under the same frozen workload/configuration. Choose the better model and settings only from those results. No real model was available in the patch-generation environment. HTTP adapter tests exercise a simulated endpoint, not model inference.

## Evidence index

| Evidence | File under `evidence/reference-offline/` |
|---|---|
| Unit/regression results | `pytest.txt` |
| Frozen plan results, turn-level events and case replies | `experiments/react-v2.jsonl`, `experiments/react-v2.cases.json`, `experiments/react-v2.summary.json` |
| Controlled offline comparisons | `experiments/comparison.json` and corresponding raw arm logs |
| Lifecycle, booking and recovery | `demo-console.txt`, `demo/demo.jsonl` |
| Fresh-process restart and deletion | `restart-console.txt`, `restart/checks.json`, `restart/restart.jsonl`, individual console transcripts |
| Short-term, budget, retrieval comparison | `memory.jsonl` |
| Raw log integrity | `manifest.json` (SHA-256) |
| Environment | `run_config` event in each experiment log; `dependencies.txt` |

For Task 1(d), filter a case by session ID (e.g. `TEST-MS-01`) and turn; show `llm_call` token fields, `react_step` actions/observations, `tool_call` status, `assistant_turn` and `turn_timing`. The scripted planner/tool execution does not itself consume LLM tokens; response text is rendered deterministically. Do not invent model-token figures for those stages. For real planning tokens, run `--planner llm` separately.

Quality review: see `docs/QUALITY_REVIEW.md`. Preserve reference raw events and the team's own final evidence. The final PDF and video are external deliverables and must be updated separately.

## Final integration addendum

The missing-required-rule guard adds six regressions (93 tests pass) and `demo_required_rule.py` safely injects a deleted cancellation rule in a temporary DB. `evidence/integrated-offline/` contains a fresh pytest transcript, failure demonstration, ReAct/baseline/confirmation comparison (30/30, 21/30, 30/30 respectively; estimated tokens unchanged at 50,193 versus 64,103), nine restart checks, and a four-log SHA-256 manifest. The earlier evidence directory remains unchanged (87 tests at that milestone). Use the integrated results for offline claims. No real Ollama inference was run in the packaging environment; insert measured team results before submitting. See `docs/PANKAJ_VIDEO_GUIDE.html` for exact commands and video narration.
