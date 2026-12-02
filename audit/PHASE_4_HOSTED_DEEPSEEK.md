# CiteWise Phase 4 · Hosted DeepSeek

December 2, 2026 · `audit/product-readiness` · base `25c6193`

## Readiness

The direct transport, opt-in role configuration, and transactional ledger are ready for integration review. The FastAPI research endpoint was exercised with the new adapter through its normal ask and verification path. PaperOrchestra's existing section and verification agents were exercised with two independently configured hosted models. All provider responses were mocked. The application startup and Studio worker bindings remain a coordinated integration step because the original checkout contains active changes in those modules.

| Capability | Implementation |
| --- | --- |
| Research Q&A and complex synthesis | `RoutedResearchProvider` reuses the existing prompts, response schemas, source mapping, and per-question dispatch cap. Simple and complex answer generation have independent role settings. The same roles apply to generation with external evidence. |
| Evidence assessment, verification, recommendations | Assessment and reassessment share one configurable role. Semantic claim verification and recommendations have independent roles. Existing retrieval, contradiction handling, numerical checks, exact quote validation, external source separation and verified-answer caching stay in the request pipeline. |
| Manuscript generation, refinement, verification | `studio_transport_for_role` provides an owner- and project-scoped transport using the existing `generate_content(model, payload)` contract. Section and literature roles can differ from refinement and verification. The adapter applies the lower of the input task's output limit and the configured role limit. |
| Existing providers | Unconfigured roles can use their existing providers. A failed hosted call never switches providers. OpenRouter vision and reranking stay with OpenRouter. Studio selection keeps the existing transport for unconfigured roles. |
| Transport and output | Fixed HTTPS endpoint, ordinary chat, JSON-object mode, local schema validation, and buffered SSE with terminal finish validation. Only the final candidate content is returned. Blank output, partial streams, invalid schemas, and output truncation are rejected. |
| Errors | Fixed categories for 401/403, 402 balance exhaustion, 429, upstream failure, invalid output, timeouts and connection errors. Only a pre-dispatch connection failure can retry once. A timeout after dispatch keeps its reservation. Q&A responses use safe user-facing wording. Studio transports return normalized categories for the coordinated worker and UI binding. |
| Observability | Attempt records include provider, model, HTTP status, finish reason, duration, dispatch count and provider-reported tokens. The research summary counts DeepSeek separately from OpenRouter. Missing usage is represented as null. Prompts, reasoning text, raw upstream errors, credentials and source excerpts are excluded from the hosted events. |

