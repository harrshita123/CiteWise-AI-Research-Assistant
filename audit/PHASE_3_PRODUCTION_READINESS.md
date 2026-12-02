# CiteWise Phase 3 production readiness

December 2, 2026 · isolated branch `audit/product-readiness` · Phase 2 base `83203e5`

## Decision

The infrastructure branch is ready for review and isolated staging. Keep the production release pending until the combined writing changes, target-host settings, and peak memory are validated. The original checkout and running processes were left in place. No live server, production database, paid provider or local model was used.

### Completed improvements

| Change | Measured result | Code |
| --- | --- | --- |
| Redact invalid authentication input | Before, four synthetic probes found submitted passwords, an invalid email or a malformed Google credential echoed in HTTP 422. After, all four return fixed text and `Cache-Control: no-store`. Neither the body nor captured logs contain those values. The requests never reach admission or account storage. | `dbf7b4d` · `backend/app/routers/auth.py`, `audit/test_auth.py` |
| Consolidate Dashboard counts | MongoDB command monitoring measured **4 → 1** commands with identical counts for both a populated and an empty account. The fixture includes another owner's paper and statuses omitted from the breakdown but retained in total. This is a round-trip count, with no latency or production load claim. | `830eaa6` · `backend/app/repositories/papers.py`, `backend/tests/test_papers.py`, `audit/check_dashboard_summary.py` |

## Deployment architecture and configuration

| Layer | Checked-in configuration and findings | Release check |
| --- | --- | --- |
| React and Caddy | Caddy serves the Vite build with SPA fallback and same-origin `/api/*`, `/health` and `/ready`. The Phase 2 cap is 26 MiB for upload request bodies with the default 25 MiB file limit. Caddy replaces the client-supplied forwarding header and Uvicorn only trusts the loopback hop. | Confirm the effective topology and Caddy version on Vultr. If any load balancer or CDN precedes Caddy, verify real client identity from its trusted range before enabling account throttling. Keep port 8000 private. |
| TLS and Google | Repository uses Caddy automatic HTTPS for its public hostname. React exposes the Google web client ID. FastAPI validates the credential for the configured client and checks issuer and verified email. Production documentation requires the exact HTTPS JavaScript origin, the same browser/backend client ID, explicit CORS origin and secure cookies. | Verify DNS, TLS renewal, the authorized JavaScript origin and sign-in on the final hostname in a separate staging test. The locally restarted app uses HTTP fixture cookies only. |
| Backend and systemd | One unprivileged loopback Uvicorn service. Restart on failure. Startup pings MongoDB under a 10-second deadline and establishes indexes. `/health` measures liveness and `/ready` checks Mongo within two seconds. Caddy routes both endpoints. Readiness does not probe Cloudinary, prove provider eligibility or require a warm index. | Start with one worker on the 2 GB VM. Check systemd peak RSS, swap activity and service restart under representative uploads and requests before increasing concurrency. Monitor readiness independently from the provider health signals. |
| Atlas connections | FastAPI creates an async Mongo client and a separate synchronous coordination client per live process. The latter has a 5-second server selection timeout. The installed PyMongo defaults to a maximum pool of 100 per client per server without URI overrides. This is a ceiling rather than a measured connection count. | Confirm the production URI and monitor actual Atlas pool use. Validate the role can create the auth TTL index and the application's other startup indexes. Tune pool and timeouts against measured throughput and the Atlas tier. |
| Cloudinary and persistent data | Production uses server-side credentials and authenticated PDF assets. Document viewing is owner-gated and uses a short-lived signed download URL. The original PDF read has bounded connect/read limits and size. Local storage remains necessary for Chroma and the embedding cache. | Verify public access to protected originals is denied. Check authorized viewing and expiration of signed URLs using staging assets. Confirm writable persistent disk, index backup and restoration, and the release's account IDs. |
| Timeouts, limits and logs | Deployment has the Phase 2 upload cap and no explicit Caddy request-read timeout. Existing OpenRouter requests have a default 120-second route timeout. Provider worker lease and budget protections remain active. Systemd uses JSON logs and the checked-in journald drop-in declares 500 MiB and 14 days. | Confirm the effective ingress deadlines support slow uploads and provider errors without unbounded requests. Confirm journal retention, log access permissions, environment file ownership and rotation on the target. Treat Cloudinary SDK operation timing and large PDF parsing as staging measurements. |

