# CiteWise API

This service supports email/password and Google authentication, stores users in MongoDB, and sets an HttpOnly session cookie.

It also supports PDF upload, page-aware text extraction, overlapping chunks, local embeddings, persistent ChromaDB storage, Cloudinary storage for new original PDFs, and owner-scoped semantic passage search.

Google login uses Google Identity Services in popup mode. The React credential callback sends the Google-signed ID token to `POST /api/v1/auth/google`; the API verifies it with Google's Python authentication library before creating a CiteWise session. CiteWise does not currently request Google API access or refresh tokens.

## Local setup

1. Copy `.env.example` to `.env` and replace every placeholder.
2. In Google Cloud, create an OAuth 2.0 web client and add `http://localhost:5173` to **Authorized JavaScript origins**.
3. Install dependencies and start the API:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --reload --no-access-log
```

The frontend development server proxies `/api` requests to `http://127.0.0.1:8000`.
If Vite uses port 5174 because 5173 is busy, include `http://localhost:5174` in `ALLOWED_ORIGINS` and restart the API. The upload route checks the browser's exact origin as well as CORS.

New PDFs are stored in Cloudinary. Fill in `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY`, and `CLOUDINARY_API_SECRET` in `backend/.env`; the API will refuse to start without them. Keep the API secret on the backend; never put it in a `VITE_` variable. PDFs uploaded before this change remain readable and deletable from the server's legacy `storage/uploads/` folder; they are not migrated automatically.

The API key must be allowed to create and delete assets. A live upload check with a key assigned only the Cloudinary **Media Library User** role returned `Request forbidden due to missing permissions (actions=["create"])`; that role alone is insufficient. On this account, the **Assign Roles** menu offers only **Master Admin** and **Media Library User**. With Master Admin on the dedicated local-development key, a temporary PDF upload, signed download, byte comparison, and deletion all passed. Master Admin grants broad product-environment access; a narrower production setup needs appropriate folder-scoped permissions configured for the key through Cloudinary's API.

Cloudinary uploads use authenticated PDF assets. After checking paper ownership, the API redirects the browser to a signed download URL that expires in 60 seconds. Cloudinary's Free-plan security settings may block PDF delivery until **Allow delivery of PDF and ZIP files** is enabled. This setting is separate from making assets public.

Passwords are hashed with Argon2. Plaintext passwords and Google ID tokens are never stored.

## Terminal logging

Local startup defaults to the following settings. Add them to `backend/.env` to
override a different configuration.

```dotenv
LOG_LEVEL=INFO
LOG_FORMAT=pretty
LOG_COLOR=true
```

The terminal displays UTC timestamps, component names, and request IDs. Research
requests start on a new line group and number the events as they occur. Lines
from concurrent requests can interleave. Use the request ID to follow one
request. A successful HTTP response can carry an inconclusive research result,
which has its own outcome in the log. The browser response includes the same
ID as `X-Request-ID`.

Colors are enabled only for an interactive stream. Redirecting output, setting
`NO_COLOR=1`, or choosing JSON disables them. Use `LOG_LEVEL=DEBUG` locally to
show sanitized stack-frame locations. JSON contains the frames by default for
administrator diagnostics. Startup checks local data path permissions and reports
Cloudinary configuration without probing the remote service. See the
[deployment guide](../deploy/README.md) for production filtering and rollback.

## Roles

Every new account receives the `user` role. An administrator must be assigned directly in MongoDB by a trusted operator. The frontend never chooses or changes roles.

Authenticated users can access `GET /api/v1/auth/me`. Administrators can also access `GET /api/v1/admin/users`. The admin endpoint supports `limit` and `offset` query parameters and never returns password hashes or Google account identifiers.

## Current local compatibility note

Atlas TLS handshakes failed intermittently in the local Python 3.14 environment, including with Uvicorn's `--loop asyncio`. After confirming the Atlas IP access list, a separate Python 3.13 environment passed five MongoDB pings, started the API, returned `{"status":"ok"}` from `/health`, and passed 24 backend tests. On this machine, use the installed `.venv313/bin/uvicorn app.main:app --reload --no-access-log` after stopping the old server on port 8000. For a fresh Python 3.13 setup, create `.venv313` with `python3.13 -m venv .venv313` and install `requirements.txt`. Keep TLS certificate verification enabled.