DeepSeek documents `deepseek-flash` and `deepseek-v4-pro` on the official endpoint. The implementation makes model IDs configurable. It uses the documented `thinking` and `max_tokens` fields. JSON mode asks for a JSON object and includes the schema in instructions. The provider does not enforce that schema. The adapter validates locally before forwarding the result to CiteWise. SSE is fully validated before any content reaches an agent. Browser token-by-token streaming is outside the current structured workflows. [API quickstart](https://api-docs.deepseek.com/) · [Chat completions and SSE](https://api-docs.deepseek.com/api/create-chat-completion/) · [JSON output](https://api-docs.deepseek.com/guides/json_mode/) · [Error categories](https://api-docs.deepseek.com/quick_start/error_codes/)

## Cost controls and recovery

- One billing-account namespace spans Q&A and Studio. MongoDB transactions serialize admission and atomically apply the global UTC daily and monthly US-dollar caps, each lane's daily cap, the minute request and token limits, the in-flight cap, the duplicate fence, and the per-user attempt record. Use the same account namespace from every process serving that billing account. Existing OpenRouter, Gemini, and Groq usage collections are independent.
- Each request reserves the configured input ceiling and bounded output at uncached rates. UTF-8 request size plus framing is checked before admission. This is a conservative application bound. The live provider's tokenizer and usage counters still need a small controlled comparison. If reported usage exceeds a reservation, the ledger records the excess and freezes future admission for operator review. The fixed UTC-minute fence can burst at a minute boundary. Start below provider limits and use a concurrency cap of one until staging measurements support raising it.
- Known usage reconciles against the pricing snapshot stored on the reservation. Calculated cost uses configured rates, including the cache-hit split when available. It is an estimate from reported tokens. Select current peak rates for conservative admission and compare them with the provider invoice before any adjustment. When usage or the required cache split is unknown, the ledger retains the full hold and exposes the cost as unknown. [Models and pricing](https://api-docs.deepseek.com/quick_start/pricing/) · [Rate limit and isolation](https://api-docs.deepseek.com/quick_start/rate_limit/)
- A proven pre-dispatch cancellation releases the spend hold. An expired or interrupted request keeps its hold because provider billing may have occurred. Expiration releases the concurrency lease. The durable operation fence stops redispatch of the same checkpoint and payload after restart, even if the original response was never saved. Reconciliation changes the attempt's state and keeps its record. Review unresolved attempts before approving a new operation for the affected checkpoint.
- Rate limits and overload set a shared cooldown. Credential and balance rejections also set a cooldown. The ledger creates a TTL index only for short-lived minute counters. Attempt documents and spend counters are retained. Start monitoring aged reservations, unknown usage and overages as soon as staging enables the adapter. Production needs a capacity and retention policy for these historical records.

## Backend environment after coordination and approval

The configuration reader returns disabled by default and requires a separate data-handling approval flag. The following values illustrate the format. The spending amounts and prices are synthetic. Set reviewed limits and current peak prices before activation. USD values are measured in millionths of a dollar. Price fields are expressed as USD micros per million tokens.

```dotenv
CITEWISE_HOSTED_DEEPSEEK_ENABLED=false
CITEWISE_HOSTED_DEEPSEEK_DATA_APPROVED=false
DEEPSEEK_API_KEY=
DEEPSEEK_BILLING_ACCOUNT=citewise-hosted-staging
DEEPSEEK_LIMITS_JSON={"daily_micros":100000,"monthly_micros":500000,"qa_daily_micros":40000,"studio_daily_micros":60000,"concurrency":1,"minute_requests":2,"minute_tokens":40000}
DEEPSEEK_PRICES_JSON={"deepseek-flash":{"input_micros_per_million":1000000,"output_micros_per_million":2000000,"cached_input_micros_per_million":250000},"deepseek-v4-pro":{"input_micros_per_million":1500000,"output_micros_per_million":3000000,"cached_input_micros_per_million":350000}}
CITEWISE_HOSTED_AI_ROUTES_JSON={"qa":{"provider":"deepseek","model":"deepseek-flash","max_input_tokens":16000,"max_output_tokens":512,"timeout":25},"manuscript_generation":{"provider":"deepseek","model":"deepseek-v4-pro","max_input_tokens":24000,"max_output_tokens":1024,"timeout":60}}
```

Available route keys are `qa`, `complex_synthesis`, `evidence_assessment`, `claim_verification`, `recommendations`, `manuscript_generation`, `manuscript_refinement` and `manuscript_verification`. Each record can set `thinking` to a Boolean. Start with one role enabled. Use a dedicated backend key and secret store or the protected service environment file. The hosted endpoint does not inherit OpenRouter's privacy policy. The Q&A adapter rejects any hosted Q&A route when OpenRouter's zero-data-retention setting is required. Keep that protection in place wherever it is required.

## Integration, staging and rollback

1. Compare the final Claude changes with this branch after the benchmarks finish. The original checkout had changes in `backend/app/main.py`, `config.py`, `routers/studio.py`, `routers/orchestra.py`, `services/orchestra_agents.py`, `services/orchestra_runs.py` and `frontend/src/studio/ManuscriptGenerator.tsx`. Phase 4 leaves those files alone. Resolve provider binding changes after the writing and export behavior is present in the integration branch.
2. Bind the optional configuration in FastAPI lifespan using the existing synchronous Mongo client. Offload synchronous index creation and reconciliation. When hosted Q&A roles are present, instantiate `RoutedResearchProvider` with the existing OpenRouter router, ledger, and policy arguments. Close the hosted HTTP client through the existing lifespan resource stack. Verify startup with the flag off and verify the TLS and database configuration separately before enabling it.
3. Resolve the Studio transport with the authenticated owner, project and server-generated checkpoint identity after the existing project and source authorization checks. Resolve it before selecting the model and cache key for a stage. Keep the existing job-wide token reservation and claim verification. Apply the hosted ledger once. Do not double-charge hosted calls through the Gemini/Groq ledger. Validate and persist checkpoint output before resuming dependent stages. Map the new categories through the merged Studio error-state UI. Account for cache hits without redispatch. Explicitly review a checkpoint stopped by the durable operation fence.
4. Run the merged branch against isolated storage and a replica set with every HTTP provider stubbed. Cover both Studio entry paths, mixed-provider roles, resume and cancellation, stale evidence, signed-in ownership, failed Mongo admission, 429 messaging, logs, citation rejection, and the known Markdown citation defect from Phase 3. Include browser confirmation for the new Studio error states and the legacy route defaults.
5. Before any live inference, obtain approval for data handling, model access, and an explicit dispatch and spend cap. Start with public indexed evidence, one Q&A answer plus verification, and one Studio section plus verification. Check resolved model IDs, correct citations and quoted source evidence, token split, finish reasons, admission and settlement, provider invoice, latency and an existing project draft resuming at the correct checkpoint. Exercise SSE live only if the release depends on it. Treat provider metrics and 2 GB host memory under load as outstanding measurements.
6. Roll back by disabling the feature flag and redeploying the prior approved configuration or release. Let existing hosted work settle or pause it at a saved checkpoint first. Preserve manuscripts, source versions, reservation records, and cooldown state. Confirm normal OpenRouter Q&A and the prior Studio transport in staging after rollback.

## Changed files

| File | Purpose |
| --- | --- |
| `backend/app/providers/hosted_deepseek.py` | Dedicated HTTP transport and safe error normalization |
| `backend/app/providers/hosted_routes.py` | Environment reader, Q&A role adapter and Studio scoped transport |
| `backend/app/repositories/hosted_usage.py` | MongoDB transactional reservation, usage and restart recovery |
| `backend/app/providers/openrouter_answers.py` | Model attribution shared with both providers |
| `backend/app/routers/research.py` | Safe hosted failure messages and independent rate-limit headers |
| `backend/app/telemetry.py` | Hosted provider attempt totals in the research journey summary |
| `backend/requirements.txt` | Runtime HTTP client dependency |
| `audit/test_hosted_deepseek.py`, `audit/run-phase4.sh` | Mocked provider tests, real disposable MongoDB tests and targeted regression runner |
| `audit/PHASE_4_HOSTED_DEEPSEEK.md` | Implementation, configuration, integration and rollback record |

## Measured local results

- 16 Phase 4 tests passed, including 11 mocked provider and application-path tests and five transactional tests using the disposable MongoDB replica set. A synthetic indexed paper produced a verified PDF citation. The first request dispatched two mocked DeepSeek calls (generation and verification), with 120 fixture tokens each. A repeated question reused the verified answer with zero calls.
- 169 targeted OpenRouter, claim verification, and final verification regression tests passed. The previous phases' broader audits were not repeated.
- No hosted or local model inference occurred. Real model accuracy, provider-billed tokens, production latency, account eligibility and full Studio workflow readiness remain to be measured.

## Reproduce

Run from the isolated worktree with the installed backend dependencies and a local `mongod` binary. The runner starts a new temporary replica set bound to loopback and checks the fixture process identity before initialization. The suite uses intercepted HTTP responses throughout. It stops its own fixture process when complete.

```sh
AUDIT_PYTHON=/Users/apple/citewise-ai-research-assistant/backend/.venv/bin/python ./audit/run-phase4.sh
```