### Resource findings

Two independent isolated Uvicorn processes reached readiness in **2.04 s and 1.60 s**. Their process RSS at readiness was **245.4 MiB and 245.1 MiB** on macOS arm64, using fixture MongoDB on loopback and all model providers disabled. The same cookie and synthetic account remained usable after the first process exited and the second started. The pool defaults were inspected locally. These are cold-to-ready samples with no document loaded and exclude the OS, proxy, database, warmed ONNX session, populated index, load and peak upload memory. The 2 GB Vultr capacity remains unmeasured.

Hosted inference avoids allocating a local generation model on the VM. Local PDF extraction, embedding, Chroma, password hashing, request buffering, workers and native libraries still consume memory. Preserve the single upload processor and password concurrency cap during staging. Record cgroup memory/current and memory peak, any OOM events, p95 request latency if enough observations are collected, and disk use with representative fixtures. Keep Ollama disabled on this 2 GB deployment unless a separate capacity test establishes otherwise.

The connected public-client canary build measured 494.82 kB JS and 167.76 kB CSS before compression, or 144.17 kB and 31.20 kB gzip. The canary build differs from the earlier build by its synthetic public OAuth client ID. No bundle optimization was attempted. The 1.5-second active manuscript polling and 3-second bounded Library identity polling are known from Phase 2. Project synchronization and section polling overlap the active writing changes. No new polling backoff or worker/index tuning was made without usage data.

## Security and failure handling

| Area | Evidence |
| --- | --- |
| Auth concurrency and TTL | Reused Phase 2's two-client 24-request admission test (5 admitted under a limit of 5), spoofed-header fixture and Caddy cap tests. The real isolated API startup created and verified the TTL index with `expireAfterSeconds=0`. Atlas permissions, TTL monitor latency and production log behavior remain unchecked. The existing distinguishable signup 409 remains documented. |
| Session and isolation | Re-ran absent and expired cookies, CORS, project owner-only lookup, document owner isolation, and credential-safe logs. Real isolated restart preserved an authenticated session with the same secret and data. |
| Secrets in browser artifacts | A fresh connected build included the synthetic public Google client ID and excluded all eight synthetic server-only values, including database, JWT, Cloudinary and provider values. This checks the built files and says nothing about the live environment. Production secrets still belong only in the service environment. |
| Upload, database and jobs | A failed embedding fixture cleaned partial file/vector state and allowed retry. Readiness returns a safe 503 when the ping fails. A test-owned Mongo restart fenced out an old academic-provider lease and accepted fresh work after restart. Mongo-backed Studio tests confirmed worker interruption, stale lease fencing, checkpoint retention, budget conservation and owner-scoped resume with mock results. |
| Q&A and provider failures | Phase 2 fixtures already covered provider configuration, timeout, HTTP 429, bad output, retries, abstention, and external evidence fallback. Phase 3 re-verified Mongo-backed answer/citation quality storage and admin/owner scope using mocked answers. A mocked Studio timeout kept the current checkpoint. New hosted contract fixtures reserve and settle usage, reject blank and truncated or schema-invalid responses, return single-attempt 429/402 categories, and make zero mocked HTTP requests when admission denies. |

## Official hosted DeepSeek integration

**Supported through a new adapter, with existing interfaces available.** The runtime does not currently offer direct hosted DeepSeek. Research Q&A uses the `AnswerProvider` contract and an OpenRouter-specific implementation. Its request layer assumes OpenRouter model IDs, provider/routing filters, reservation accounting, and provenance. Changing its base URL would leave incompatible behavior. Studio uses model transport and accounting interfaces that already separate wire conversion from the PaperOrchestra agents. Existing Groq and Ollama transports are not general endpoint overrides. An adapter can preserve the worker, workflow, approved source retrieval, citation checks, and project state.

