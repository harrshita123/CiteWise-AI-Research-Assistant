# Final stabilization report, 3 December 2026

Scope: the 13-section "Final Stabilization and Research Quality Improvements" request. All work is uncommitted on
`main`; nothing was pushed, merged or deployed, no production data was touched and no paid provider was called. Local
model: Ollama deepseek-r1:8b, one heavy job at a time. Claim labels are by an AI reviewer; there are no
human-validated results yet. Raw outputs: `backend/storage/e2e/benchmarks/2026-12-02_v12/` (Git-ignored).

Labels: **implemented** (code + tests), **mocked** (contract tests with a fake provider), **live** (run against the
local model or real academic APIs), **unverified** (not demonstrated).

## Results by request section

| # | Item | Status |
| --- | --- | --- |
| 1 | Verification false acceptance / rejection | Implemented + live (fresh held-out set, see below). Precision of "Supported" remains the main open issue. |
| 2 | Q&A failures, exact numbers, caching, independent provider | Implemented + live for fixes; persistent verified-answer cache implemented + mocked; q1 still a false rejection. |
| 3 | Multi-paper Research Q&A | Implemented + mocked; live run executes safely but the 8B model's answers were rejected (see below). |
| 4 | External evidence Q&A with saved fixtures | Implemented (fixture search) + live: PDF and external sections separated, external claim verified. |
| 5 | Improve Writing | Implemented + live browser: preserves verified text, Keep/Discard preview, explains refusal, no repeat call on unchanged text. |
| 6 | Build on Existing Research directions | Implemented + live: Prefix-Tuning 0 -> 3 potential directions. Custom direction editable. |
| 7 | Publication versions | Implemented + mocked + live: author chooses among matched editions; final export then unblocked for that source. |
| 8 | Persistence / zero work on reopen | Implemented + live: 0 model calls, 0 prepare/acquire jobs on reopening a written project; discovery cache hits. |
| 9 | Authentication | Investigated only (no change). Proposal below needs your approval. |
| 10 | Simple UI, no em dashes | Implemented: app labels, draft notice and generated prose cleaned; quotes and titles preserved. |
| 11 | Exports | Live: final export all 6 formats; draft export all 6 formats (draft PDF fixed today). |
| 12 | Efficient testing | Component and mocked tests first; one live run per change. |
| 13 | This report | |

## What changed today (after resuming)

1. **Draft PDF export failed** (`latex_compile_failed`). Root cause: a reference with Cyrillic author names became
   `[U+0412]…` markers; at the start of a table row, after `\\`, LaTeX read `[` as a spacing argument and stopped.
   Fix: markers are braced (`{[}U+0412{]}`); PDF presentation ligatures (ﬁ, ﬂ) map to their letters. Live: draft PDF
   now compiles (176 KB) through the app. (`orchestra_export.py`, test in `test_export_references.py`)
2. **Publication editions (item 7).** When several records match a PDF's title and authors (for example the ACL
   proceedings paper and the arXiv preprint), identity checking now stores those editions. The author chooses the
   edition they read in the Library ("I read this edition"); only a verified edition that already matched the PDF can
   be chosen, and the record says the choice came from the author. No provider is called again.
   Review & Export reads the current Library status (new read-only `GET …/orchestra/reference-status`) instead of the
   status saved at writing time, and links ambiguous references to the edition choice.
   Live (Prefix-Tuning project): 3 editions listed (ACL 2021 published, arXiv v1 preprint, arXiv DOI registry record
   not selectable); choosing ACL made that reference verified; a wrong key returned 409; final export is now blocked
   only by the one genuinely unverified source (a Russian-language paper with no corroborating record).
3. **Multi-paper Q&A (item 3).** `POST /api/v1/research/compare` with 2 to 4 papers: 3 passages per paper (existing
   retrieval), one generation call with each passage labelled by study, one batched claim verification (same review as
   single-paper Q&A; labels are never part of the verified text), a deterministic guard that removes pooled estimates
   not reported by a cited passage, and a list of studies the passages do not address. UI: "Ask across papers" on the
   Research page (collapsed by default). Single-paper Q&A is unchanged.
   Mocked: 3 contract tests (2 model calls total, attribution, pooling removed, ownership and readiness checks).
   Live (two sleep-deprivation working-memory papers): runs end to end in about 2 to 3 minutes, but the local 8B model
   first attributed "61 participants" to the wrong study (correctly rejected by verification) and then wrote mostly
   "this study does not report…" statements (unsupportable, withheld). Result: an honest "not established" answer, no
   false acceptance, but no useful comparison from the local model yet.
4. **External evidence (item 4).** `scripts/run_isolated_studio.py --external-fixture <json>` replays saved
   publication excerpts in place of web search (no network). Fixture: two real 2007 PLOS Medicine papers with verbatim
   excerpts only (`benchmarks/research_qa/external_fixture_2007_exchange.json`). Live on the Neves (2022) PDF:
   "What did Ioannidis say in his reply about significant p-values near 0.05?" returned a separate "Evidence from your
   PDF" section (does not establish the answer) and an external section with one verified statement citing Ioannidis's
   reply (DOI link). 6 local model calls, 710 s. A second question ("Where did Goodman and Greenland disagree…") never
   reached external search: the PDF cites the exchange, so the assessment judged it sufficient, and the model's PDF
   claims were then rejected; the answer abstained. External fallback after a failed PDF verification is not implemented.
