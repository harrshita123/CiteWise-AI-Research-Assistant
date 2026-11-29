# PaperOrchestra integration benchmark

The four cases in `evidence_cases.json` are synthetic, have known outcomes, and exercise the same validation gates for PDF pages and XML section locators. One intentionally false numerical claim is presented with an overconfident mocked support verdict. Run them with `python -m unittest discover -s tests -p test_orchestra.py` from `backend`. The fixture is a regression set and provides no estimate of live model quality.

For a comparative evaluation, freeze a separately reviewed manifest of licensed source versions and prompts. Include proposals, reviews, completed experiments, negative results, conflicting results, and inaccessible full text across disciplines. Record the retrieved passages and expected claim status before generation. Hold these sources out of prompt and fixture development. Remove identifying information from author materials and give all configurations the same approved evidence and staged results.

| Comparison | Evidence and outputs |
| --- | --- |
| Existing CiteWise Studio | Approved sources, existing writing suggestions and verification |
| Pinned upstream PaperOrchestra | Reproduce only compatible, authorized tasks with equivalent source material and a vetted runtime |
| Integrated PaperOrchestra and CiteWise | Same evidence, project snapshots, input budgets, and manuscript sections |

Have two reviewers independently rate literature relevance, outline quality, synthesis, scope, methodology/results consistency, completeness, coherence, and originality. Report agreement and adjudicate disagreements. Check every citation locator, claim, and number against the frozen sources. Compare plotted values with author data and verify PDF compilation and export contents. Report full-text acquisition outcomes, latency distributions, dispatch counts, token usage, and vendor-reported cost by run. Report blocked and unsupported scenarios in the denominators.

The automated integration tests cover mechanics and citation gates. A blinded comparison with the original system, live model measurements, and quality thresholds all await independent review and an approved budget.