The official Chat Completions endpoint is `https://api.deepseek.com/chat/completions`. As reviewed on December 2, the official example lists `deepseek-flash` and `deepseek-v4-pro`. DeepSeek Flash is an alias for the served version and should be treated as potentially changeable. Resolve the model and account entitlement again before a live trial. The hosted endpoint is distinct from the locally installed `deepseek-r1:8b`. [Quick start](https://api-docs.deepseek.com/) · [Models and pricing](https://api-docs.deepseek.com/quick_start/pricing/)

| Concern | Proposed contract |
| --- | --- |
| Independent selection | Keep OpenRouter Q&A and the configured Studio choice by default. Proposed server-only switches are `QNA_PROVIDER` and `STUDIO_PROVIDER`. When later selecting hosted DeepSeek, require explicit `DEEPSEEK_QNA_MODEL` and `DEEPSEEK_STUDIO_MODEL` for the selected features. Keep legacy Studio flags compatible while coordinating a single selector. A Studio role-specific model option would need an explicit role map and cache/ledger tests. |
| Credentials and policy | Proposed server-only `DEEPSEEK_API_KEY` and `DEEPSEEK_ACCOUNT_SCOPE`. Pin the official origin in the adapter. Verify account-specific data handling, retention and cache terms before transmitting any unpublished or private material. Existing OpenRouter privacy flags do not transfer to direct DeepSeek. No DeepSeek tools, web search, file upload or source fetching during the first integration. [DeepSeek context caching](https://api-docs.deepseek.com/guides/kv_cache/) |
| Structured output | Use `response_format.type=json_object` with a JSON instruction and bounded output. Chat's documented response-format types are text and JSON object. Keep local Pydantic schema validation, reference permissions, exact supporting excerpts, semantic and numerical checks. Blank, malformed, truncated and filtered responses fail closed. [JSON Output](https://api-docs.deepseek.com/guides/json_mode/) |
| Streaming | Chat supports SSE. Start non-streaming for structured stages. If enabled later, bound accumulated bytes and elapsed time, discard reasoning content, consume the terminal finish reason and usage, and treat interrupted streams as incomplete. Keep partial prose out of accepted sections and verified answers. [Chat Completions](https://api-docs.deepseek.com/api/create-chat-completion/) |
| Token and spend accounting | Admit each actual dispatch before sending. Measure provider input/completion/total, cache-hit/miss input counts and reasoning details, with reasoning counted once. Use provider pricing in a shared account ledger with separate workload allocations. `GeminiBudget` currently delegates paid costing to a Gemini model table and cannot price DeepSeek. The OpenRouter ledger is also provider-specific. Add an explicit DeepSeek pricing and budget implementation or dependency-injected costing. Require positive request, token and cost budgets and applicable concurrency caps. Unknown rates and failed accounting should prevent dispatch. Budget proposals are configuration names only. |
| Deadlines and errors | Model, token, concurrency and spending bounds should be opt-in configuration. Proposed deadline inputs are `DEEPSEEK_CONNECT_TIMEOUT_SECONDS`, `DEEPSEEK_READ_TIMEOUT_SECONDS`, `DEEPSEEK_TOTAL_TIMEOUT_SECONDS`, and per-workload max output tokens. Respect server cooldown/Retry-After when supplied and use bounded deferred retry for 429 or transient 5xx only when admission permits. Surface 402 as depleted balance, 401/403 as credential or permission failure, 400/422 as request error, and timeout as an incomplete attempt. Avoid hidden model fallback or unaccounted retries. An uncertain dispatch retains its reservation under the existing conservative policy. Keys on one account share provider concurrency limits. [Provider limits](https://api-docs.deepseek.com/quick_start/rate_limit/) · [Error codes](https://api-docs.deepseek.com/quick_start/error_codes/) |

The test-only bridge in `audit/test_hosted_deepseek_contract.py` passes synthetic wire responses through the existing Studio accounting and schema machinery via an in-process mock transport. It exercises one existing Studio role. It verifies shape and accounting behavior without asserting real DeepSeek availability, output quality, SSE support in CiteWise, Q&A implementation or paid cost calculation. No runtime adapter or configuration selector was enabled.

## Integration and rollback

A read-only path comparison between the current original checkout and the audit branch found **zero exact changed-file overlaps**. There are semantic integration points. `backend/app/main.py` and `config.py` have ongoing changes and must continue to initialize `UserRepository.ensure_indexes`, hook the auth middleware and preserve the existing providers and worker lifecycle. The PaperOrchestra runtime needs to keep grounding, budget and recovery behavior from both lines of work. A hosted provider implementation would touch these same modules, so it belongs in a coordinated follow-up after the writing changes are stable. No file was modified in the original checkout.

The Markdown citation defect stays in the earlier handoff. The active `frontend/src/studio/model.ts`, `frontend/src/studio/StudioReview.tsx` and manuscript export changes should converge on the saved claim-to-source map without bypassing the final export gate. Re-run the Phase 2 Markdown fixture against the combined implementation.

1. Finish and record both local changesets before integration. Confirm the original branch state again and create a fresh integration worktree after approval. Land the audit infrastructure independently of any future DeepSeek transport.
2. Verify the integrated startup path, Mongo indexes and permissions, authentication and upload fixtures, checkpoint recovery, citations and all intended exports. Run combined frontend/full backend suites and a browser walkthrough against isolated staging. Check target Linux dependency compatibility and the active Markdown regression.
3. Confirm staged TLS and OAuth, forwarding identity, provider-disabled behavior, Cloudinary authenticated storage, upload limits, and 2 GB memory under representative approved workload. Review logs with synthetic canaries. Use existing backups and capture the previous backend revision, frontend bundle, service environment, Caddy configuration, index directory and artifact versions.
4. After explicit deployment approval, validate the new Caddyfile on the target before reload. Check backend `/health` and `/ready` at loopback and through the proxy, then perform approved sign-in, authorized upload and recovery smoke tests. Keep hosted DeepSeek disabled until its own privacy, budget and controlled test have been separately approved.
5. Roll back by restoring the paired prior backend revision and frontend assets, plus the previous environment and proxy files if changed. Reload services and verify both health endpoints and existing workspace state. Preserve the Atlas data, reservations, signing secret and index. The auth TTL collection is additive and can remain. Do not revert storage or delete quota state as part of routine code rollback.

## Tests, artifacts and reproduction

| Validation | Result |
| --- | --- |
| Focused backend security, restart/outage and persistence | 21 passed, 0 failed, 0 skipped |
| Hosted DeepSeek wire/accounting/schema fixtures | 4 passed, 0 failed, 0 skipped |
| Dashboard command measurement | Both owner fixtures passed before and after |
| Real isolated API restart | Two readiness samples and persistence checks passed |
| Frontend production build with canaries | Build passed. Eight server-only values excluded and the public client ID present. |

Phase 2 results were used for unchanged auth concurrency, proxy, upload and browser tests. The prior run's Markdown failure remains open. No full live workflow, production load test, hosted OAuth flow or live provider test ran in Phase 3.

Use the audit worktree with existing Python, Node and MongoDB dependencies. The restart script validates a fixed loopback Mongo host and uses a randomly named fixture database. The outage fixture terminates only the standalone MongoDB process it starts.

```sh
AUDIT_PYTHON=/path/to/backend/.venv/bin/python sh audit/run-phase3.sh
```

Results are saved in `audit/artifacts/phase3-*.log` and the canary assets in `audit/artifacts/phase3-frontend-canary/`. The before-count artifact was collected against the Phase 2 summary implementation with `check_dashboard_summary.py --expect-commands 4`. Runner and audit-only additions are `audit/check_backend_restart.py`, `audit/check_frontend_boundary.py`, `audit/run-phase3.sh` and `audit/test_hosted_deepseek_contract.py`. Application changes are limited to the two local commits listed above. Nothing was merged, published or deployed.
