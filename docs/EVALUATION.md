# CiteWise evaluation

[Back to Engineering Validation](../README.md#engineering-validation)

This record distinguishes automated regressions, archived model evaluations, and production smoke checks. Recall@5 measures how much labeled evidence retrieval found among the first five results. Evidence coverage measures support for the statements the system assessed. Neither metric measures overall AI accuracy.

## Recorded results

![Retrieval Recall at 5 of 95 percent on the development baseline and 61.7 percent on a separate holdout baseline](images/retrieval-evaluation.svg)

| Evidence | Measured result | Interpretation |
| --- | --- | --- |
| Checked-in retrieval CI baselines | **95.0%** macro Recall@5 on development; **61.7%** on the holdout. **10 scored questions** per set. | Page-mapped excerpt fixtures with independently labeled chunks. Results describe retrieval, not answers. [Fixtures and metrics](../backend/benchmarks/retrieval_ci/README.md) |
| Historical local backend and frontend regression | **787 backend tests**, with **10 skips**; **82 frontend tests passed** and a production frontend build succeeded. | One archived local run with scratch MongoDB. Includes component and mocked checks. [Run report](../backend/benchmarks/studio_manuscript/REPORT_2026-12-03_final_stabilization.md) |
| Historical local numerical and unsupported Q&A | The report records corrected outputs on cases `q2`, `q3`, and `q9`, a remaining false rejection on `q1`, and **0/3** fabricated answers in the unsupported subset. | Small local evaluation with different model context from production. [Questions](../backend/benchmarks/research_qa/questions_2026-12.json) · [Results](../backend/benchmarks/studio_manuscript/REPORT_2026-12-03_final_stabilization.md) |
| Held-out manuscript verification | **7/15** supported labels judged correct by an AI reviewer on a 30-decision sample. | Historical reviewer-assisted check. This precision estimate and the in-product coverage score measure different things. [Evaluation notes](../backend/benchmarks/studio_manuscript/REPORT_2026-12-03_final_stabilization.md) |
| Verified-answer cache | **0 model calls** on a persistent cache hit after clearing in-memory state. Re-indexing invalidated the entry. | Mocked cache regression. [Recorded check](../backend/benchmarks/studio_manuscript/REPORT_2026-12-03_final_stabilization.md) |
| Saved manuscript and exports | **0 model calls** on reopening a completed project. **Six** final and **six** draft formats validated on separate local projects. | Local Studio and export checks. Final export depends on current review state. [Recorded check](../backend/benchmarks/studio_manuscript/REPORT_2026-12-03_final_stabilization.md) |
| Production rollout smoke checks | An authenticated request returned cited passages in about **19 s**. A separate assessment, drafting, and verification request took **96 s**. Anonymous Research capability access returned **401**. Both Ollama models were reachable by the service account over loopback at rollout. | Individual production observations, not latency percentiles or a broad quality benchmark. |

## Historical retrieval ranking experiment

The November 14, 2026 local experiment used synthetic passage fixtures. The reported latency is for warm retrieval and excludes embedding and setup. The 'Current dense' label refers to the implementation at the time of the experiment. The source report describes fixture design, scoring, and the experimental reranker. [Original retrieval benchmark report](../backend/benchmarks/retrieval_quality_report.md)

| Ranking | Recall@5 | Precision@5 | MRR | All required chunks found | Dense candidate recall | Median retrieval latency | Mean dense candidates | Mean lexical chunks scanned |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Raw Chroma top five | 0.851 | 0.284 | 0.816 | 0.789 | 0.851 | 0.451 ms | 5.0 | 0 |
| Current dense + term normalization and selection | 0.781 | 0.253 | 0.816 | 0.684 | 0.895 | 0.916 ms | 31.9 | 0 |
| Experimental lexical + RRF | 0.833 | 0.263 | 0.842 | 0.737 | 0.895 | 1.737 ms | 31.9 | 44.5 |
