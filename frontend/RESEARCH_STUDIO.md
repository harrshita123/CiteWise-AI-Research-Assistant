# Research Studio integration plan

## Current local workflow

1. Open **Research Studio** and choose **Start New Research** or **Build on Existing Research**. Enter a research idea or select a reference PDF.
2. Review discovery results and approve sources. **Approve recommended sources** selects up to three eligible results. Studio retrieves eligible full text and prepares an editable plan from indexed evidence.
3. Choose **Use plan and open manuscript** to apply the plan and create the initial section list in the same action.
4. Select **Generate Full Manuscript** from the document editor. CiteWise prepares missing matrix notes within the run budget, drafts empty sections, and verifies claims. The document shows verified sections as their checkpoints are saved. If a run pauses, reopen the project to resume it or accept the verified sections already available. Author approval saves those sections into the editable project.
5. Click a citation in the document to inspect its source and evidence. Use **Export DOCX** for the reviewed manuscript. Additional writing tasks, author-data figures, and export formats are under **Writing settings, figures & export formats**.

The server uses PaperOrchestra's licensed outline, synthesis, writing and refinement roles within CiteWise's permission checks, versioned evidence and resumable jobs. Discovery, acquisition and editable planning still use their authenticated Studio endpoints. The local transport uses the installed Ollama model and budgets prompt plus output before admission. On an oversized request, it removes optional manuscript context first and retains task instructions and selected evidence. A manuscript review retains excluded claims and their diagnostics, while supported text can proceed to author review. Citation checks and author review remain required for generated text.

The phase sections below record the original implementation plan.

## Phase 1 · Local writing workspace

The authenticated `/studio` route uses CiteWise's existing paper list, upload, detail, and original PDF endpoints. Library search filters the metadata already available to the signed-in user. Manually added links retain user-entered metadata and carry an unchecked identity label. Template Trace uses indexed passages, shows partial coverage when applicable, and stores excerpts alongside the reference for revisiting the plan. Drafts start with headings and empty bodies.

Drafts, approved sources, citation assessments, versions, and project context are stored in the current browser under the signed-in user's ID. Clearing browser data removes this copy. Avoid editing the same project in multiple tabs until revision-aware synchronization is implemented.

Assistant suggestions are local fixtures and require explicit review before insertion. Citation Trace records human assessments. Marking a claim supported, partially supported, or conflicting requires an approved source, locator, and passage. Section and claim counts are measured locally. Model latency, token use, and cost are unmeasured.

## Phase 2 · Owner-scoped persistence

- Add project, source, and revision endpoints under the existing FastAPI authentication dependency. Enforce owner scope at the repository and route boundaries. Recheck permission on referenced library papers when reading or writing associations.
- Version projects and revisions. Use optimistic concurrency for autosave and make retries idempotent. Use separate records for immutable draft checkpoints and bounded context to avoid growing project records indefinitely.
- Validate the local snapshot on import. Preview the project and source records before import. Verify imported projects against their browser originals before removing any local copies.
- Test user isolation, source revocation, retries, concurrent updates, storage or network failures, and migrations using an isolated test database.

## Phase 3 · Discovery, verification, and assistants

- Put academic discovery behind a single frontend contract and an authenticated server adapter. Reuse CiteWise's discovery and identity services where appropriate. Return provenance, provider, DOI or registry record, identity status, and link. Make saves and approvals explicit.
- Use the existing scoped retrieval layer for approved PDFs. Store stable passage IDs, content hashes or index versions, and page or section locators. Invalidate assessments when the claim, source, or supporting passage changes. Keep PDF and external evidence distinct.
- Use a task-based Studio provider interface. Evaluate Gemini Flash for bounded assistance and Gemini 3.1 Pro for opt-in drafting. Before integration, verify official model IDs, availability, pricing, data handling, structured output support, and quotas. Keep Studio routing independent from OpenRouter paper Q&A and its reservations.
- Retrieve only the context needed for a requested task. Call a model after explicit user action, validate structured output, and preserve review-before-insert. Record provider, model, latency, token totals, and cost in server-side diagnostics. Keep drafts, prompts, private metadata, and keys out of logs.
- Use a citation evaluator for evidence support separately from formatting and link validation. Capture uncertainty and conflicting evidence and preserve human override history.

## Phase 4 · Evaluation and rollout

Build a reviewed test set across paper types, languages, scanned and partial PDFs, and conflicting evidence. Measure relevance, grounding, citation correctness, unsupported claims, completeness, latency, tokens, and cost. Add document export, test recovery under failure, and validate staging with isolated data and mocked AI before requesting bounded live validation and approval to deploy.

## Automatic discovery · Start New Research

Finishing the planner triggers the authenticated `POST /api/v1/discovery/studio` endpoint. The server derives limited search keywords, searches Crossref and OpenAlex through the existing academic client, and ranks the signed-in user's most recent 100 ready Library PDFs alongside public records. The central academic client handles cached listings, concurrency, rate limits, and bounded 5xx retry. A first page normally uses one listing request per provider. Warm listings can serve repeat requests with zero provider dispatches.

