# Person D – Memory Experiment Results

Date: 10 December 2026
Experiment: memory-comparison
Log: logs/person_d_memory_run3.jsonl

## Results

| Comparison | Result |
|---|---|
| Window memory | 103 estimated tokens; morning preference not retained |
| Summary memory | 103 estimated tokens; morning preference not retained |
| Priority budget | 477 estimated tokens; preference and rules retained |
| Proportional budget | 347 estimated tokens; preference and rules retained |
| TF-IDF retrieval | Hit@1: true |
| Recency retrieval | Hit@1: false |

## Validation
Automated tests: 71 passed.

## Limitation
Token counts use UTF-8 bytes divided by 3 as an estimate.
This experiment is synthetic/offline and is not a real-LLM evaluation.
