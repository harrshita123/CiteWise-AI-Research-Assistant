# Reviewed benchmark runner

This is an administrative evaluation interface. It accepts cases for papers owned
by the authenticated admin and checks the current PDF hash, ready status, and the
page, chunk hash, and exact quote for every supplied evidence reference. It does
not put questions or gold answers into ChromaDB.

1. Prepare a `FrozenBenchmark` JSON object with a stable version, approved cases,
   reviewer ID, gold answers, and evidence. Approval is a human review action;
   setting a field in JSON is not evidence that a review actually happened.
2. Submit it to `POST /api/v1/evaluation/benchmark/versions`. Each case's
   `reviewed_by` must equal the authenticated administrator's user ID. A given
   owner and version cannot be overwritten.
3. Run the snapshot using `POST /api/v1/evaluation/benchmark/versions/{version}/run`.
   The administrator owns all papers in that snapshot. The endpoint rechecks
   hashes and evidence on every run and saves a report. Each question uses the
   regular answer pipeline independently, without writing a chat conversation.
4. Fetch a saved report with `GET /api/v1/evaluation/benchmark/reports/{id}`.

Hit@5 on new runs means an exact gold page, chunk index, and content hash occurs
among the first five retrieved chunks. Legacy manually supplied observations
without chunk identifiers use the less precise page-only definition. Provider
errors are excluded from scores, and a rate limit stops further calls in the run.
Latency covers the answer request, not benchmark validation or human review.
Answer correctness, citation precision and coverage, and refusal accuracy are
null in automatic reports because those judgments require separate review. The
existing `/benchmark/score` endpoint can score supplied human judgments.

The admin Evaluation page can generate proposals from up to 16 evenly sampled
indexed chunks. Each proposed answerable case must include an exact quote from
one sampled chunk; missing-evidence proposals require the reviewer to check the
entire paper. Proposals are pending until reviewed. Reviewers can approve or
reject cases, then freeze approved cases from one or more proposal groups.
Saving human judgments on a frozen report computes the optional accuracy and
citation metrics; these are reviewer judgments, not automatic verification.

The system is not yet a complete universal evaluation: a curated multi-paper gold
dataset and a held-out real-paper evaluation are still needed. Sampling can miss
relevant sections, and proposed questions and labels may need correction. The existing
`retrieval_quality_report.md` documents a separate 19-question synthetic,
retrieval-only fixture; it is not a reviewed answer benchmark.
