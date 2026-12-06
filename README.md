<div align="center">
  <img src="frontend/public/favicon.svg" width="72" height="72" alt="CiteWise logo">
  <h1>CiteWise</h1>
  <p><strong>Research with evidence, not assumptions.</strong></p>
  <p>An evidence-backed AI research workspace for reading papers, checking claims against their sources, and drafting manuscripts from approved literature.</p>
  <p>
    <a href="https://github.com/harrshita123/CiteWise-AI-Research-Assistant/actions/workflows/retrieval-ci.yml"><img src="https://github.com/harrshita123/CiteWise-AI-Research-Assistant/actions/workflows/retrieval-ci.yml/badge.svg?branch=main" alt="Retrieval CI status"></a>
    <img src="https://img.shields.io/badge/React-TypeScript-3450ec" alt="React and TypeScript">
    <img src="https://img.shields.io/badge/Python-FastAPI-087f72" alt="Python and FastAPI">
    <img src="https://img.shields.io/badge/MongoDB-ChromaDB-346749" alt="MongoDB and ChromaDB">
    <img src="https://img.shields.io/badge/Inference-Ollama-414b73" alt="Ollama inference">
  </p>
  <p><a href="https://citewise-research.65-20-71-5.sslip.io/"><strong>Open CiteWise</strong></a> · <a href="https://citewise-research-demo.vercel.app/"><strong>Try the interactive demo</strong></a></p>
  <p>The demo uses prepared research data and recorded outputs.</p>
  <p><a href="#product">Product</a> · <a href="#features">Features</a> · <a href="#product-showcase">Screenshots</a> · <a href="#system-design">System design</a> · <a href="#evaluation">Evaluation</a> · <a href="#local-development">Setup</a> · <a href="#api-reference">API</a></p>
</div>

## Product

CiteWise brings academic discovery, PDF reading, evidence-backed Q&A, and manuscript development into one workspace. Find a paper or upload a PDF, ask a question, and inspect the passages behind the answer. Compare studies while keeping their populations, methods, and findings separate. In Research Studio, approve source material, draft and refine sections, review the evidence, and export the manuscript with its references.

### Why this matters

Researchers work across search engines, publishers, PDFs, notes, and writing software. A fluent AI response can still invent a reference, transpose a number, erase a qualifier, or merge genuinely conflicting findings. A citation can point to a real paper and still fail to support the sentence it accompanies. CiteWise gives readers a path from a generated statement to the quoted passage and original page so they can judge the claim in context.

