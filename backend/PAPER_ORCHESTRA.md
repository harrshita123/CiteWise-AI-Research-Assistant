# PaperOrchestra in CiteWise

Open Research Studio, create or resume a project, and open **Manuscript tools** in Research or Write. The existing new-idea and reference-paper entry flows prepare the research context. From the Library, **Ask this paper** opens PDF Q&A and **Add to project** sends a paper to the selected project's source-review list. Approve sources before requesting model-backed writing. For a local check with model access off, create a figure from author CSV data or an ordered process, review it, and include it in a LaTeX source archive.

## Unified writing engine (current)

Research Studio has one writing engine: the PaperOrchestra job runner (`app/services/orchestra_runs.py`). Planning, literature matrix, outline, manuscript drafting, the research assistant, figures, final verification, references and export all share the saved project and the same evidence index. Users never see agent names.

1. **Understand** — `POST /api/v1/studio/projects/{id}/understand`: one structured call returns domain (validated by `manuscript_plan.valid_domain`), problem, objectives, questions, paper type, scope and search keywords.
2. **Research** — discovery adds an open-access OpenAlex query and labels each record's `access` (`library`, `open_pdf`, `arxiv`, `open_access`, `metadata_only`). Only accessible records are recommended. `prepare` returns the plan, gaps, a paper-type outline (`manuscript_plan.build_outline`; topic-specific theme sections are capped at the number of indexed sources, so thin evidence is not spread across repeated sections) and a deterministic literature matrix (`literature_matrix.matrix_rows`, no model call, "Not reported" when absent).
3. **Write** — a `manuscript` job drafts each empty section once (`section`/`literature`), fills Keywords, Literature Search and Selection, author Results/Methods deterministically, then runs one `final_verify` stage that checks all claims in bounded batches (≤ 10 claims / 7,000 characters counting each shared passage once, split on context overflow, one retry for malformed structured output; a review naming a claim outside its batch is discarded and skipped or duplicated claims are checked once more instead of failing the batch; responses are cached only after they pass validation). On Ollama a claim with no extract sharing its proposition terms is decided Unsupported without a model call, because the local verifier may only quote such an extract, then writes Conclusion and Abstract from the *source passages* behind verified statements, wrapped in deterministic framing (`manuscript_engine.frame_summary`: the review's purpose, how many cited full-text sources remain, the narrative-review limitation, and a labelled *potential* open question from the plan; stored as `Framing`, never as verified evidence; a summary whose findings were all removed is marked `insufficient_evidence`) (section headings only, never the body text, which the local model otherwise copied verbatim), checks those in a second small batch, and builds `references`. Each drafted section records short descriptions of evidence the sources did not provide (`section.generated.missing`), shown to the author under the section. Each step is saved straight into the project (`manuscript_engine.persist`), so sections survive refresh and restart; author-written text is never overwritten, and a cancelled run cannot save a step that finished after the cancel.
4. **Citations** — section text stays clean: citation markers copied from a source passage (`[12]`, `(Smith et al., 2020)`) are stripped, and sentences that adopt a source's own voice ("we", "our survey", "this study") are rejected because they would misattribute that work. Claim-to-passage mappings live in `project.claims` (`sourceId`, `passageId`, `evidencePassages`, locator, status). Every passage a claim cites is sent to verification, and verification reads only original source text, never generated sentences used as writing context for the Abstract or Conclusion. Unknown evidence IDs drop only the offending segment.
   **Bounded revision** — generated claims judged Unsupported or Conflicting get one rewrite attempt (`revise` role, ≤ 8 claims, 4 per call) that may use only the claim's own source extracts. A rewrite is accepted only if it passes the same verifier plus the deterministic quotation, number and scope gates, is not a near-duplicate, and does not adopt a source's voice; otherwise the sentence is removed and listed in `project.verification.removed`. Accepted rewrites are listed in `project.verification.revised`. Abstract and Conclusion sentences are not revised: they restate verified body text, so an unsupported summary sentence is removed (no summary rewrite was accepted in measured runs). Revision spends only the calls left after reserving those needed by later stages (Conclusion, Abstract and their check), and the job's call estimate includes the revision calls. Verification and revision use short claim aliases, and on Ollama the structured output can only name the claims in its batch.
5. **Review & export** — `verify_manuscript` rechecks only unchecked claims. Export derives in-text citations (`citation_style`: `numeric` or `none`) and the bibliography from mappings plus validated metadata (a full-text identity that carries only title and DOI takes authors, year and venue from the approved source's registry record with the same DOI, never from a model); incomplete verification is marked as a draft in the document and the `X-CiteWise-Verification` header.

6. **Section actions** — `task: "section_action"` with `action` `regenerate` | `improve` | `expand` | `review` works on one section: draft (or, for `review`, map the author's unmapped sentences to their best indexed passages as `origin: "author"` claims), then the same batched `final_verify` on only the unchecked claims, then `references`. Regenerate/improve refuse to replace text the author wrote unless `replace: true` (the editor asks first); improve reuses the section's own evidence; expand appends from unused passages. Author claims are labelled, never removed.
7. **Purpose review** — after full-manuscript drafting, one bounded `purpose_review` call reads each section's heading, purpose and first 700 characters and may report off-purpose text, repetition, unsupported causality, hypotheses or simulations stated as findings, misattribution or summary mismatches. Only issues whose excerpt is really in that section are saved (`project.review`); nothing is rewritten automatically and a failed review does not fail the run.
8. **Evidence cues** — the literature matrix rejects keyword matches that mean something else (`literature_matrix.semantic_mismatch`) and adds a "Study design" column from the paper's own wording (`study_design`, using matrix cells plus one design-focused passage search; "Not found" when unstated). Writer passages carry `design` and `secondary` flags; a definite claim from hedged or correlational quotes is downgraded to Partially supported (`certainty_overstated`, manuscript verification only).
9. **Section confidence** — computed in the browser from saved records only (`frontend/src/studio/sectionConfidence.ts`): evidence coverage = fully supported ÷ checked factual statements; original generation support = fully supported ÷ drafted (`section.generated.tally` keeps drafted/rejected/removed/revised counts); unchecked, edited and unmapped author sentences keep a section from reading as checked. Display thresholds (85/60) are UI heuristics, not statistics.

The older `/studio/projects/{id}/write` route is retained for API compatibility but the interface no longer uses it.

## Upstream integration

The vendored revision is [d9bae997e793a015ed38bb1605be9eb58c00284f](https://github.com/google-research/paper-orchestra/tree/d9bae997e793a015ed38bb1605be9eb58c00284f). See `app/vendor/paper_orchestra/NOTICE` and the included Apache 2.0 license and asset headers.

| Agent | Integration |
| --- | --- |
| Outline | Upstream `OutlineAgent` prompt/context code, validated as an editable plan |
| Literature | Upstream `HybridLiteratureAgent` context and prompt methods with owner-approved CiteWise evidence |
| Plotting | Upstream chart and diagram planner prompts for optional caption assistance, with deterministic PyMuPDF rendering of author data |
| Section writing | Upstream `SectionWritingAgent` citation and figure context helpers and writing prompts with section-dependent inputs |
| Content refinement | Upstream refinement prompt constrained to one selected section, followed by verification |

Discovery, licensed PDF/XML acquisition, and source approval use the existing Studio workflow. CiteWise reuses Chroma passage retrieval and proof-of-access checks, rather than upstream hosted search. The upstream code-execution and vision loop is replaced by deterministic rendering. The embedded runtime does not reuse the upstream model clients, CLI or Streamlit application.

## Execution and persistence

`app/routers/orchestra.py` exposes capabilities and owner-scoped start/list/progress, cancel/resume, review, figure and export routes under `/api/v1/studio/projects`. The shared React editor uses these routes and stays on the existing account synchronization pipeline. A durable job in `orchestra_runs` snapshots approved sources, section context, paper versions, author notes and requirements. It checkpoints each stage. A request hash reuses jobs across duplicate submissions for the same owner, project version, source versions and settings. Leases fence stale workers and an interrupted dispatch keeps its reservation.

Model-backed section and refinement jobs run drafting then independent semantic checking. Manuscript continuation uses the approved outline, drafts empty sections, synthesizes literature only for a requested literature section, and leaves the abstract for last. The results stage exposes only author-supplied results from completed work. The references stage delegates to export. The renderer can produce line, bar, scatter and distribution charts from supplied CSV and diagrams from ordered author steps. Optional model caption suggestions are individual review artifacts. They cannot modify the data, chart or author's caption.

Drafts carry passage IDs, publication identity, PDF page or XML section, quotation, evidence version and claim status. Model claims are checked against known IDs and the semantic verifier's quotations, then checked by the existing CiteWise citation and numeric support gates. Users review run artifacts and approve insertion in the shared editor. A version conflict requires a fresh run. Edited generated previews require a fresh check before insertion.

Gemini Flash and Pro use a guarded REST transport. Inference is off by default and must remain off until approved. Each model dispatch first reserves usage in a shared Cloud-project ledger and then in the current job. The ledger tracks rolling minute and day usage, conservative token and spend reservations, reported usage, and estimated cost. A server timeout or missing usage retains the reservation. Provider cooldowns apply to all Studio jobs sharing that Google project. Bounded retries resume the current stage, and the existing OpenRouter Q&A quota ledger remains independent. Validated stage outputs can be reused for identical owner, project, source versions, model, and inputs. See [the stabilization and local testing guide](STUDIO_STABILIZATION.md).

Structured events include the run, stage, source and passage counts, cache outcome, duration, modeled dispatch counts, finish reason, reported tokens, and sanitized failures. Prompts, source passages and credentials are excluded from diagnostic logs. Model and evidence artifacts are stored with the owner's project context.

Ollama reports model-load, prompt evaluation, and decoding times separately from request duration. The Studio planner uses a compact structured reply for local inference. When an Ollama dispatch reaches its deadline, the worker pauses at the current checkpoint so the author can resume without repeating completed sections. Queue expiry before dispatch has its own error category.

## Verification

Use the existing backend environment and a standalone loopback MongoDB instance for job-store tests. The integration test creates and removes its own random test database.

```sh
cd backend
ORCHESTRA_TEST_MONGO=mongodb://127.0.0.1:27129 .venv/bin/python -m unittest discover -s tests -q
cd ../frontend
npm test
npm run build
```

See [the benchmark guide](benchmarks/paper_orchestra/README.md) for synthetic tests and a comparative evaluation protocol.

## Exports and live readiness

General article, CVPR 2025 and ICLR 2025 LaTeX sources, validated BibTeX, editable DOCX, and source ZIPs are available. Markdown and the CSV literature matrix remain available through the existing Studio controls. PDF compilation is optional. Set `ORCHESTRA_LATEX_IMAGE` to a trusted, preloaded Docker image pinned by digest and containing LaTeX, BibTeX and the bundled styles' dependencies. Local development (tested 2026-11-30): Colima (`brew install colima docker`, `colima start --cpu 2 --memory 2`), `docker pull texlive/texlive:latest-medium`, then pin the digest it reports (`texlive/texlive@sha256:de796af2…f75`). On macOS also set `ORCHESTRA_LATEX_WORKDIR` to a folder under `$HOME` (for example `backend/storage/latex-work`), because Colima and Docker Desktop share only `$HOME` with the container VM. References in every format describe the version that was read: an arXiv preprint is cited as `arXiv preprint arXiv:<id>` with its arXiv link, never as the later journal record; BibTeX prints the DOI/arXiv link through `\url` because `plain` styles drop `doi`/`url` fields. Before production use, compile fixtures for every venue, verify citations and figures, and confirm Docker isolation and resource limits. Compilation runs offline, as an unprivileged user, with no TeX shell escape and bounded memory, time and output.

Without Docker and a pinned image, `format: "pdf"` returns `latex_sandbox_unavailable` and the interface hides PDF export; the application never falls back to host TeX. For local validation of the generated source, compile the exported `manuscript-source.zip` offline with `pdflatex -no-shell-escape -halt-on-error` → `bibtex` → `pdflatex` ×2 in a scratch folder. That is a test step only, not an export path.

### Local live-test tools

- `scripts/run_isolated_studio.py` — API on a loopback `citewise_e2e_*` database with local storage and Ollama only (stable per-database session secret, so a restart can resume runs).
- `scripts/live_studio_e2e.py` — Start New Research journey; `--reference-pdf` runs Write Similar Research Paper; `--cancel-after N` cancels, re-reads the saved project and resumes.
- `scripts/studio_actions.py` — continue / cancel / resume / status / export every format for one project.
- `scripts/studio_run_report.py` — read-only per-stage calls, measured tokens and durations, claim statuses and tokens per word or verified claim.
- `scripts/reindex_isolated_sources.py` — rebuild a lost isolated evidence index; a source is re-indexed only if the re-acquired document has the recorded SHA-256 and chunk count.

Before enabling models, validate the configured Google model IDs, response-schema support, privacy terms, billing and per-project provider limits. Configure the verified Cloud-project limits and verify one approved trial, including restart recovery, claim judgments, attribution, usage, and cost. Only then consider staging or production. A first trial should use licensed public documents and synthetic author materials. DOCX uses general manuscript formatting. Native Word review, arbitrary template imports, independent quality review and upstream parity remain outstanding.

## Integration file map

- Upstream code, prompts, license, and venue assets: `app/vendor/paper_orchestra/`.
- API and lifecycle: `app/routers/orchestra.py`, `app/main.py`, `app/config.py`, `.env.example`.
- Runtime and persistence: `app/repositories/orchestra_runs.py`, `app/services/orchestra_agents.py`, `app/services/orchestra_runs.py`, `app/services/orchestra_materials.py`.
- Exports: `app/services/orchestra_export.py`, `app/services/orchestra_docx.py`, `app/services/orchestra_compiler.py`.
- Workspace: `../frontend/src/studio/OrchestraPanel.tsx`, `orchestraApi.ts`, `orchestraReview.ts`, `model.ts`, `StudioWizard.tsx`, `StudioEditor.tsx`, `../frontend/src/styles/studio.css`.
- Library handoff: `../frontend/src/pages/PapersPage.tsx`, `../frontend/src/pages/ResearchStudioPage.tsx`.
- Validation: `tests/test_orchestra.py`, `tests/test_telemetry.py`, `../frontend/tests/orchestraReview.test.mjs`, `benchmarks/paper_orchestra/`.

No new Python or JavaScript packages are required. The optional PDF compiler requires Docker and a preloaded TeX container.