## PDF to embeddings milestone

Sign in through the frontend and open `/papers`. Upload one text-based PDF, then inspect its page count, chunk count, and first ten chunks. Each chunk preserves the original PDF page number and a SHA-256 content hash. The filename is display metadata only; stored files use server-generated identifiers.

The flow is `papers router -> IngestionService -> PyMuPDF -> token-aware chunks -> LocalEmbeddings -> ChromaDB -> Cloudinary`. MongoDB stores paper metadata and ownership. New PDFs are uploaded as authenticated Cloudinary assets; vectors and the model cache remain under the ignored `backend/storage/` directory. Existing local PDFs stay under `backend/storage/uploads/` until removed or migrated.

- Local model: `all-MiniLM-L6-v2`, CPU inference, 384 dimensions, no API key.
- First use downloads approximately 80 MB of model files. Later inference runs locally. For a smooth demo, run the real embedding check below before uploading.
- Each chunk has at most 220 model tokens, with 30 overlapping tokens within the same page. Chunking uses a non-truncating copy of the model's tokenizer.
- Repeated text lines near the top or bottom of at least 60% of PDF pages are removed before chunking, including running headers and footers with changing page numbers. Unique margin text is kept. This does not change the original PDF or previously stored chunks; existing papers need to be reprocessed to use the cleaner.
- Embeddings are written in batches of 32. Settings can reduce the batch size and upload limits.
- Default limits: 25 MB, 300 pages, and two million extracted characters. Encrypted PDFs and PDFs without readable text are rejected. Blank pages are skipped without changing later page numbers. Mixed scanned/text PDFs index only their extractable text; OCR and advanced multi-column layout analysis are future work.
- Upload is a single request that returns `201` after embedding completes. CPU and storage work run outside the async event loop. Run **one API worker** for this milestone; concurrent uploads receive `429` with `Retry-After`.
- Duplicate PDFs are checked per owner. Reads and vector previews enforce ownership. Failed processing removes partial vectors, files, and the metadata reservation so the upload can be retried. A cleanup failure leaves a failed record for operator attention.

| Endpoint | Result |
|---|---|
| `POST /api/v1/papers` | Multipart `file`; completed paper and up to ten chunk previews |
| `GET /api/v1/papers?limit=50&offset=0` | Paginated papers belonging to the signed-in user |
| `GET /api/v1/papers/summary` | Total and per-status counts for the signed-in user's dashboard |
| `GET /api/v1/papers/{id}` | Owned paper and up to ten chunk previews |
| `GET /api/v1/papers/{id}/file` | Owned original PDF, locally served or redirected to a short-lived Cloudinary URL |
| `DELETE /api/v1/papers/{id}` | Remove an owned, non-processing paper, its PDF, and its vectors |
| `POST /api/v1/research/search` | Search one owned ready paper using `paper_id`, `question`, and optional `limit` (1–10); return ranked passages with page numbers |
| `GET /api/v1/research/capabilities` | Report whether the configured answer provider is available |
| `POST /api/v1/research/ask` | Assess retrieved PDF chunks, answer from them when sufficient, and conditionally search external sources for missing information |
| `GET /api/v1/research/conversations` | List the signed-in user's saved single-paper Q&A sessions |
| `GET /api/v1/research/conversations/{id}` | Read a saved session with owner enforcement |
| `DELETE /api/v1/research/conversations/{id}` | Delete an owned saved session |
| `GET /api/v1/evaluation/runs` | List an admin's saved retrieval evaluation runs |
| `POST /api/v1/evaluation/runs` | Admin only: evaluate 1–50 labeled questions against owned ready papers; save Hit@5 and per-question pages |

## Question answering