5. **Persistent verified-answer cache (item 2).** Fully verified PDF-only answers are stored for 30 days in
   `research_answer_cache` (keyed by prompt version, provider, every model route, owner, exact paper version and
   question). Mocked test: after the in-memory cache is cleared (as on restart) the answer is served with 0 model calls;
   a re-indexed paper misses.
6. **Quote matching** now joins PDF line-break hyphens ("condi- tion") on both sides, so real compounds still match only
   themselves. (`claim_verification._verbatim`, test added)
7. **Logs** name the actual provider: local Q&A calls now log `api_provider: Ollama (local)` instead of "OpenRouter".
8. **No em dashes** in app labels (Studio, Review, confidence labels, literature matrix, answer check, home stats), the
   draft notice ("DRAFT: …") or generated prose: model text passes `plain_dashes` (commas, or a range dash between
   numbers) and text inside quotation marks is untouched. Official titles and quotations are preserved.
9. **Library layout:** the four paper actions are one aligned, wrapping row; shared spacing tokens added.

## Verification on fresh examples (from the earlier part of this pass)

Held-out sleep-deprivation manuscript, 30 decisions, AI-reviewed: Supported precision 7/15 (46.7%), recall 7/11, false
acceptance 1/17 (5.9%), false rejection 5/13 (38.5%). Fixes made for the false-rejection causes (bibliography filter,
secondary-citation years) were checked on that same sample only, so they are not yet confirmed on unseen data.

## Research Q&A (local model, external search off)

Earlier run: 7/11 answerable questions correct, 2 pointed to the right passage without stating the answer, 2 missed;
0/3 fabricated answers on unsupported questions. After the root-cause fixes, q2, q3 and q9 are correct; q1 remains a
false rejection by the local claim verifier.

## Tokens and calls (today)

Local only: 15 model calls (multi-paper 6 including one diagnostic and one truncated run; external 9). Academic
identity re-checks: 2 papers (free APIs). Paid calls: 0. Reopening a written project: 0 model calls.

## Exports

Final (walking project): DOCX, LaTeX, BibTeX, archive, PDF, Markdown all HTTP 200, verification complete.
Draft (Prefix-Tuning project): all six download with the draft notice; final export stays blocked while a cited source
is unverified, and names it.

## Regression

Backend: 787 tests, OK (10 skipped: explicit live-model and Groq trials), run with a scratch MongoDB so database tests
were included. Frontend: 82 tests pass; TypeScript clean; production build passes.

## Authentication proposal (needs your approval, nothing changed)

Current: a signed session token with a fixed 60-minute lifetime and no refresh (`app/security.py`,
`set_session_cookie`). Long jobs run server-side and survive expiry; the browser must sign in again to see progress.
Proposal: keep the 60-minute idle timeout but make it sliding (reissue the cookie on an authenticated request once half
the lifetime has passed), add an absolute maximum (for example 12 hours) via an `auth_time` claim, and optionally a
server-side session id so sign-out and password changes revoke sessions. No unlimited sessions. the integration branch's
`audit/product-readiness` branch has related auth throttling work; it was not merged.

## Open issues and production blockers

1. "Supported" precision (47% on the fresh sample) is too low for unattended use; the local verifier still accepts some
   overstated claims.
2. Multi-paper answers from the local 8B model are not yet useful (misattribution, absence statements).
3. External fallback is not attempted when a PDF answer fails verification after the PDF was judged sufficient.
4. Local Q&A latency: about 2 to 12 minutes per question.
5. Sources without a corroborating publication record (for example the Russian-language paper) block final export by
   design; the author can replace the source or export a marked draft.
6. Sliding sessions await approval. Production deployment has not been tested with these changes (the 2 GB VPS cannot
   run the local model).

## Files changed today

Backend: `app/services/orchestra_export.py`, `app/services/publication_identity.py`, `app/routers/papers.py`,
`app/routers/orchestra.py`, `app/routers/research.py`, `app/services/manuscript_engine.py`,
`app/services/claim_verification.py`, `app/providers/openrouter_answers.py`, `app/providers/ollama_answers.py`,
`app/main.py`, `scripts/run_isolated_studio.py`; tests in `test_export_references.py`, `test_publication_identity.py`,
`test_papers.py`, `test_research.py`, `test_claim_verification.py`, `test_evidence_semantics.py`,
`test_studio_journey.py` (live-only assertions). Fixtures: `benchmarks/research_qa/external_fixture_2007_exchange.json`
and its README.
Frontend: `components/ComparePapers.tsx` (new), `pages/ResearchPage.tsx`, `pages/PapersPage.tsx`,
`services/papersApi.ts`, `services/researchApi.ts`, `studio/StudioReview.tsx`, `studio/orchestraApi.ts`, label files
(`StudioWizard`, `ManuscriptGenerator`, `model.ts`, `SectionEvidenceSearch`, `sectionConfidence.ts`,
`LiteratureMatrix`, `AnswerCheckPage`, `AnswerQualityMonitor`, `DesignPreview`, `HomePage`), `styles/edition.css`,
two frontend tests.