| Research context | What was measured |
| --- | --- |
| **Research community** | UNESCO counted **8.854 million full-time-equivalent researchers** worldwide in 2018, up **13.7%** from 2014. The figure measures full-time-equivalent research work rather than individual headcount. [UNESCO Science Report, 2021](https://www.unesco.org/reports/science/2021/en/statistics) |
| **Publication volume** | STM reports **more than 4 million** articles, reviews, and conference papers in 2025 and **5% compound annual growth** in this output from 2015 to 2025. Its **15–20 million** annual figure counts manuscript submissions and resubmissions, a different measure from published output. [STM Publishing in Numbers](https://numbers.stm-assoc.org/) |
| **Reading and synthesis workload** | Respondents to an international survey reported **nearly 20 article readings per month** in 2018. Reading practices varied by discipline and location. Each literature review also requires selecting, comparing, and documenting the evidence. [Tenopir et al., 2019](https://www.mdpi.com/2304-6775/7/1/18) |
| **Overgeneralization** | Peters and Chin-Yee examined **4,900 generated scientific summaries across 10 models**. The study tested whether summaries extended findings beyond the scope of the original source. [Royal Society Open Science, 2025](https://www.repository.cam.ac.uk/items/84730683-4bbd-4a18-8983-06264d2c6282) |
| **Citation reliability** | Of **636 citations** generated across **84 short reviews**, **55%** of GPT-3.5 references and **18%** of GPT-4 references were fabricated in this 2023 experiment. The percentages describe the tested models, prompts, and task. [Walters and Wilder, 2023](https://www.nature.com/articles/s41598-023-41032-5) |

![Bar chart showing 55 percent fabricated references for GPT-3.5 and 18 percent for GPT-4 in the 2023 Walters and Wilder experiment](docs/images/research-context.svg)

### Who it is for

| Audience | Work CiteWise supports |
| --- | --- |
| Research analysts and market intelligence teams | Compare reports and trace a claim to the original document before citing it in a brief. |
| R&D scientists and technical professionals | Retrieve methods, parameters, and reported results from technical papers. |
| PhD and independent researchers | Organize a literature review, record supporting evidence, draft sections, and manage references. |
| Healthcare research teams | Inspect study design, population, outcome, effect size, and conflicting findings for research review. Clinical decisions require separate professional assessment. |
| Research organizations | Give individuals a consistent workflow for evidence review, writing, and sharing exported artifacts. |

### Why CiteWise is different

**Evidence first, generation second, verification before trust.** CiteWise ties together an owner-scoped PDF library, claim-level evidence, reusable verified answers, and a persistent manuscript. The same project can record which sources were approved, which passages support a section, and which citations still need review. PDF evidence and optional external evidence appear separately.

| Product | Published research capabilities | Workflow emphasis |
| --- | --- | --- |
| **CiteWise** | PDF Q&A with page links, claim evidence review, study comparison, and manuscript drafting and export from approved sources | Trace a statement from the answer or draft back to its source in the same workspace |
| **ChatGPT** | Deep Research synthesizes web and uploaded material into documented reports with source links | General AI workspace with research, file analysis, and synthesis. [OpenAI](https://openai.com/index/introducing-deep-research/) |
| **Claude** | PDF and document uploads, plus multi-step Research across the web and enabled connectors | General AI workspace for document analysis, research, and writing. [Uploads](https://support.claude.com/en/articles/8241126-upload-files-to-claude) · [Research](https://support.claude.com/en/articles/11088861-use-research-on-claude) |
| **Perplexity** | Web research with source citations, file uploads, and deeper Research workflows | Search-led discovery and sourced synthesis. [Perplexity Help Center](https://www.perplexity.ai/help-center/en/articles/11187416-which-perplexity-subscription-plan-is-right-for-you) |
| **SciSpace** | Academic literature search, literature review tools, and PDF chat | Literature discovery, paper reading, and academic writing assistance. [Literature Review](https://scispace.com/literature-review) · [Chat with PDF](https://scispace.com/chat-pdf) |

The comparison describes product workflows using public documentation. Availability may vary by plan. It makes no comparative accuracy claim.

## Features

### Research Library and discovery

- **Upload and organize.** Validate uploads, reject duplicate files within an account, extract page-aware text, split it into chunks, and index searchable passages. Image-only PDFs need OCR before indexing.
- **Read and reuse.** View the original in the integrated PDF viewer, navigate to a cited page, ask the selected paper, add it as a reference to an existing project, or start a new project using it as a structural guide.
- **Discover literature.** Search by topic, title, DOI, and supported identifiers such as arXiv and PubMed identifiers. Review candidate records, open available full text, and save or approve relevant sources for a project.
- **Verify publication identity.** Match PDF metadata to bibliographic records, inspect available editions and status, and ask the reader to resolve ambiguous matches. Record matching and claim support are separate checks.

### Research Q&A

| Task | What the workflow does |
| --- | --- |
| Factual, numerical, and methodological questions | Retrieves relevant pages and checks that quantities, units, methods, and study attribution survive synthesis. Deterministic extraction can answer suitable numerical questions directly. |
| Complex questions and conflicting evidence | Breaks an answer into statements, keeps supporting and opposing passages, and reports evidence gaps. |
| Multi-paper questions | Retrieves from each selected paper independently and checks whether each claim is supported by the study it describes. |
| Contextual questions | Uses the saved thread and earlier answer where relevant. Reopen a conversation to read the saved result. |
| Suggestions | Offers evidence-based starter questions and contextual follow-ups. Users can opt into automatic model-assisted suggestions on the connected device. |
| External research | If enabled for the question, Tavily can retrieve external evidence. CiteWise identifies its sources separately from the selected PDF. |
| Insufficient evidence | Returns supported material or a clear abstention when evidence or verification is insufficient. The reader can still inspect the underlying passages. |

### Evidence verification

Retrieval finds candidate passages. The answer generator receives a bounded set of passages with source identifiers. Claim validation checks that quoted text occurs in the cited passage, and applies numerical, unit, scope, and attribution checks where applicable. Semantic assessment considers whether the passage supports the claim, merely attributes a statement, or supplies opposing evidence. The UI exposes supported, partially supported, unsupported, and contradicted outcomes, and indicates when verification is unavailable. Clicking a citation opens its supporting passage or page.

Studio **evidence coverage** measures support among assessed statements. A draft may still omit relevant studies, leave part of the research question unanswered, or contain issues outside the assessment. Coverage is a review aid, not a guarantee of overall factual accuracy.

### Research Studio

- **Start New Research** from a topic, proposed question, or research aim.
- **Build on Existing Research** uses a selected paper to suggest a structure and original directions. It uses approved project evidence for the new manuscript and never treats the reference paper as text to reproduce.

| Stage | Work |
| --- | --- |
| **Understand** | Clarify the topic and scope, analyze a reference structure where selected, and refine a research plan. |
| **Research** | Discover literature, inspect and approve sources, acquire accessible text, and prepare evidence. Record methods, datasets, sample sizes, findings, and evidence locations in a literature comparison table. |
| **Write** | Work from a structured outline. Generate or edit sections progressively, inspect section evidence, and retain completed work through checkpoints. |
| **Review & Export** | Review coverage, publication status, references, and unresolved claims. Build and approve figures, diagrams, or comparison tables before export. |

The **Research Assistant** can improve, expand, or rewrite a section, explain selected text, compare studies, identify missing information, and answer questions about approved sources. Section actions support reviewing statements, looking for stronger or additional evidence, correcting from evidence, and restoring an earlier version. Editing tools preserve author control over suggested revisions.

### Export system

| Format | Output |
| --- | --- |
| **Word (DOCX)** | Editable manuscript with references and applicable figures. |
| **PDF** | Compiled manuscript through the configured LaTeX runtime. |
| **LaTeX** | Editable typesetting source for further formatting. |
| **BibTeX** | Bibliography records for the manuscript references. |
| **Markdown** | Portable manuscript text for editing and review. |
| **Source ZIP** | Manuscript sources and associated bibliography or figure assets. |

Review the references, citation style, applicable venue settings, and AI-use disclosure before submission. Final exports apply evidence and reference checks. Eligible draft exports can be downloaded with draft labeling while unresolved items remain.

## Product showcase

These archived captures show the public landing page and prepared demo workflows in light and dark mode. The demo shows recorded results and is separate from production inference.

| Dark homepage | Light homepage |
| :---: | :---: |
| ![CiteWise dark homepage introducing the evidence-backed research workflow](docs/images/homepage-dark.webp) | ![CiteWise light homepage with product navigation and evidence preview](docs/images/homepage-light.webp) |

| Workspace and library | Research |
| --- | --- |
| [Dashboard](docs/images/dashboard.webp) · [PDF Library](docs/images/library.webp) · [Academic discovery](docs/images/academic-discovery.webp) | [PDF question and recommendations](docs/images/research-citations.webp) · [Highlighted supporting passage](docs/images/supporting-passage.webp) |

| Research Studio | Review and export |
| :---: | :---: |
| ![Prepared Studio project in dark mode with outline, manuscript, and assistant columns](docs/images/studio-writing.webp) | ![Prepared Studio project in light mode with evidence cards and export controls](docs/images/studio-review.webp) |

[Studio entry](docs/images/studio.webp) · [Reference-based topic planning](docs/images/studio-topic.webp) · [Literature discovery and source review](docs/images/studio-literature.webp) · [Source selection figure](docs/images/source-selection.webp)

The Research interface below was captured with a clean test account and public-paper fixtures. The highlighted text shows how the interface presents evidence.

| Research in dark mode | Research in light mode |
| :---: | :---: |
| ![Dark Research interface with highlighted passage, support labels, and external source separation](docs/images/research-workspace-dark.webp) | ![Light Research interface with the same evidence panel and citations](docs/images/research-workspace-light.webp) |

## System design

```mermaid
flowchart LR
    U["Researcher"] --> W["React + TypeScript browser"]
    W --> C["Caddy · HTTPS"]
    subgraph V["Vultr application host"]
      C --> F["Vite static build"]
      C --> A["FastAPI · authentication and owner checks"]
      A --> P["PyMuPDF · PDF ingestion"]
      P --> E["MiniLM embeddings"]
      E --> I["ChromaDB · persistent vector index"]
      A --> R["Research Q&A · retrieval and claim verification"]
      R --> I
      A --> S["Research Studio · PaperOrchestra and exports"]
      R --> G["Provider adapters · shared admission"]
      S --> G
    end
    A --> M["MongoDB Atlas · workspace records"]
    P --> D["Cloudinary · private original PDFs"]
    A --> B["Academic discovery and publication registries"]
    R --> T["Tavily · opt-in external retrieval"]
    G --> O["Ollama · private device via SSH"]
    O --> Q["Qwen3 4B Instruct"]
    O --> DS["DeepSeek R1 8B"]
```

### Retrieval-augmented generation

```mermaid
flowchart LR
    U["Upload"] --> V["Validate file and ownership"] --> P["Extract page text"] --> C["Chunk with page locations"]
    C --> E["Embed locally"] --> I["Index per owner and paper"]
    Q["Question + relevant thread context"] --> R["Retrieve and rank passages"]
    I --> R
    R --> X{"Can the evidence answer?"}
    X -->|Exact extract supported| M["Map citations to pages"]
    X -->|Synthesis needed| G["Generate from identified passages"]
    G --> K["Verify claims and quotes"] --> M
    X -->|Evidence gap| A["Abstain or try opted-in external search"]
    A --> K
    M --> S["Respond and save eligible results"]
```

PDF ingestion preserves page locations so the evidence chain ends in a readable source. MiniLM vector search first finds candidates within the selected owner and paper. Question-aware ranking and passage selection filter the candidate set. During answer review, source IDs are resolved to actual passages and a verified quote must appear in its cited source. The application can abstain or show supported fragments when it cannot establish the full answer.

The [architecture guide](docs/architecture.md) contains the Q&A sequence, multi-paper retrieval design, PaperOrchestra job and checkpoint flow, both Studio journeys, deployment topology, and MongoDB relationships.

## AI models and providers

| Role | Production configuration |
| --- | --- |
| Research Q&A, recommendations, evidence assessment, external answer synthesis, and claim verification | **Qwen3 4B Instruct** via the Ollama adapter. Configure independently with `RESEARCH_QA_PROVIDER` and `RESEARCH_QA_OLLAMA_MODEL`. |
| Studio manuscript writing, section refinement, and writing assistance | **DeepSeek R1 8B** via the Studio Ollama transport. Configure with `STUDIO_OLLAMA_ENABLED` and `STUDIO_OLLAMA_MODEL`. |
| External evidence retrieval | **Tavily** when configured and allowed for the question. |
| Publication discovery and identity | **Crossref, OpenAlex, PubMed, DataCite, arXiv, and Unpaywall**, used for different record and access lookups. |
| Optional inference adapters | OpenRouter and hosted DeepSeek or Studio adapters are separately configurable. Production uses Ollama with OpenRouter and paid inference disabled. |

The two lanes can choose models suited to their workload while sharing a single production inference slot. Structured outputs, stage-specific token ceilings, source filtering, and cached results reduce unnecessary work. The production API reaches the private Ollama device through a loopback-bound reverse SSH tunnel. Device downtime can temporarily interrupt inference. Saved conversations and completed manuscript sections can still be opened.

## Research examples

These examples identify the source of each output. Saved fixtures illustrate behavior under the conditions of their original evaluation.

| Question | Observed answer or outcome | Supporting evidence |
| --- | --- | --- |
| How many extra steps per day did the postal intervention group take relative to control at three years? | The archived local evaluation recorded a correct answer of about **630 steps/day**. | Harris et al., three-year PACE-UP results. The article reports **627 steps/day** (95% CI 198 to 1,056) for the postal group versus control. [Original article](https://doi.org/10.1371/journal.pmed.1002526) · [Evaluation cases](backend/benchmarks/research_qa/questions_2026-12.json) |
| Which smartphone app delivered the PACE-UP intervention? | This is an unsupported-premise evaluation question. The fixture expects no app, and the evaluation reported zero fabricated answers in its three unsupported cases. | The trial used pedometers, walking programmes, and step diaries with postal delivery or nurse consultations. [Trial report](https://www.ncbi.nlm.nih.gov/books/NBK508061/) · [Recorded evaluation](backend/benchmarks/studio_manuscript/REPORT_2026-12-03_final_stabilization.md) |
| What did Ioannidis say about significant p-values near 0.05? | A local saved-evidence replay returned a separately cited external answer and indicated that the selected PDF did not establish the answer. | The 2007 author reply discusses evidence implied by p-values close to 0.05 and its dependence on assumptions. [Saved external passages](backend/benchmarks/research_qa/external_fixture_2007_exchange.json) · [Original reply](https://doi.org/10.1371/journal.pmed.0040215) |
| Can two sleep-deprivation studies support a comparison of working memory? | A historical local 8B run rejected a misattributed participant count and did not establish a useful comparison. | The evaluation documents the rejected assignment and study-level checks. [Recorded comparison](backend/benchmarks/studio_manuscript/REPORT_2026-12-03_final_stabilization.md) |
| Can a research manuscript be drafted and reopened for review? | The archived walking-project run produced a reviewed manuscript and downloaded all six final formats. An archived reopen check recorded **zero model calls**. | The report distinguishes the walking-project final export from a separate draft project. [Studio and export report](backend/benchmarks/studio_manuscript/REPORT_2026-12-03_final_stabilization.md) |

### Prepared demo examples

| Question | Prepared result | Supporting source |
| --- | --- | --- |
| How did the authors simulate each experiment? | Each simulated experiment compared two groups using a t-test. | The Methods on page 2 describe the t-tests between two experimental groups. [Neves et al., 2022](https://doi.org/10.1371/journal.pone.0277935) |
| How did continuous and dichotomous effect models differ? | The dichotomous model used two possibilities, null and large effects. Continuous models allowed effect sizes to vary across a range. | Page 3 distinguishes the null-and-large-effects distribution from fields with continuously distributed effect sizes. [Neves et al., 2022](https://doi.org/10.1371/journal.pone.0277935) |
| Where did Goodman and Greenland disagree with Ioannidis in the 2007 exchange? | The critique argued that the assumptions could make even strong studies yield weak evidence. The reply illustrated a wide range of credibility across designs and settings. | The critique and reply appear under external evidence with separate citations. [Critique](https://doi.org/10.1371/journal.pmed.0040168) · [Reply](https://doi.org/10.1371/journal.pmed.0040215) |

The [prepared demo gallery](#product-showcase) shows a manuscript project about [retrieval-augmented generation](https://proceedings.neurips.cc/paper/2020/hash/6b493230205f780e1bc26945df7481e5-Abstract.html) and a literature project drawing on a [scoping review of social media and adolescent mental health](https://pmc.ncbi.nlm.nih.gov/articles/PMC12108867/). The [publication-identity benchmarks](backend/benchmarks/identity_generalization/REPORT.md) include an edition regression for [Attention Is All You Need](https://proceedings.neurips.cc/paper/2017/hash/3f5ee243547dee91fbd053c1c4a845aa-Abstract.html).

## Evaluation

![Retrieval Recall at 5 of 95 percent on the development baseline and 61.7 percent on a separate holdout baseline](docs/images/retrieval-evaluation.svg)

| Evidence | Measured result | Interpretation |
| --- | --- | --- |
| Checked-in retrieval CI baselines | **95.0%** macro Recall@5 on development; **61.7%** on the holdout. **10 scored questions** per set. | Page-mapped excerpt fixtures with independently labeled chunks. Results describe retrieval, not answers. [Fixtures and metrics](backend/benchmarks/retrieval_ci/README.md) |
| Historical local backend and frontend regression | **787 backend tests**, with **10 skips**; **82 frontend tests passed** and a production frontend build succeeded. | One archived local run with scratch MongoDB. Includes component and mocked checks. [Run report](backend/benchmarks/studio_manuscript/REPORT_2026-12-03_final_stabilization.md) |
| Historical local numerical and unsupported Q&A | The report records corrected outputs on cases `q2`, `q3`, and `q9`, a remaining false rejection on `q1`, and **0/3** fabricated answers in the unsupported subset. | Small local evaluation with different model context from production. [Questions](backend/benchmarks/research_qa/questions_2026-12.json) · [Results](backend/benchmarks/studio_manuscript/REPORT_2026-12-03_final_stabilization.md) |
| Held-out manuscript verification | **7/15** supported labels judged correct by an AI reviewer on a 30-decision sample. | Historical reviewer-assisted check. This precision estimate and the in-product coverage score measure different things. [Evaluation notes](backend/benchmarks/studio_manuscript/REPORT_2026-12-03_final_stabilization.md) |
| Verified-answer cache | **0 model calls** on a persistent cache hit after clearing in-memory state. Re-indexing invalidated the entry. | Mocked cache regression. [Recorded check](backend/benchmarks/studio_manuscript/REPORT_2026-12-03_final_stabilization.md) |
| Saved manuscript and exports | **0 model calls** on reopening a completed project. **Six** final and **six** draft formats validated on separate local projects. | Local Studio and export checks. Final export depends on current review state. [Recorded check](backend/benchmarks/studio_manuscript/REPORT_2026-12-03_final_stabilization.md) |
| Production rollout smoke checks | An authenticated request returned cited passages in about **19 s**. A separate assessment, drafting, and verification request took **96 s**. Anonymous Research capability access returned **401**. Both Ollama models were reachable by the service account over loopback at rollout. | Individual production observations, not latency percentiles or a broad quality benchmark. |

## Engineering and privacy

- **Retrieve before generation.** RAG brings newly indexed documents into scope without training a new model. Local embeddings and owner/paper filters restrict what enters context. Per-account duplicate detection avoids unnecessary PDF indexing.
- **Reuse scoped work.** Verified PDF answers can be cached by owner, question, paper revision, and provider configuration. Academic lookup results and Studio artifacts have separate caches. MongoDB indexes support owner-scoped listing and current-project or active-run lookups.
- **Resume instead of regenerate.** A background worker leases manuscript jobs and checkpoints completed steps. Idempotent job creation, version checks, and a bounded queue protect an in-progress project and let readers reopen completed work.
- **Bound inference.** Production has one shared slot, four waiting requests with a 12-second wait bound, and request ceilings of six shared and five per account per rolling minute. Studio limits accounts to one active model job and bounds the persistent queue separately. Authenticated users can use the features within those limits.
- **Authenticate and authorize.** Google or password sign-in creates revocable sessions. Passwords are hashed. API and retrieval paths check account ownership. HTTPS, scoped cookies, upload and input validation, and request size limits protect the service boundaries.
- **Know where data goes.** MongoDB stores account and workspace records, and Cloudinary stores originals in the regular deployment. Inference sends the question or relevant project text and excerpts to a private connected device. External search in Research explicitly sends the current question to Tavily when allowed. Publication lookup sends the relevant title, query, or identifier to the applicable discovery provider.
- **Separate runtime settings and logs.** Credentials stay in the server environment. Structured diagnostics record safe request metadata, timings, and error categories. Routine diagnostics do not need raw documents or credentials. Use the [deployment guide](deploy/README.md) and [Ollama tunnel guide](deploy/OLLAMA_TUNNEL.md) for operator settings.

## Technology stack

| Layer | Technologies |
| --- | --- |
| Frontend | React, TypeScript, React Router, Vite |
| API and validation | Python, FastAPI, Uvicorn, Pydantic |
| Identity and persistence | Google Identity Services, PyJWT, Argon2, MongoDB Atlas and PyMongo |
| Retrieval and PDFs | PyMuPDF, ChromaDB, CPU MiniLM embeddings, tokenizers |
| AI and discovery | Ollama, Qwen3, DeepSeek R1, Tavily, academic registry adapters |
| Files and exports | Cloudinary, DOCX package generation, LaTeX compiler, BibTeX, Markdown, ZIP |
| Infrastructure | Vultr, Caddy, HTTPS, systemd, SSH forwarding; separate Vercel demo |
| Testing | Python `unittest`, Node.js test runner, TypeScript and Vite build, GitHub Actions retrieval CI |

## Repository layout

```text
.github/workflows/       Retrieval CI
backend/
  app/
    routers/            Auth, Library, discovery, Research, and Studio endpoints
    services/           PDF, retrieval, verification, writing, and export
    providers/          Embeddings, academic search, and inference adapters
    repositories/       Account-scoped records, sessions, and job persistence
    vendor/             PaperOrchestra adaptations and attribution
  benchmarks/           Evaluation cases, reports, and retrieval baselines
  scripts/              Evaluation and operational entry points
  tests/                Backend regression tests
frontend/
  src/pages/            Product screens
  src/studio/           Planning, writing, evidence review, and export
  src/services/         Typed API clients
  tests/                Frontend regression tests
deploy/                 Service, reverse proxy, and environment examples
docs/                   Architecture notes and showcase assets
```

## Local development

**Prerequisites.** Python 3.13, Node.js 22.12+ (Node.js 24 recommended), npm, MongoDB, a Cloudinary account for PDF storage, and an OAuth web client ID for Google sign-in. Install Ollama for local inference. The first embedding run may fetch the checksum-verified MiniLM model package. PDF export requires the configured LaTeX compiler.

```bash
git clone https://github.com/harrshita123/CiteWise-AI-Research-Assistant.git
cd CiteWise-AI-Research-Assistant
cp backend/.env.example backend/.env
cp frontend/.env.example frontend/.env
```

Use a local MongoDB instance on port 27017 or provide a scoped Atlas URI. Replace placeholders rather than committing credentials. Generate a random signing secret with `openssl rand -hex 32`. Register `http://localhost:5173` as an authorized Google OAuth web origin if you plan to use Google sign-in.

| Environment | Example configuration |
| --- | --- |
| Backend database | `MONGODB_URI=mongodb://localhost:27017`, `MONGODB_DATABASE=citewise` |
| Backend auth | `JWT_SECRET=<random-secret>`, `GOOGLE_CLIENT_ID=<web-client-id>`, `ALLOWED_ORIGINS=http://localhost:5173` |
| Backend PDFs | Set `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY`, and `CLOUDINARY_API_SECRET`. |
| Frontend | `VITE_API_BASE_URL=http://localhost:8000`, `VITE_GOOGLE_CLIENT_ID=<same-web-client-id>` |
| Optional external retrieval | `TAVILY_API_KEY=<your-key>` |
| Optional PDF compiler | Follow the [backend configuration](backend/README.md) and [deployment guide](deploy/README.md). |

If the models are not installed, run `ollama pull qwen3:4b-instruct` and `ollama pull deepseek-r1:8b` on your development machine. Start Ollama, then add the following to `backend/.env` for a local setup.

```dotenv
RESEARCH_QA_PROVIDER=ollama
RESEARCH_QA_OLLAMA_URL=http://127.0.0.1:11434
RESEARCH_QA_OLLAMA_MODEL=qwen3:4b-instruct
STUDIO_OLLAMA_ENABLED=true
STUDIO_OLLAMA_URL=http://127.0.0.1:11434
STUDIO_OLLAMA_MODEL=deepseek-r1:8b
```

Start FastAPI from the backend directory.

```bash
cd backend
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m uvicorn app.main:app --reload
```

From the repository root in a separate terminal, run the frontend.

```bash
cd frontend
npm ci
npm run dev
```

Open `http://localhost:5173`. The local API reference is at `http://localhost:8000/docs`. Use the [production deployment guide](deploy/README.md) for a same-origin build and HTTPS configuration.

## API reference

Stateful routes use an authenticated session and scope reads and writes to the account. Paths below include their `/api/v1` prefixes.

| Area | Representative routes | Purpose |
| --- | --- | --- |
| Authentication | `POST /api/v1/auth/signup`, `POST /api/v1/auth/login`, `POST /api/v1/auth/google`, `GET /api/v1/auth/me`, `POST /api/v1/auth/logout` | Create and revoke a session and inspect the current account. |
| PDF library | `GET /api/v1/papers`, `POST /api/v1/papers`, `GET /api/v1/papers/{paper_id}/file`, `DELETE /api/v1/papers/{paper_id}` | List, upload, read, and remove owned documents. |
| Publication identity | `POST /api/v1/papers/{paper_id}/verification/retry`, `POST /api/v1/papers/{paper_id}/verification/edition` | Recheck metadata or choose a matched edition. |
| Research | `POST /api/v1/research/search`, `POST /api/v1/research/ask`, `POST /api/v1/research/compare` | Retrieve passages, ask one paper, or compare multiple owned papers. |
| Evidence and conversations | `GET /api/v1/research/conversations/{conversation_id}`, `POST /api/v1/research/conversations/{conversation_id}/messages/{message_id}/verify` | Reopen results or retry eligible evidence verification. |
| Recommendations | `GET /api/v1/research/papers/{paper_id}/recommendations`, `POST /api/v1/research/conversations/{conversation_id}/recommendations` | Propose starter questions or contextual follow-ups. |
| Academic discovery | `GET /api/v1/discovery`, `GET /api/v1/discovery/record`, `POST /api/v1/discovery/studio` | Search bibliographic records and discover project sources. |
| Research projects | `GET /api/v1/studio/projects`, `POST /api/v1/studio/projects/{project_id}/understand`, `POST /api/v1/studio/projects/{project_id}/prepare`, `POST /api/v1/studio/projects/{project_id}/save` | Plan, prepare, save, and reopen project state. |
| Writing and assistant | `POST /api/v1/studio/projects/{project_id}/orchestra/runs`, `GET /api/v1/studio/projects/{project_id}/orchestra/runs/{run}`, `POST /api/v1/studio/projects/{project_id}/orchestra/runs/{run}/review` | Submit a job, poll progress, and review artifacts. |
| Export | `POST /api/v1/studio/projects/{project_id}/orchestra/export` | Download a selected output format after the applicable review checks. |

**Example request** for `POST /api/v1/research/ask`. Replace the paper ID with an owned PDF and supply the authenticated session.

```json
{
  "paper_id": "your-paper-id",
  "question": "How long were participants followed up?",
  "limit": 5,
  "allow_external": false
}
```

**Illustrative response excerpt** using the current schema for an insufficient-evidence outcome.

```json
{
  "paper_id": "your-paper-id",
  "status": "insufficient_evidence",
  "answer": null,
  "sources": [],
  "external_sources": [],
  "claims": [],
  "verification_status": "not_verified"
}
```

Supported responses include source IDs and page locations, with claim entries referencing those IDs. To request a Word export for a currently saved and reviewed project, send `{"version": 1, "format": "docx", "citation_style": "numeric"}` to its export route, substituting the current project version. Sign-in and capabilities are separate from the public `GET /health` and `GET /ready` service checks.

## CI and tests

Run the full suites locally with the appropriate test environment. Use a disposable MongoDB database for integration tests and enable live-provider tests only when intentionally testing those integrations.

```bash
# In backend/
.venv/bin/python -m unittest discover -s tests -v

# In frontend/
npm test
npm run build
```

[Retrieval CI](.github/workflows/retrieval-ci.yml) runs retrieval unit tests and checks two excerpt fixtures against measured baselines on relevant changes. It uploads the retrieval report as an Actions artifact and needs no hosted inference API credentials. Frontend tests, the production build, and the [Vultr release procedure](deploy/STAGING_AND_PRODUCTION.md) are separate checks. Runtime evidence verification evaluates newly submitted research claims against source material while software tests check that the application implements the intended rules.

## Product vision

CiteWise is building toward a research workspace where a reader can follow a claim from an answer or manuscript to a passage, publication record, and review decision. Future directions include broader human-labeled evaluations, clearer visibility into disagreements between studies, and better support for reviewed and reproducible research handoffs.

## Author and project links

**Harshita Yadav** · [GitHub](https://github.com/harrshita123) · [Live CiteWise](https://citewise-research.65-20-71-5.sslip.io/) · [Prepared interactive demo](https://citewise-research-demo.vercel.app/)

PaperOrchestra adaptations retain their [Apache 2.0 license](backend/app/vendor/paper_orchestra/LICENSE) and [attribution notice](backend/app/vendor/paper_orchestra/NOTICE). Research fixture credits and source licenses are documented with the [retrieval fixtures](backend/benchmarks/retrieval_ci/README.md).
