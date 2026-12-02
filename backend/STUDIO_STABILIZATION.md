# Research Studio stabilization and local testing

## Upstream audit

The comparison used [PaperOrchestra revision d9bae997](https://github.com/google-research/paper-orchestra/tree/d9bae997e793a015ed38bb1605be9eb58c00284f). The original batch writer assembles whole TeX manuscripts from input directories, discovers literature, invokes a section writer, then recompiles and refines with PDF-based peer and format reviews. Its plotting variant also runs generated code and can use visual review. CiteWise shares the compatible prompts and agent context helpers under the vendored license.

| Upstream capability | CiteWise implementation and boundary |
| --- | --- |
| Research outline and literature preparation | A separate editable outline; evidence and the citation bank come from approved CiteWise records. Registry discovery and lawful acquisition stay in the Studio workflow. Outline search directions are retained as artifacts. The upstream web-search and template-mutation loop is separate from CiteWise source approval. |
| Full manuscript writing | Continuation fills empty sections in the approved outline. Literature synthesis runs on request or for an empty literature section. Author text and results remain separate from generated claims. The abstract uses earlier sections and goes last. |
| Across-section refinement and iterative PDF review | The new optional review checks cross-section flow, repetition, structure and terminology in one bounded request. Every issue carries a validated excerpt. Section refinements remain reviewable suggestions. PDF-vision scoring and multi-round automated rewrites remain upstream capabilities. |
| Plotting, figures and tables | Author CSV charts and authored process diagrams render deterministically. Accepted figures transfer to DOCX and LaTeX. Automatic statistical figure selection, model-generated plotting code, image feedback, and arbitrary model-written TeX are outside the current authenticated service. |
| Batch and benchmark tools | Durable owner-scoped runs replace CLI batch directories. The automated tests check actual exports, approved evidence and recovery. Comparative scientific writing quality still requires an approved live trial and independent review. |

## Usage controls

- Leaving `STUDIO_GEMINI_ENABLED=false` disables network generation. When live access is approved, all Studio workers on the same Google Cloud project must use the same `STUDIO_GEMINI_PROJECT` and the same MongoDB ledger. Keep that identifier stable across API-key rotation. Configure app caps conservatively below both models' account limits and account for any use outside CiteWise.
- The ledger atomically limits combined rolling minute requests and input tokens, plus rolling 24-hour requests, total tokens and estimated USD microdollars. A separate per-job cap limits attempted dispatches. The shared reservation uses serialized request bytes plus an allowance and the full documented model output headroom. Settled Gemini usage replaces the daily token and cost estimates when complete usage is present. The minute input reservation remains conservative. Unknown or interrupted requests retain their reservations.
- Provider 429, 502 and 503 responses impose a shared cooldown. The retry honors an available Retry-After value and uses bounded backoff. A stage has at most two automatic retries and preserves earlier artifacts. A rolling daily exhaustion stops the run until an explicit resume. Uncertain transport or accounting failures have no automatic retry. Cost figures are estimates at published rates and cannot certify a Google invoice.
- The stage result cache is short-lived and scoped by account, project, source versions, task inputs, model and integration version. Cache hits use no dispatch. Verification reuses the exact prior draft evidence instead of searching again. It checks current source permissions and versions. All generated artifacts still go through local validation. Private inputs, API keys and raw provider messages are excluded from diagnostics.

Official model codes and structured-output capabilities were checked against [Gemini 3.6 Flash](https://aistudio.google.com/docs/models/gemini-3.6-flash), [Gemini 3.1 Pro Preview](https://aistudio.google.com/docs/models/gemini-3.1-pro-preview), [structured output](https://aistudio.google.com/docs/structured-output), [pricing](https://aistudio.google.com/docs/pricing), and [rate limits](https://aistudio.google.com/docs/rate-limits). The REST request uses the documented JSON schema subset, then validates the full local schema, citation IDs and evidence. Entitlement for the user's project and live wire behavior remain to be verified after approval.

## Run the website locally

1. Use a standalone local MongoDB database and isolated local storage. Configure the regular non-demo frontend and backend with development Google OAuth and Cloudinary credentials belonging to your test environment. Keep `STUDIO_GEMINI_ENABLED=false` and omit OpenRouter, Tavily and other model credentials for the offline walkthrough.
2. From `backend`, run `.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000`. From `frontend`, run `npm run dev`. Open [CiteWise locally](http://localhost:5173). Match the allowed origin and Google JavaScript origin to the URL used in the browser.
3. In Research Studio, start with a topic or select a paper from Library. Review and approve sources, enter Write, then open **Manuscript tools**. Use **Figures** to make a line chart from a CSV with `time,value` and two finite data rows. Accept the preview and open **Export**. Select **Include accepted figures**, then try DOCX, LaTeX or Source archive. Replay a saved activity and reopen the project to check recovery. The same Library details offer **Ask this paper** and **Add to project**.
4. PDF appears only when Docker and a trusted pinned TeX image are configured. The image must include LaTeX, BibTeX, the bundled venue style dependencies and PSNFSS fonts. Keep shell escape disabled and network isolation on. The autonomous compiler stays container-only.

### Repeat the offline regression run

Download the public test PDFs as `acl.pdf`, `plos.pdf` and `physics.pdf` into a temporary folder. The test pulls no network resources and uses a locally available MiniLM checkpoint. The papers are [Prefix-Tuning](https://aclanthology.org/2021.acl-long.353/), [Pedometer-based walking and long-term health outcomes](https://journals.plos.org/plosmedicine/article?id=10.1371/journal.pmed.1002836), and [GW190521](https://arxiv.org/abs/2009.01075). The test seeds local Library records from these copies so it can independently validate both entry modes, actual PDF extraction and Chroma retrieval, source locators, and versioned project recovery. Browser interactions separately exercise the discovery and source-review steps against a fixture API.

```sh
cd backend
export CITEWISE_TEST_MONGO_URI=mongodb://127.0.0.1:27129
export CITEWISE_STUDIO_TEST_MONGO_URI="$CITEWISE_TEST_MONGO_URI"
export CITEWISE_IDENTITY_TEST_MONGO_URI="$CITEWISE_TEST_MONGO_URI"
export ORCHESTRA_TEST_MONGO="$CITEWISE_TEST_MONGO_URI"
export CITEWISE_RUN_OUTAGE_TEST=1
export CITEWISE_STUDIO_PUBLIC_PDFS=/path/to/temporary/public-pdfs
.venv/bin/python -m unittest discover -s tests -v
cd ../frontend
npm test
npm run build
```

Immediately before stabilization the earlier command with only the Orchestra MongoDB variable discovered 527 tests, passed 506 and skipped 21. Rerunning that same code with the additional local integration fixtures passed 526 and skipped one. The exact command and logs for the historical 510-pass report were unavailable. To exercise the optional AlphaFold assertion, set `CITEWISE_NATURE_TEST_PDF` to a local copy of [the open-access Nature PDF](https://www.nature.com/articles/s41586-021-03819-2.pdf).

## Observed audit results

The stabilized suite discovers 535 tests. A full isolated run passed 534 with the optional AlphaFold PDF assertion skipped. A separate run of the classification suite passed that assertion with the publisher PDF, so all 535 backend cases passed across the two runs. Comparing test IDs against the 527-test starting baseline found zero missing cases and eight additions. The frontend passed 49 tests and built successfully. The rendered-site checks used Chrome with fixture API responses for both entry flows, evidence review, activity recovery, Library handoffs, desktop and mobile layouts, and both themes.

DOCX package checks validated citation text, relationships and embedded figure bytes. A separate generated DOCX was readable with the macOS document importer. General article, CVPR 2025 and ICLR 2025 output compiled with BibTeX, an embedded figure and its caption in a network-denied local macOS sandbox. The real compile revealed the missing upstream CVPR hyperlink package, which the exporter now includes. The application's pinned Docker execution path still needs a container-host smoke test.

The Mac backend audit also caught a native ONNX telemetry shutdown failure. CiteWise disables that uploader before initializing local embedding sessions. The successful regression run completed with a clean process exit.

## Evidence acquisition, recovery and manuscript quality (2026-11-30)

Measured on isolated `citewise_e2e_*` databases with local Ollama `deepseek-r1:8b`; no paid providers.

### Full-text acquisition (`studio_full_text.py`, `evidence_acquisition.py`, `publication_identity.py`)

Reproducing the reported precision-agriculture case (9 approved papers) indexed 1. Probing each candidate showed:
correct PDFs rejected by the identity check (image-only or issue cover page, journal masthead larger than the title,
a typeset "TITLE" label, `DOI: https://doi.org/...` not parsed), a DOI redirect to an `http://` PDF rejected, and
open-access records whose only location was a landing page. All other failures were reported as `unavailable`.

Changes: identity reads the article page behind a near-empty cover (keeping a DOI printed on it), merges tightly set
title lines, and accepts the complete title (six or more words) near the top of the front page; a printed DOI that
conflicts with the record always rejects. Redirects to `http://` are retried over HTTPS only. Landing pages are read
only for the publisher's own `citation_pdf_url` declaration. Failures are named (`access_refused`, `not_found`,
`connection_failed`, `http_only_host`, `rate_limited`, `server_error`, ...), the most informative one is kept and the
UI shows it per source. Paywalls, WAFs and bot checks are never bypassed (MDPI, AJOL and others return 403).

Same topics, same "approve the top 9" rule (`scripts/acquisition_audit.py`, topic-only discovery):

| Domain | Indexed before | Indexed after | After bounded recovery (target 8) |
| --- | --- | --- | --- |
| AI in precision agriculture | 0 / 9 | 2 / 9 | 8 (98 s, 7 attempts) |
| RAG hallucination mitigation | 1 / 8 | 3 / 8 | 8 (108 s, 5 attempts) |
| Microplastics in marine ecosystems | 2 / 9 | 3 / 9 | 8 (134 s, 8 attempts) |
| Social media and adolescent mental health | 5 / 9 | 5 / 9 | 8 (44 s, 3 attempts) |
| Exercise and glycemic control (T2D) | 2 / 9 | 3 / 9 | 8 (73 s, 9 attempts) |
| Perovskite solar cell stability | 2 / 9 | 2 / 9 | 5 (89 s, 12 attempts; target not met) |

### Evidence recovery and coverage (`evidence_recovery.py`, `POST /studio/projects/{id}/recover-evidence`)

Widens discovery (result pages 2-3 and one query per research question), keeps relevant records with a possible
open-access location, and acquires them one at a time until the target (8 for reviews, 5 otherwise), 12 attempts or
4 minutes. Coverage per research question is scored with the local embedding model (no LLM). It describes the evidence
CiteWise holds, not the literature. Recovered sources are added only when the author chooses "Find more accessible
sources". Discovery labels say "Possible open-access PDF" until full text is indexed.

### Planning and literature matrix

The shared compact context cut every requirement to 160 characters mid-word and the local model echoed it into the
plan; requirements are now shortened on a boundary, copied truncations keep the author's text, and prompt meta-talk is
cleared. The matrix stage of a manuscript run now uses one local-model call per paper that only chooses among rule-
gathered candidate sentences by ID (exact quotes, locators kept) and every choice must pass a field guard. Manual check,
8 agriculture papers: rule-based 20 cells (about 6 correct), assisted 15 cells (about 10 correct), 8 calls, 5,393
tokens. Coverage stays thin (1-3 fields per paper); missing fields read "Not found in retrieved passages". Cells are
replaced only while they still equal CiteWise's own earlier value, so author edits are kept.

### Manuscript generation

Limitations and Research Gaps rank limitation-reporting passages first; Limitations sentences must state a limitation;
Comparative Analysis needs two or more sources; a section emptied by verification gets one redraft from unused passages
(at most three per run); length targets (concise/standard/detailed) set passages and sentences per section, never
padding. Copied PDF layout debris, glued headings and another review's own voice are rejected.

Precision agriculture, Start New Research, standard length (before: reported run; after: 28 calls, 37,718 input and
9,755 output tokens, 27.5 min including 7 matrix calls): indexed sources 1 -> 8; words about 494 -> 1,261 (884 written
by the model); sections with text 9/11 -> 12/14; "Write remaining sections" (6 stages, 7 calls) then filled Limitations on its
retry (verified) and gave the Conclusion only CiteWise's framing, marked as needing evidence (14/14 with text, 1,378
words); supported/partly supported statements 9/3 -> 35/1; removed 38 -> 36; verification complete.

### Figures, tables and export

`GET /studio/projects/{id}/visual-suggestions` returns a literature comparison table (matrix quotes, two or more
studies) and a source-selection diagram with the project's real counts; nothing is inserted without the author.
Accepted tables export to LaTeX (longtable, or table* in two-column venues), DOCX and Markdown. A final export with
unverified publication metadata is refused with the affected references named; an explicitly requested draft marks them
in the bibliography and the draft notice. Affiliations that registry records list as authors are dropped (they broke
BibTeX and PDF compilation). The disclosure states author review only after the author confirms it.

### Browser walkthrough (`frontend/scripts/browser_studio_e2e.mjs`, real Chrome, isolated API)

Sign-in, Dashboard, Library, Research Q&A and the Studio entry render; the Research stage shows the Evidence panel;
the editor holds no citation markers (1,130 body words); an author edit survives a reload; the export blocker names
three unverified references and a marked DOCX draft downloads; light and dark themes render. Not covered in the browser:
starting a new project through every Research step, and cancel/resume (covered by the API lifecycle run instead).

## Follow-up evidence and verification pass

### Evidence integrity

- CiteWise reconstructs adjacent raised and lowered digits from PDF glyph positions. The GW190521 fixture retains the exponents on physical page 1 and the mass subscripts on page 4. The quote matcher rejects a flattened numeral in place of a printed exponent. Existing indexes keep their prior extraction. For supported local manuscript claims that contain numerals and cite a PDF, final verification also reads the stored original, checks its content hash, and locates the quoted passage on the physical page. This is a textual and layout check. Scanned pages, arbitrary equation layouts, and table cell associations still require human review.
- A bounded correction batch can search for another passage in the same approved indexed paper before rewriting or removing an unsupported generated claim. Semantic review, an exact supporting quote, local numerical checks, and relevance checks are required before replacing a passage. The replacement keeps the claim text, the source relationship, and the new locator. A cross-paper or multi-paper substitution is excluded because it could change attribution.
- Writing favors verified source identities and retrieves by section purpose. Abstracts and conclusions draw on verified evidence across body sections. Standard and detailed modes now allow the number of grounded sentences requested by their existing length settings. Length remains evidence-dependent.
- The matrix searches by field and keeps locators. Sample size has a separate field. Explicit source statements of nonreporting or inapplicability carry the quotation. A retrieval miss is labeled separately. Overlapping retrieved windows are deduplicated before the optional Ollama selection pass.
- The Research screen offers one automatic acquisition pass per browser session and project, with the author's opt-in and the existing acquisition budget. The manuscript still retries empty sections against different indexed passages up to its existing cap. Open-access source discovery is bounded by count and time. After the indexed-source target is met, the same opt-in can check research questions and prioritize those with no supporting passage. This can add at most two sources within the existing cap.
- Publication identity background checks and evidence indexes now have separate version fences. The social-media browser test stopped at matrix stage 5 after metadata-only timestamps changed for four sources. New runs tolerate metadata-only changes and still reject reindexing, source removal or an author edit. Existing runs retain their original version check.

### Measured local results

| Check | Observed result |
| --- | --- |
| RAG plan | The initial request stopped at the 700-token output cap. A plan-preserving request for a small outline and evidence selection completed in one local dispatch on the same saved project. |
| RAG manuscript | 5 indexed sources, 13 of 14 sections populated, 822 words, 25 supported and 3 partially supported claims, and 29 removed. It completed the 28-stage job in 21 min 22 s. The word count includes deterministic sections and remains below the target. |
| RAG manuscript inference | 26 Ollama calls, 38,517 input and 9,462 output tokens, or 1,919 tokens per supported claim. Matrix 5 calls, writing 12, verification 6, revision 3. Summed provider time 20 min. Median decoding 11.27 tokens/s, range 6.84–16.05. The planning dispatch is additional. |
| RAG attribution audit | All 22 saved PDF-backed supporting quotes in the supported and partially supported set were found at their stated original PDF pages. Six statements used XML and were outside the PDF audit. The semantic support labels are automated assessments. Several RAG sources were preprints. |
| RAG export | DOCX, LaTeX, BibTeX, source archive and compiled PDF returned HTTP 200. The PDF first page was rendered and inspected. The run preceded the final index-version and original-page changes. |
| Agriculture identity and export | DOI 10.51200/lbibf.v22i2.5800 and DOI 10.66406/gjab01202347 reverified through the identity service. DOI 10.56726/irjmets48111 returned a failed title/byline corroboration on one check and provider unavailability on a later check. The copied test project's final export gate named one source. All five marked draft formats returned HTTP 200. |

The compact planning and final-verification checks run in the existing PaperOrchestra workflow. Previous drafts and
author content are preserved. There is no model change. The recorded RAG run is not a word-count or speed comparison
with the agriculture and astrophysics baselines, which used different inputs. Use
`scripts/compare_engines_e2e.py` to compare the reconstructed per-section verification plan with the batched plan
with the same sources and prepared outline. `scripts/studio_run_report.py` reports job wall time and separate
tokens-per-supported-claim and tokens-per-verified-claim ratios.

### Local power and matched benchmark evidence

Both Battery Power and AC Power preferences report `LowPowerMode = 0`. A two-sample local benchmark
used the installed `deepseek-r1:8b` digest beginning `6995872bfe4c`, an 8,192-token context window
and a fixed 192-token output budget. It decoded at 16.16 and 16.80 tokens/s. Prompt size was 26 tokens.
Cold and warm elapsed times were 17.21 s and 11.49 s. Both samples stopped at the intended output cap.
This measures short-prompt decoding. Manuscript drafting has larger prefill and validation costs.

The stored matched-input RAG comparison used the same topic, three indexed sources and 14-section outline.
The reconstructed per-section verifier retained 667 words in 12 sections and 30 supported statements.
The uninterrupted batched run retained 970 words in 13 sections, with 31 supported, 2 partly supported and
6 unchecked statements. It removed 21 statements. The legacy job admitted 26 calls and retained telemetry
for 22 of them (39,920 tokens). The batched job recorded all 28 calls (46,262 tokens). The legacy run was
interrupted and its usage is incomplete. These totals do not establish a reduction in calls or tokens.

The compact RAG preparation used 1,239 input and 140 output tokens in 18.57 seconds. The preceding
configuration used 1,950 input and exhausted its 700-token output allowance twice, after 64.30 and 47.55 seconds. The compact
request reuses the accepted fields rather than drafting them again.

### Local outage

Ollama stopped listening during the social-media verification; affected requests returned the safe reason
`ollama_unreachable`. The macOS process exit cause was not captured. Verification now stops on this
condition and keeps unchecked claims and previously saved sections available for recovery. It does not try
later batches against the unavailable daemon. After the outage, Ollama resumed on the same loopback address
and with the same installed model. No timeout was increased.

The unresolved agriculture DOI has a matching Crossref title and year but returned an empty author list.
The original PDF has five visible authors. The publisher's issue listing gives a different author list for the
same DOI. Both facts prevent independent byline corroboration. Final export remains blocked when the manuscript
cites that work. The two reverified sources can be reviewed as replacement evidence for specific claims without
changing the author’s existing manuscript. [Original publisher PDF](https://www.irjmets.com/uploadedfiles/paper/issue_1_january_2024/48111/final/fin_irjmets1704713151.pdf) · [Publisher issue listing](https://www.irjmets.com/pastvolumeissue.php?keywor=&p=68&page=10).

### Social-media browser rerun

Chrome created a new project and recommended six sources. The author opted in to evidence recovery.
The Research screen reached 8 indexed sources out of 10 approvals, up from 5 in the first acquisition,
and prepared a 12-section outline. Cancel and resume were exercised before and after refresh.
An author edit survived in the saved project. After Ollama was restored, final verification ran against
the saved draft, and a fresh browser session displayed 20 supported statements and 17 removed.
The saved result has 742 words in 8 of 12 sections. Four of the six cited records blocked final export.
Chrome downloaded a marked DOCX draft and a Markdown copy.

The interrupted manuscript and separate final check dispatched 20 Ollama requests in total. The provider
reported 23,547 input and 6,379 output tokens for requests with usage, or 1,496.3 known tokens per supported
statement. Four failed requests reported no token counts. Summed provider duration was 11 min 46 s.
The completion check took 84 seconds from job creation to persistence, with five measured model calls.
The draft is promising for workflow validation and still needs evidence for four sections.

During the restored microplastics run, initial acquisition indexed 2 of 5 approved papers and bounded recovery
increased the indexed count to 4. A compact planning response put evidence aliases in the proposed outline.
The heading validator now drops those aliases so they cannot become manuscript sections in new plans.
The saved test manuscript was preserved.

### Matrix quality check

The RAG run populated 14 of 45 non-locator cells across five papers. The social-media browser run populated
6 of 72 across eight. These are coverage counts, not independent accuracy scores. The newest extraction
change retains exact, section-matched local candidates for omitted fields when both the deterministic scoring
and field guard accept them. It adds no model calls. The new mocked regression and explicit missing-state tests pass.
A read-only replay on the same indexes added one RAG contribution and one social-media methodology entry.
It also surfaced a false match in an Author Contributions section, which is now excluded along with
other administrative text. One previously selected RAG value was absent from the new candidate set.
This is a small observed coverage change without independent accuracy scoring.

All 20 saved social-media supporting quotes were found on the reported original PDF pages.
Three of eight indexed papers had confirmed publication identities, with two conflicting records,
two unverified records, and one temporarily unavailable. The contents of individual studies still
require expert review before submission.

The RAG workflow used 28 successful-path dispatches including topic analysis and compact preparation,
with 49,896 reported tokens. The two earlier truncated planning attempts added two dispatches and 5,300 tokens.
These counts include the recovery and redraft calls inside the manuscript job. The live source downloads
used no generative model. The latest complete regression collected 670 backend tests with 664 passed and 6 skipped. An earlier full run had one intermittent Q&A fixture failure, which passed alone and in the full rerun.
The frontend passed 55 tests and its production build.

### Retained manuscript export checks

The existing microplastics, public-health and Write Similar astrophysics manuscript snapshots
were copied to a separate isolated test account for export. All three returned HTTP 200 for DOCX,
PDF, LaTeX, BibTeX and the source archive. DOCX and ZIP archives passed integrity checks.
Their PDF title pages rendered and were visually inspected.

The retained astrophysics abstract renders a legacy numerical error. It says `∼103 M⊙`, whereas
the hash-matched original for DOI 10.3847/2041-8213/ae77f6 on physical page 1 says `∼10³ M⊙`.
The new PDF matcher accepted the original exponent and rejected the flattened legacy wording on
that page. Export success describes the generation and bibliography gates. It does not repair
existing manuscript text. The previous saved astrophysics manuscript is preserved.

### Fresh microplastics run and figure export

Bounded recovery brought the microplastics project from 2 indexed sources to 4. All four research
questions reached the local coverage threshold. The 29-stage job finished with 1,284 words, 14 sections
with text, 43 model-supported statements, 1 partly supported and 21 removed. It used 28 manuscript
calls, 40,877 input and 10,283 output tokens, and 20 min 20 s of job wall time. End-to-end time was
22 min 12 s including discovery, acquisition and planning. Manuscript decoding averaged 11.06 tokens/s.
DOCX returned HTTP 200.

Both saved PDF quotes matched their original pages. The other 42 supported or partly supported claims
used XML. A manual review found that one PDF quotation mentioned freshwater lake studies yet omitted
the organization named in its claim. The new verification guard rejects quoted names and phrases
absent from supporting excerpts. A replay of this claim exercised that check. The measured run
preceded the final quote and outline guards.

A deterministic study-selection figure for the RAG trial used zero model dispatches. After the test
reviewer accepted the figure, PDF, DOCX and source archive exported successfully. The figure appeared
on PDF page 4 and was embedded in the DOCX and source archive.

### Fresh public-health run and long-running validation

The indoor-air public-health test indexed 4 of 5 approved sources. The manuscript populated 14 of 14
sections with 1,096 words, 33 supported statements, 1 partly supported and 27 removed. Two claims kept
their wording after verification found a better section within the same approved source. The job used
27 calls, 39,380 input and 9,746 output tokens, and 19 min 8 s. End-to-end time was 20 min 10 s.
Manuscript decoding averaged 11.29 tokens/s. The DOCX export returned HTTP 200. All six stored PDF
supporting quotes matched their original pages. The 28 XML-backed statements were outside the PDF audit.

The subsequent long-run client lost its session across a host sleep interval. The API returned HTTP 401
before the next project save, while the matched comparison worker retained its artifacts. The local
validation script now signs in again once when this happens. It restricts synthetic test credentials to
loopback examples and disallows redirects. Ollama also reported component timing values larger than its
whole request duration after the sleep interval. The adapter now omits those inconsistent components
and keeps recorded tokens and elapsed request time. Run long local validation under `caffeinate -i` to
prevent idle sleep for that command without changing the stored system power settings.

### Fresh Write Similar astrophysics run

The reference uploaded and indexed 151 chunks. The local model supplied a research direction, and
the flow then acquired five indexed sources from the discovered and suggested results. The fresh
draft ended with 793 words in 12 sections, 26 supported statements and 26 removed. Three claims kept
their wording with a better verified passage. It used 25 manuscript calls, 38,729 input and 8,610
output tokens, and 24 min 4 s. End-to-end time was 26 min 22 s with the existing cached topic analysis.
Sustained decoding averaged 7.94 tokens/s. The implications section contained 57 words versus 23
in the earlier example, with a different source set. Chrome showed the selected reference, active
progress and the same final review counts.

All five fresh final exports refused an unverified reference, DOI 10.3847/2041-8213/aba493.
All five marked drafts returned HTTP 200. An original-page audit found 24 of 26 saved supporting
excerpts. Of the two mismatches, one stopped mid-word and one was a title joined to a figure label.
The current verifier excludes these incomplete extracts and caption stubs. Both forms were reproduced
in local tests. This validation does not rewrite the saved manuscript. Embedded font mappings and
complex tables still require visual source review.

The unresolved DOI was present in the public registry. For the indexed file, the extractor chose
the institutional cover as the front page, followed by a sparse download stamp. The manuscript title
and collaboration byline are on physical page 3. The registry title also contains literal subscript
markup around the solar-mass symbol. The strict lookup returned `identifier_not_corroborated`.
Final export remains gated for that exact source copy. [Institutional publication record](https://dspace.mit.edu/entities/publication/14e336d6-b671-4911-9571-21c375e5752a)

### Manuscript cost and quality by workflow

Token ratios divide reported manuscript-job tokens by fully supported statements. They include
matrix extraction, verification, correction and redraft stages. Topic analysis and project
preparation are recorded separately. Verification usage can include another pass over a
revised claim. A missing usage record is excluded from the numerator.

| Workflow | Indexed / identity confirmed | Words | Sections with text | Calls | Reported tokens / supported statement |
| --- | ---: | ---: | ---: | ---: | ---: |
| RAG hallucination mitigation | 5 / 5 | 822 | 13 / 14 | 26 | 47,979 / 1,919 |
| Social media and adolescent mental health | 8 / 3 | 742 | 8 / 12 | 20 | 29,926 known / 1,496 known |
| Microplastics | 4 / 4 | 1,284 | 14 / 14 | 28 | 51,160 / 1,190 |
| Indoor-air public health | 4 / 4 | 1,096 | 14 / 14 | 27 | 49,126 / 1,489 |
| Write Similar astrophysics | 5 / 4 | 793 | 12 / 12 | 25 | 47,339 / 1,821 |
| Precision agriculture, after original-page replay | 4 / 4 | 1,326 | 14 / 14 | 25 | 47,073 / 1,023 |

Drafting and section retries accounted for 32,173 of 49,126 manuscript tokens in the public-health run.
The matrix used 3,892 and verification and correction used 13,061. Keywords, the source-selection
account and references used zero calls. Sections with text still varied in depth. The public-health
interventions section had 29 words and the microplastics conclusion had 25. In the latter, the final
review kept only a short outcome paragraph. Across the fresh runs, the density of retained evidence
and the proportion of removed claims remain constraints on the 2,500–4,000 word target.

### Precision agriculture repeat and final export

The repeat indexed four of five approved sources. The unchanged local model made 25 manuscript
calls with 35,942 input tokens and 11,131 output tokens. The job took 31 min 55 s, and the full
workflow took 33 min 22 s, including one topic analysis and one preparation call. Sustained
decoding averaged 7.63 tokens/s. The engine filled 14 sections with 1,399 words and a 147-word
conclusion. It reported 50 supported statements and removed 19.

The original-page audit found 46 of the 50 supporting quotes. The four mismatches reused one
indexed extract that joined headings and body text. New Ollama verification checks all known
PDF-backed supporting quotes against the hash-matched original page before accepting them. A
failed comparison enters the existing bounded same-source recovery and correction pipeline.
A replacement passes the same local page check. An isolated replay found all four agriculture
and both astrophysics mismatches without another model dispatch. On a copy of the agriculture
draft, removing the four unsupported statements retained 46 model-supported statements and
1,326 words. The original saved draft was preserved.

The agriculture final export originally returned HTTP 422 for DOI 10.48084/etasr.2756. The PDF
prints the journal, year and full author name. The DOI lookup abbreviated the given names, and
the first search missed the compound family name. A title search found multiple editions. The
parser now reads the printed journal masthead, compares the printed venue and year when a trusted
identifier is absent, and can corroborate a contiguous byline with initials and a full compound
family name. The public registry then verified this DOI against the PDF. All five formats returned
HTTP 200 for the corrected local copy. The DOCX and ZIP passed integrity checks, and the compiled
PDF title page, abstract and numbered citations were visually inspected. [Publisher record](https://etasr.com/index.php/ETASR/article/view/2756)

### Matched five-source RAG comparison

Both paths used the same saved topic, outline and five indexed sources. The legacy baseline is
the earlier draft-then-verify ordering reconstructed on the current worker. It collects supported
sentences for review. The unified path saves progressively, checks claims in batches, retries empty
sections within its budget and writes a bibliography. Their automatically assessed claim totals
and assembled manuscript outputs use different acceptance rules.

| Manuscript metric | Reconstructed per-section review | Unified batched review |
| --- | ---: | ---: |
| Indexed sources | 5 | 5 |
| Local model calls | 20 | 26 |
| Input tokens | 30,383 | 38,517 |
| Output tokens | 7,058 | 9,462 |
| Reported tokens per fully supported statement | 851 | 1,919 |
| Summed provider time | 16 min 2 s | 19 min 59 s |
| Wall time | 18 min 31 s including recovery | 21 min 22 s |
| Text sections | 12 of 14 | 13 of 14 |
| Words excluding References | 1,077 | 730 |
| Fully supported / partly supported | 44 / 1 | 25 / 3 |
| Unsupported withheld or removed | 25 withheld | 29 removed |

The reconstructed run saved every model artifact before a non-progressive references stage
failed on a missing section key. It reached `awaiting_review` on resumption after the fix, with
the same 20 dispatches and token totals. The unified run spent five calls on the matrix and
used the remaining budget for drafting, final verification and revisions. This matched case
shows higher token use and fewer retained words on the unified path. The production-style
workflow checks and final exports were exercised independently of the reconstructed baseline.

## Validation of 2 December 2026 (orchestra-v11, local deepseek-r1:8b, isolated database)

All runs used local Ollama at temperature 0, the isolated `citewise_e2e_quality` database and one model job at a time.
No paid provider, production record or deployment was touched.

### Matched manuscript benchmark

All three runs cloned the same prepared project: 5 indexed sources, a 14-section review outline and an empty matrix.
"Previous" is the engine at commit 7994d70. v10 is the uncommitted engine before this session's changes. v11 is
the final state. Each column is a single run. Earlier choices change the evidence offered to later sections, so
run-to-run differences in words and statements are larger than any single change explains.

| Metric | Previous | v10 | v11 |
| --- | ---: | ---: | ---: |
| Model calls | 31 | 32 | 28 |
| Input / output tokens | 40,866 / 11,522 | 36,679 / 12,200 | 33,259 / 11,203 |
| Total tokens | 52,388 | 48,879 (−6.7%) | 44,462 (−15.1%) |
| Wall time | 24 min 14 s | 36 min 26 s¹ | 27 min 04 s |
| Sections with text | 14 / 14 | 14 / 14 | 13 / 14² |
| Words, all sections incl. References | 1,253 | 1,751 | 1,174 |
| Words excluding References | 1,098 | 1,564 | 1,019 |
| Supported / Partially supported | 42 / 1 | 43 / 9 | 36 / 5 |
| Removed by final verification | 20 | 5 | 12 |
| Drafted sentences rejected by writing checks | 45 | 53 | 49 |
| Fully supported / drafted | 39% | 39% | 35% |
| Reported tokens per fully supported statement | 1,247 | 1,137 | 1,235 |
| References verified | 5 / 7 | 6 / 8 | 5 / 7 |

¹ v10 included one 150 s+ purpose-review timeout, and decoding fell to 2.4 tokens/s at its slowest (previous run's minimum: 8.05).
² Comparative Analysis was empty: both drafts used passage IDs as sentence subjects ("p20 highlights…"), which are rejected.

Purpose review produced no result in either current-engine run (v10 timeout, v11 truncated output after 2,366 tokens).
The token reduction appears in both current-engine runs. A writing-quality improvement is not established by these single runs.

### Verifier accuracy (false acceptance and false rejection)

Every verifier decision in the v10 manuscript (52 accepted, 5 removed) was compared with the full cited passage.
The reviewer was Claude, not a domain expert. Labels are in the session record.

| Verifier status | Reviewer: Supported | Reviewer: Partial | Reviewer: Unsupported |
| --- | ---: | ---: | ---: |
| Supported (43) | 29 | 12 | 2 |
| Partially supported (9) | 2 | 4 | 3 |
| Removed as Unsupported (5) | 0 | 0 | 5 |

- Strict false acceptance (kept but unsupported by the cited passage): 5 of 52 (9.6%).
- Statements marked Supported that the reviewer judged fully supported: 29 of 43 (67%). Most of the other 12 add a clause, drop a
  hedge or chain two source sentences.
- False rejection: 0 of 5 against the cited passage. Two removed statements had support in another indexed passage, so the
  failure was in passage mapping, not verification. Writing-check rejections store only counts and could not be reviewed.
- Effect on the displayed figure: the manuscript-level evidence coverage was 83% (43 of 52). Reviewer-adjusted, it would be 60% (31 of 52).

### Improve Writing, Undo and Correct from Evidence (live browser)

- Improve Writing now counts a rewrite as carrying a verified statement only if it keeps every number, a hedge, a negation
  and any named attribution (`manuscript_engine.retains_details`). A weakened rewrite is replaced in place by the
  verified original.
- A writer bug was fixed: bracketed trailing pointers such as "…, as stated in the research (p9)." made the whole sentence count as
  leaked and be discarded. In the first live Improve run, 8 of 10 rewrites were lost this way.
- Live Improve runs: 3 (two on a copy of the benchmark Introduction, one inside the Write Similar journey). Verified
  statements lost: 0. Sections improved: 0. All three reverted, carrying 1/9, 3/9 and fewer than two thirds respectively.
  The 8B model re-drafts rather than edits: it changes hedges, drops list items and invents attributions.
- Correct from Evidence (controlled overstatement "… in all cases"): corrected to the supported wording, finished without reload,
  and left other sections unchanged. Restore was not offered after a correction. `correct_issue` now snapshots the section. A live
  restore brought back the exact 198-word text and its statements, and saved them.
- On a real review issue in the Write Similar manuscript, Correct found no supported revision within 6 s. The UI does not explain this.

### Write Similar Research Paper (full browser journey)

Reference: a CC-BY PLOS Medicine trial follow-up (pedometer walking interventions).
- Understand: 1 suggested direction, which stays very close to the reference topic. Paper type was set to "Theoretical".
- Research: 6 found and approved, 5 indexed, 5 identities verified, a 12-section outline. The run included a refresh,
  a cancel and a resume during generation.
- Manuscript: 34 calls, 46,421 input / 13,787 output tokens, about 38 min, 11 / 11 sections with text (about 1,430 words),
  42 Supported / 14 Partially supported, 28 removed, 5 / 5 references verified.
- Originality checks: statements come from all five sources (14 / 13 / 13 / 9 / 7). 4 of 63 sentences share an 8-word run with the
  reference PDF, all as attributed reports of its trial. No experiments or data were generated.

### Final export

Write Similar project, fresh browser session, no draft allowance: DOCX, LaTeX, BibTeX, ZIP and PDF all returned HTTP 200 with
`X-CiteWise-Verification: complete` and no draft fallback. DOCX and ZIP pass integrity checks. The DOCX has 62 numbered citations and the
disclosure. The PDF has 8 pages. Two LaTeX escaping defects were fixed and re-verified: U+2010 hyphens in registry author names, and the "›"
locator separator, both previously printed as `[U+…]`. The bibliography style still lowercases proper nouns in titles ("uk").

An earlier export attempt in the same journey failed because the browser session had expired. Sessions last a fixed 60 minutes
(`session_duration_minutes`), and a full local-model workflow takes longer. Saves returned 401 and no export request was sent.
Authentication was not changed.

### Regression

Backend: 722 tests, all passing with 6 skipped (explicit live-model trials and Groq) on the second full run, using a scratch MongoDB
and the public PDF fixtures. The first full run had the known intermittent Research Q&A mock failure. It passed 3/3 alone; no Q&A file
changed. Frontend: 81/81 tests and the production build pass.
