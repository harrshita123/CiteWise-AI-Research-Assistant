# Research Studio manuscript benchmarks

Local-only benchmarks of the Research Studio writing engine. They run against an **isolated** database
(`citewise_e2e_*` on the developer's MongoDB) and an isolated API (`scripts/run_isolated_studio.py`), with
local Ollama only. They never touch production data or paid providers.

## What is tracked here and what is not

| Location | Content | In Git |
| --- | --- | --- |
| `harness/` | Benchmark, audit and browser scripts | yes |
| `results_*.json` | Numbers only: calls, tokens, timing, counts, per-section words and coverage | yes |
| `ground_truth/` | Claim-review labels (claim, verdict, reviewer, note; no source passages) | yes |
| `backend/storage/e2e/benchmarks/<run>/` | Raw job output, manuscripts, quoted passages, logs, exports, screenshots | **no** (contains text from third-party papers) |

## Method (matched comparison)

`harness/compare.py` clones one prepared source project (approved sources, indexes and outline), then empties all
section text, claims, verification records and the literature matrix. It starts one *Generate Full Manuscript* job
and records measured usage from the saved job record. Every engine therefore starts from the same prepared state,
so differences come from the engine and the model, not from discovery or retrieval.

```
CITEWISE_BENCH_DB=citewise_e2e_quality .venv/bin/python benchmarks/studio_manuscript/harness/compare.py \
  --api http://127.0.0.1:8031 --source-project <prepared project id> --label <label> --out <result.json>
.venv/bin/python benchmarks/studio_manuscript/harness/audit.py <result.json>
```

- Run one model job at a time. Check decode speed first (`/api/generate` `eval_count / eval_duration`): wall time is
  only comparable between runs with similar decode speed.
- `words` in older results counts every section including References. `words_body` excludes References.
  `words_evidence` also excludes sections built from records (Keywords, Literature Search and Selection).
- Token counts are the provider-reported counts for dispatched calls (actual, not reserved).
- One run per engine cannot separate an engine effect from run-to-run variation: early choices change the evidence
  offered to later sections. Use repeated trials before claiming a quality change.

## Runs of 1 December 2026

`results_2026-12-01.json` holds the previous (commit 7994d70), v8, v9, v10 and v11 runs on the urban green space
review project, with model configuration, dataset and conditions. Only v11 has a recorded working-tree fingerprint.
The v8–v10 trees were not fingerprinted when they ran and are identified by their `ORCHESTRA_VERSION` label only.

## Precision replay and persistence checks (2026-12-03)

- `harness/precision_replay.py [--show] [--json]`: replays saved, labelled verifier decisions through the deterministic
  statement checks (no model call) and prints "Supported" precision before and after. Sets: the sleep sample (design),
  the urban sample (guard) and `ground_truth/unseen_supported_2026-12-03.json` (41 statements labelled before the rules;
  it stores claims and labels only and joins quotes and passages from the Git-ignored run folder).
- `harness/persistence_check.mjs` + `harness/count_work.py`: reopen written projects in a fresh browser session (every
  stage, refresh, second pass, Library, Research), then list every work event in the API log. Run once, restart the API,
  run again.
- `../research_qa/live_question.py`: one live `/ask` or `/compare` request against the isolated API, saved as JSON.
