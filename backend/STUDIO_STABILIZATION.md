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