Crossref registration, corroborated indexed metadata, and Library identity are displayed separately from evidence about findings. Open-access links are supplied by provider metadata. The ranking combines topic, problem, objectives, method mentions, citation and age signals, identity, and evidence availability. Approvals and gaps remain browser-local. The gap step summarizes only signals in supplied abstracts and titles and keeps hypotheses editable. Full-text inspection is still a separate step.

Before rollout, stage the backend and frontend together. Confirm network access to Crossref and OpenAlex, the site's configured CORS origins, and the academic coordination collection. Test one public topic with an authenticated staging account. Confirm provider cooldown, repeat-search caching, and request/operation correlation. If needed, revert the frontend and backend release together. The feature needs no project-data migration or model billing change.

## Reference-first writing and account storage

Projects now sync to the owner-scoped `studio_projects` collection. The browser copy makes drafts available while the account endpoint is unavailable. Writes include the last acknowledged revision. A conflicting browser copy can be saved as a separate project while retaining the account revision. Existing browser projects upload at first successful sync. No manual migration of MongoDB records is needed.

A writing request uses the saved project revision and one section. The server rechecks Library ownership and readiness, retrieves up to 12 passages across up to eight approved PDFs, and caches versioned retrieval for three minutes. Metadata-only publications can inform planning but supply no page evidence. Results use author-entered findings and ask for the underlying data if it is missing. Previews require user review before insertion or replacement.

The default adapter prepares local scaffolding and live passage links without an inference request. Tests inject a verifier through the Studio adapter boundary and pass its assessments through CiteWise's existing citation, quote, numeric, and scope checks. In normal use semantic verification is labeled as unrun. No new model is configured. Field-level quality, latency, token usage, and cost still need a human-reviewed evaluation set and an approved hosted-model rollout.

Stage the frontend and backend together. Check MongoDB index permissions on the new collection, account restore, conflict recovery, access denial with a second account, and writing previews against several real authorized PDFs. Keep browser copies while validating this rollout. A frontend rollback should occur before removing access to the Studio API, and the new collection can remain during rollback.

## Staged literature-review journey

The isolated journey uses FastAPI, disposable MongoDB, real PDF extraction and Chroma, fixture embeddings, and an injected Gemini response transport and semantic reviewer. Run it from `backend` with `CITEWISE_STUDIO_TEST_MONGO_URI` pointed at a disposable MongoDB and `.venv/bin/python -m unittest discover -s tests -p test_studio_journey.py -v`. It covers two subjects (bridge engineering and health-services language access), three approved PDF fixtures per subject, cross-owner controls, metadata-only sources, and a fresh-session draft recovery. A separate public search smoke test exercised Crossref and OpenAlex without sending drafts to a model.

The planned Studio roles are [Gemini 3.6 Flash](https://aistudio.google.com/docs/models/gemini-3.6-flash) for planning/light assistance and [Gemini 3.1 Pro Preview](https://aistudio.google.com/docs/models/gemini-3.1-pro-preview) for section drafts. The adapter prepares a structured GenerateContent request, accepts complete validated responses, and maps opaque aliases back to inspected passages. The editor adds citation markers, stores passage and project revision IDs, and checkpoints the pre-approval draft. The application still defaults to local previews. The Studio has no live Gemini transport configured.

Before the first live test, confirm the actual staging project's enabled model, region, quotas, data-use terms, and charges. Use a scoped server secret and an explicitly enabled, budget-limited transport with no automatic fallback. Use licensed public PDFs and fixture project data. Set a request and output cap, and stop on invalid, blocked, truncated, or rate-limited output. Verify originality, each cited page, claim support, token usage, cost, and persistence. Gemini 3.1 Pro Preview has no Gemini Developer API free tier, so obtain explicit approval for a Pro request. An eligible free-tier Flash smoke test would validate the transport on Flash, with Pro drafting still pending. [Rate limits](https://aistudio.google.com/docs/rate-limits) · [Pricing](https://aistudio.google.com/docs/pricing) · [Data-use terms](https://aistudio.google.com/docs/terms)

## Four-stage Studio workflow

Understand collects a topic and, for reference-led work, a Library PDF or upload. Local suggestions fill the plan and can be revised before writing. Research starts discovery automatically and includes optional controls for the plan, research gaps, structure, outline, and sources. Write retains the shared editor, approved evidence, and review-before-insert behavior. Review & Export checks recorded claim statuses and missing source links, exports the manuscript as Markdown, and reuses the literature matrix CSV export.

Projects retain their existing IDs and MongoDB records. Older numeric steps resume in the nearest new stage, and the new stage is saved alongside the existing project fields. The Studio structure endpoint reads the owned original PDF with the existing upload limits. It classifies layout content, groups structured abstracts, orders overlapping columns, and separates likely headings from stronger matches. Raw excerpts, counts, and pattern controls are available under Advanced Template Trace. Original PDF retrieval and answer indexing continue through their existing paths. Scans and pages without usable text are reported. Studio needs a searchable PDF to recover their text because OCR is unavailable.