Answer generation uses [OpenRouter](https://openrouter.ai/collections/free-models). Keep `OPENROUTER_API_KEY` in the server environment. The defaults below describe source configuration. The free Nemotron route previously returned `no_eligible_endpoint` under CiteWise’s filters. The deployment guide defines a separate controlled validation profile.

Evidence assessment, claim review, and evaluation proposals default to `inclusionai/ling-3.2-flash:free` with enforced JSON-schema output. Gemma 4 31B's free endpoint advertises `response_format` but does not list the required `structured_outputs` capability. Claim review supplies the existing completeness scorer. Recommendations also default to Ling. The free Liquid endpoint discloses possible training use, which can conflict with the data-collection setting.

Clear standalone lookups with one supporting passage use the free ERNIE endpoint for PDF or Tavily generation when zero data retention is disabled. Multi-source, contextual, and ambiguous questions keep the configured research routes. The `OPENROUTER_*_MAX_TOKENS` settings control output limits for simple generation, research generation, external synthesis, assessment, verification, and recommendations. The defaults are 1,200, 3,500, 3,500, 4,096, 6,144, and 1,536 respectively.

Default live routes are bounded by the task timeout and one reservation per
dispatch. Each HTTP request names one model and disables OpenRouter provider
fallback. CiteWise selects the next candidate only when its application budget
admits the attempt. The limits below are for the default configuration.

| Task | Primary → alternate | Max attempts | Output tokens | Timeout |
| --- | --- | ---: | ---: | ---: |
| Simple PDF lookup | ERNIE → Gemma | 2 | 1,200 | 45 s |
| Complex PDF answer | Nemotron → Gemma → ERNIE | 3 | 3,500 | 120 s |
| Evidence assessment | Ling → ERNIE | 2 | 4,096 | 60 s |
| Evidence reassessment | Ling | 1 | 4,096 | 60 s |
| Claim verification | Ling → ERNIE | 2 | 6,144 | 90 s |
| Recommendations when local results are thin and remote is allowed | Ling → ERNIE | 2 | 1,536 | 30 s |
| External synthesis | Nemotron → ERNIE | 2 | 3,500 | 120 s |
| Simple external synthesis | ERNIE → Nemotron | 2 | 1,200 | 45 s |

Timeouts use `ANSWER_TIMEOUT_SECONDS` and the task limit where applicable.
Fallback transport uses at most 30 seconds. All routes above use OpenRouter.

| Name | Model ID | Catalog serving pool | Context | CiteWise response format |
| --- | --- | --- | ---: | --- |
| ERNIE | `baidu/ernie-5.5-flash-preview:free` | Baidu | 1,024,000 | Strict JSON schema |
| Ling | `inclusionai/ling-3.2-flash:free` | Ant Digital | 1,048,576 | Strict JSON schema |
| Nemotron | `nvidia/nemotron-3-ultra-550b-a55b:free` | NVIDIA | 1,000,000 | Prompted JSON with local schema validation |
| Gemma | `google/gemma-4-31b-it:free` | Google AI Studio | 262,144 | Cited text for PDF-only fallback |

[ERNIE catalog](https://openrouter.ai/api/v1/models/baidu/ernie-5.5-flash-preview:free/endpoints) · [Ling catalog](https://openrouter.ai/inclusionai/ling-3.2-flash:free) · [Nemotron catalog](https://openrouter.ai/api/v1/models/nvidia/nemotron-3-ultra-550b-a55b:free/endpoints) · [Gemma catalog](https://openrouter.ai/api/v1/models/google/gemma-4-31b-it:free/endpoints)

Simple external synthesis can start with ERNIE, then use the configured
external generation model. The default complex PDF chain applies when no
explicit generation fallback is configured. An explicit fallback replaces the
default alternatives. An empty `OPENROUTER_GENERATION_FALLBACK=` disables
generation failover. `OPENROUTER_STRUCTURED_FALLBACK_MODEL=` disables the
structured-task alternate.

An explicit routing 404, shared-provider 429, temporary provider error, or
unusable completion can move processing to an eligible alternate. A model-pool
429 cools the affected model using the provider's retry timing when available.
Account-wide or unclassified 429s stop additional model attempts and keep the
shared cooldown. A credit, authentication, or access failure stops the task.
Reports rejected for truncation or malformed JSON enter the existing failure
flow if no eligible attempt remains. Claim verification and citation checks
apply to every returned answer. Recommendations can derive suggestions from
local indexed passages after the model route fails.

CiteWise requests thinking off for Ling assessment and reassessment.
Ling verification uses its default reasoning settings. ERNIE uses the
endpoint’s required default reasoning and the task’s completion cap.
Requests use a zero-price ceiling, `data_collection:
deny`, the configured ZDR flag, and no OpenRouter-side provider fallback.
Confirmed endpoint rejections suppress that model and policy for five minutes
per worker. Shared-pool 429 fallback requires known independent serving pools.


The question endpoint checks a short-lived, process-local verified PDF answer
cache after confirming current ownership and paper readiness. Entries are
scoped to the user, file and index version, question, retrieval settings and
provider configuration. Follow-ups, evaluation runs, answers using external
research and unverified answers use the normal pipeline. A cache hit creates
a fresh history entry and incurs no model calls. Concurrent standalone
requests with the same authorized cache scope wait for the first verified
result. Only overlapping identical requests share unverified generation drafts.

A direct standalone lookup with an explicit matching assertion can skip the
model assessment. The answer still goes through semantic claim verification
with the retrieved passages. Ambiguous or conflicting assertions keep the
full assessment path. An empty retrieval skips model assessment.
A request can disable Tavily by sending `allow_external: false`.
Automatic browser suggestions request `local_only=true` on the recommendation
endpoints. The API also prefers document-derived suggestions and can ask the
recommendation model when the caller permits it and local suggestions are thin.

| Entry point | Work that can dispatch remotely |
| --- | --- |
| PDF upload, indexing, PDF page view, passage search and conversation refresh | No generative dispatch. Upload may write to configured PDF storage. Embeddings and retrieval run locally. |
| Question submission | Optional reranking, conditional assessment, answer generation and semantic verification. Tavily runs only on an eligible evidence gap with external research allowed. |
| Automatic browser suggestions | Local indexed passages only. The API can use the recommendation route on an explicitly non-local request. |
| Explicit message verification retry | Semantic verification only, under the shared account budget. |
| Explicit page analysis | Disabled by default. Requires page-specific consent and a zero-data-retention endpoint. |

The request summary records the verified cache outcome, retrieval duration,
passage and page counts, quota blocks and stage reasons,
actual OpenRouter dispatches and fallback dispatches, Tavily calls, final
verification, and one research operation ID. Model events include the reason
for each attempt and their own nested operation ID.

In MongoDB, `llm_request_budget` records the stage, model, operation and attempt number, reservation and dispatch times, and outcome. Provider IDs are recorded when returned. New entries record the shared account scope and a SHA-256 key fingerprint. Workers and replacement keys share the same ledger. The fingerprint is for audit and does not affect quota admission.

A request moves from `reserved` to `dispatched` before HTTP, then to `completed` with a specific outcome or `unknown` after an ambiguous transport failure. A successful release moves a provably undispatched entry to the bounded `released_reservations` history as `failed_before_dispatch`. Timestamp-only legacy entries and ambiguous dispatched requests count through their normal quota window. Concurrent duplicate work is coalesced within each backend process and logged without document text.

`OPENROUTER_RESEARCH_DISPATCH_LIMIT` defaults to 8 for one answer journey,
including optional reranking and all fallbacks. It checks before MongoDB
admission. `OPENROUTER_DAILY_LIMIT` and `OPENROUTER_MINUTE_LIMIT` are CiteWise’s
rolling account ceilings. OpenRouter’s own free-model quota is separate.
Undated legacy attempts have no known reset and stay on the ledger. Groq is
not implemented or enabled in this checkout.

For rollout, keep the existing MongoDB database and `openrouter` budget document across all API replicas. No database migration or reset is needed. Check `GET /health` after rollout and verify a signed-in request when capacity is available. If the OpenRouter account changes, read `GET /api/v1/key` from the backend and verify the account's applicable limits and the model endpoint's availability. A new key or a different free model does not imply a separate free-model allowance.

Hosted reranking is disabled by default. The existing retrieval CLI supports `--live-rerank` on a public labeled fixture to compare local and hosted Recall@5, Precision@5, complete evidence, and latency with one hosted call per query. Run it only with an API key and the configured shared budget. Enable `OPENROUTER_RERANK_ENABLED` only after validating a useful holdout improvement. The API uses one bounded rerank call when extra candidates exist and retains the local ranking if the provider fails. Rerank and vision require a zero-data-retention endpoint.

Visual analysis is a separate, disabled-by-default API. With `OPENROUTER_VISION_ENABLED=true`, `POST /api/v1/research/visual-analysis` requires a ready PDF owned by the caller, its one-based page number, a question, an `evidence_type` of `figure`, `chart`, `table`, `diagram`, or `scanned_page`, and explicit `text_insufficient: true` and `consent_to_send_page: true`. Only that page is rendered and submitted. The response retains the paper ID and page and is labeled unverified. It does not enter the verified answer pipeline.

When assessment is needed, OpenRouter returns `sufficient`, `partial`, or `none`, verbatim quote fragments with their chunk IDs, and the missing information for a partial result. The backend checks IDs and quotes against retrieved chunks, requires a question-term match for supported assessments, and rejects an unsupported `none` when a retrieved chunk has a strong lexical match. These checks validate source linkage, not full semantic entailment or every page of the PDF. Invalid assessments do not authorize external search. For `sufficient`, answer generation uses only assessed PDF evidence. For `partial` or `none`, or when a verified PDF answer still leaves a gap, a configured Tavily search supplies external excerpts. OpenRouter returns separate PDF and external sections with IDs that the backend checks against supplied sources. External evidence does not establish what the selected PDF reports, including a missing statistic from that paper. External links and excerpts and PDF pages are displayed separately and saved with the conversation. Set `TAVILY_API_KEY` in the ignored `backend/.env` to enable fallback. Without it, CiteWise reports the PDF evidence limit and does not guess. Search snippets and generated claims may still be incomplete or mistaken; verify important claims against the linked sources. Q&A sessions and individual answer feedback are saved in MongoDB with owner checks. Answer quality still needs evaluation on a labeled set of real-paper questions.

This is a learning milestone, not the complete ingestion and Q&A system. Durable jobs, restart recovery, multi-file upload, retries, and WebSockets are not implemented here. A process crash can leave a `processing` record requiring operator cleanup; keep the API running during the demo. Production needs request-body limits at the proxy and a durable worker queue. Retrieval and answer quality on research papers have not yet been evaluated.

## Verify locally

From `backend`:

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m scripts.check_embeddings
```

Unit/API tests use in-memory MongoDB substitutes and deterministic test vectors, alongside real PyMuPDF and ChromaDB. `check_embeddings` separately runs the real local model, checks persisted vectors, and verifies token limits and ownership filtering without reading MongoDB credentials or writing to Atlas.

## Retrieval evaluation

Create a JSON Lines file with one labelled question per line. Each case needs an indexed paper's `owner_id` and `paper_id`, the `question`, and one or more correct original PDF page numbers in `expected_pages`:

```json
{"owner_id":"example-owner","paper_id":"example-paper","question":"Which libraries worked with OCLC?","expected_pages":[2]}
```

Run `.venv313/bin/python -m scripts.evaluate_retrieval cases.jsonl` from `backend/`. The script searches ChromaDB with the same embedding and ranking path as `/research/search` and reports page-level Hit@5. It does not call OpenRouter or print passage text. Use a fixed set of real paper questions before claiming retrieval or answer reliability; the example above is a format illustration, not an evaluation result.

The admin Retrieval evaluation dashboard offers the same page-level check through the API. Label each question with an expected PDF viewer page, run retrieval, and inspect saved Hit@5 scores plus returned pages. Runs are owner-scoped in MongoDB. This metric does not assess generated answer correctness.
## Answer quality monitoring

The Administration page refreshes quality results for conversations and PDFs owned by the signed-in administrator. Ordinary users cannot use the monitoring endpoints. Results are saved with the chat message and follow its retention and deletion rules. New generations get separate messages and a successful verification retry appends a revision. Benchmark runs and earlier uninstrumented answers are excluded.

- Draft citation coverage counts factual claims with at least one attached citation that supports the claim. Draft citation precision counts supporting claim–source pairs among evaluated pairs. An uncited claim can be repaired for display while lowering the draft coverage.
- Completeness is based on identifiable question requirements. Relevance and source fit reuse the claim verifier. Unsupported claims and withheld material remain inspectable by the authorized owner administrator.
- An empty denominator yields no score. Dashboard averages weight each measured revision equally and include observation totals and the number of measured revisions. Contradiction rate is the fraction of classified claims found to be contradicted.
- `ANSWER_QUALITY_PASS_THRESHOLD` defaults to `1.0` and accepts a number greater than zero and at most one. It controls the monitor's ratio labels. It does not change chat verification or raw scores. The contradiction check fails when it finds a contradiction.
- Response preparation time excludes the final MongoDB write. Evaluation processing time measures the local scoring work. Human-reviewed benchmark accuracy and Hit@5 remain in the benchmark workflow.
