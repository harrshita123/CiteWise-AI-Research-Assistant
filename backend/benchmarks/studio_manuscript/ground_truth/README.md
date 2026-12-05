# Claim-review ground truth

Each file lists verifier decisions from one generated manuscript and an independent reviewer's label for each
claim, judged against the claim's full cited passage (Supported, Partially supported, Unsupported). Source passages
are not stored here (they are third-party text); the full review files with passages are in the Git-ignored
`backend/storage/e2e/benchmarks/*/claim_review/`.

The reviewer was an AI system, with no domain-expert validation. The labels are a working reference for internal benchmarking, not
a substitute for expert review. Correct a label in the full file and re-run `harness/verifier_eval.py` to recompute.

| Set | Decisions | Role |
| --- | ---: | --- |
| urban_v10 | 57 | development: the assertion checks were designed on it |
| urban_v11 | 42 | held out first; later used to refine the checks |
| walking_write_similar | 89 | held out first; later used to refine the checks |

Because all three sets influenced the checks, final verifier metrics are reported on fresh labelled samples from the
v12 benchmark manuscripts (`*_v12_test.json`).
