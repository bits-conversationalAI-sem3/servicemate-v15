# Final submission checklist — Group 122 / V15

The assignment awards 8.5 shared marks across Tasks 1–7 and 1.5 individually for Task 8. This is a verification checklist, not a promise of full marks.

| Task | Marks | Repository evidence | Team action before submission |
|---|---:|---|---|
| 1 Design | 1 | README architecture and module mapping; `demo.py`; raw run events | Update report diagram, design tradeoffs and lifecycle with actual step-level evidence |
| 2 Prompting | 1.5 | v1/v2 prompt files, Pydantic checks, repair tests, real-provider experiment arms | Run actual LLM comparisons including category-level results, validation, repair and temperature; justify final choice |
| 3 Tools/ReAct | 2 | Tools, registry, ReAct, baseline, tests, demo slot-clash recovery | Capture final confirmation/commit, alternative slot recovery and restart output in Prayogshala |
| 4 State/memory | 2 | state, long-term store, short-term/budget strategies, `eval.restart_demo`, memory experiment | Include actual multi-date transcripts, consent/isolation and forget checks; explain comparison limits |
| 5 Model/cost | 0.75 | Model, temperature and optimization flags, provider token counters and cost metrics | Run at least two actual LLMs; record model identifiers/digest/quantization, hardware, framework version, workload and latency; justify model selection and cost |
| 6 Challenge | 0.5 | Session-date resolver, boundary and overlap tests, TR-04 | Update old grandfathered rule explanation and fee from Rs 1,000 to Rs 2,000; report current policy and extra confirmation optimization |
| 7 Report | 0.75 | Raw logs, failure/repair tests, case replies, provisional quality review | Cross-rate quality sample, add observed fixes/lessons, screenshots and evidence appendix |
| 8 Video | 1.5 individual | A/B/C/D modules, milestone links, runnable tests | Each student points to genuine commits/PRs, runs their component/test, explains problem and decision; document review of another member |

## Suggested 16-minute video

- 00:00–01:00: launch actual application, scope and architecture.
- 01:00–04:30 Ajay: rule boundary, overlapping-rule rejection, session-date cancellation behavior and actual commit/test.
- 04:30–08:00 Sihaam: unconfirmed write blocked; booking commits only after confirmation; occupied slot → alternative → fresh confirmation; show tests and commits.
- 08:00–11:30 Ria: fresh CLI process replay; demonstrate changing and deleting saved preference, actual DB evidence, and consent; show tests and commits.
- 11:30–15:00 Pankaj: demonstrate real LLM, prompt v1/v2 comparison, two-model comparison and actual logs; explain tradeoff and optimization. Do not present stub results as real LLM results.
- 15:00–16:00: conclusion, limitations and submission links.

Record one 12–20 minute Microsoft Stream video. Equal participation; verify actual timestamps and faculty access. Use only synthetic data and hide credentials. Planned timestamps are not recording evidence.

## Before tagging

1. Each member reviews the supplied AI-assisted patch and makes/verifies genuine work; preserve history, actual commit/PR URLs and review links. Do not fabricate authorship or backdate commits.
2. Run the final offline suite and the real model experiments from README in BITS Prayogshala. Keep raw output, failures, configurations and screenshots. If model availability is limited, document it rather than invent metrics. Re-run all frozen cases after a fix; retain prior failed evidence.
3. Check `docs/REPORT_UPDATES.md` against final-team logs. Update report first page with all four BITS IDs, actual variant derivation/allocation, GitHub link and Stream link. The supplied assignment allocation table gives Group 122 → V15. If the faculty provided a separate BITS-ID calculation rule, use it; do not invent one.
4. Complete individual contribution matrix with owned work, files/functions, links to actual commits/PRs, review evidence and actual video timestamps. Include meaningful AI-assistance disclosure.
5. Export `report.pdf` (max 10 main pages plus appendices). Include confirmation-before-change, failure recovery and restart screenshots/console logs; attach unedited final raw logs to the repository.
6. From a clean working tree, after reviewing and committing actual evidence, verify tests and push. Create `assignment-1` only on the real final commit and verify faculty repository access.

```bash
git status
python -m pytest -q
# After actual final changes and evidence have been committed and pushed:
git tag -a assignment-1 -m "ServiceMate V15 final assignment submission"
git push origin assignment-1
git show --stat assignment-1
git archive --format=zip --prefix=servicemate-v15/ -o ../servicemate-repository.zip assignment-1
```

If the tag already exists, inspect it rather than overwriting it. The final submission ZIP must contain `report.pdf` and the actual repository tree from that tag (extract the repository archive into the submission folder); include the raw logs, README, dependencies and test data within the repository. Name the outer ZIP using the uploading student's actual BITS ID: `<BITS_ID>_V15_MP1.zip`. Verify it opens, the links work for faculty, and no credentials or personal data are included. Only one member uploads to LMS, not email. Verify the original 28 November 2026 deadline has been extended if submitting later.
