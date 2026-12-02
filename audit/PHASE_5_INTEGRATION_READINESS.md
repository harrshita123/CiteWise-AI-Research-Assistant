# CiteWise Phase 5 · Integration readiness

December 2, 2026 · `audit/product-readiness` at `1fb4d74` · read-only comparison with `main` at `7994d70` and its working diff.

**Ready for integration review.** Phase 4 contains the disabled hosted transport and ledger. Startup wiring, worker recovery, and cross-format citation parity still gate activation. No application code, active checkout files, earlier commits, or test artifacts were changed in this phase. No test suites, model calls, or production checks ran. All three hosted profile examples parsed with a synthetic key, and the reservation arithmetic was checked offline.

## Integration order

1. **Startup.** After Claude finishes, review the combined diff on a fresh integration branch. In `backend/app/main.py`, parse `HostedConfiguration.from_environment` only for regular mode. Under lifespan, reuse the existing synchronous Mongo coordination client and run `HostedConfiguration.create_chat` and `HostedUsage.reconcile_expired(HostedUsageReport())` in a thread before starting workers. Register chat close on the resource stack so workers stop first. Schedule bounded reconciliation for leases that expire after startup, and report holds that need manual review. Keep the existing Ollama branch, OpenRouter router and ledger, and Studio baseline initialization. With hosted enabled, fail closed on invalid configuration, missing transaction permissions, or failed hosted accounting setup. A Mongo ping alone cannot prove transaction compatibility. Startup must dispatch zero completions.
2. **Research Q&A.** Use `RoutedResearchProvider` in the OpenRouter branch only when hosted Q&A role keys exist. Pass the existing router, request ledger, dispatch cap, and feature/privacy flags. Reject a conflicting configuration that combines local Q&A with hosted Q&A keys. Keep OpenRouter vision and reranking explicit. Keep the existing authorization, source scopes, and verification guards. Require `OPENROUTER_REQUIRE_ZDR=false` for hosted Q&A only after a separate data-handling review. The Phase 4 adapter rejects hosted Q&A if the setting is true. Studio-only activation can retain the original Q&A settings. A routed failure must surface its safe category and must never silently select another paid provider.
3. **Studio.** In `orchestra_runs.dispatch`, resolve the scoped transport for each actual dispatch, before selecting the model, context limits, or cache key. A step such as `final_verify` can call several agent roles. Bind the authenticated owner, project, and checkpoint on both worker and immediate Studio routes. Claude's current `section_action` improve/expand path dispatches `section` or `literature`; use the saved action to select `manuscript_refinement` while preserving the agent prompt and review flow. `purpose_review`, `outline`, `assist`, `matrix`, and `figure_plan` have no Phase 4 hosted mapping. For the hosted-only pilot use an existing approved outline and section actions. Report or reject other model-dependent tasks up front unless an explicit existing provider is available for them. Update capabilities, `start_run` and worker claim eligibility so supported jobs work when the legacy transport is absent.
4. **Accounting and cache.** Use one hosted chat and Mongo account namespace across both lanes. The hosted adapter owns the spend hold. Do not also debit Gemini or Groq for that dispatch. Retain the run-level token/request fence and Q&A per-question cap. Recheck the run fence immediately before HTTP after hosted admission; restore or separately record any run reservation that never dispatches. Reject additional requests during a concurrent hold or provider cooldown. Include owner, paper/project and source versions, active provider and model, route/settings fingerprint, prompt/schema version and task payload in cache identity. Preserve validated cache hits at zero dispatches. Pin the Studio run to a stable fingerprint of its resolved route profile. Account for older jobs with an existing single-provider `budget_version`; pause incompatible runs or explicitly start a new approved run from saved work.
5. **Cancel, resume, restart.** Fence writes against run ID, cursor, lease and project/source version. Derive each hosted operation identity from run ID, cursor, logical subcall (batch or role), source snapshot and request fingerprint. Keep it stable across restarts. Before dispatch, cancellation can release the hold. After dispatch, preserve the charge or unknown hold and reject late writes to a cancelled or stale run. Resume from a committed artifact/cache entry and verify its snapshot. If the provider outcome is uncertain and no usable artifact exists, pause with a clear reason and require an explicitly approved fresh operation after reconciliation. Distinguish a job checkpoint from the provider lease. Current job leases last four minutes. Confirm the longest single stage stays within the lease, or renew the fenced lease for multi-dispatch stages before enabling them. Drain or pause active jobs before switching profiles.

| Coordination point | Exact files and conflict risks |
| --- | --- |
| Startup and routing | Claude has edits in `backend/app/{main,config}.py` and a new `providers/ollama_answers.py`. Preserve his local Q&A selector. Phase 4 files `providers/{hosted_routes,hosted_deepseek,openrouter_answers}.py`, `routers/research.py` and `telemetry.py` have no current dirty overlap in the original checkout. |
| Studio dispatch and recovery | `backend/app/services/{orchestra_runs,orchestra_agents,manuscript_engine}.py`, `backend/app/routers/{orchestra,studio}.py` and `frontend/src/studio/ManuscriptGenerator.tsx` are active. Review provider identity, immediate routes, multi-call stage ordering and the error UI together. Coordinate any lease/retry changes with `backend/app/repositories/orchestra_runs.py`. |
| Export | `backend/app/services/orchestra_export.py`, `backend/app/routers/orchestra.py`, `frontend/src/studio/{model.ts,StudioReview.tsx,orchestraApi.ts}` and `backend/tests/test_export_references.py` are active. Align with the finished claim and publication-identity logic before changing the exporter. |

## Backend environment profiles

These are examples for the approved integration. The process must receive hosted variables through the service environment or the explicitly wired backend settings loader because the Phase 4 reader takes an environment mapping. The Ollama Q&A settings come from Claude's current checkout. Keep all hosted variables disabled on the current branch. Use the real keys only in backend secret storage.

**Local Ollama** · Q&A and Studio on loopback.

```dotenv
CITEWISE_HOSTED_DEEPSEEK_ENABLED=false
CITEWISE_HOSTED_DEEPSEEK_DATA_APPROVED=false
RESEARCH_QA_PROVIDER=ollama
RESEARCH_QA_OLLAMA_URL=http://127.0.0.1:11434
RESEARCH_QA_OLLAMA_MODEL=deepseek-r1:8b
RESEARCH_QA_OLLAMA_CONTEXT_TOKENS=8192
RESEARCH_QA_OLLAMA_TIMEOUT_SECONDS=300
STUDIO_OLLAMA_ENABLED=true
STUDIO_OLLAMA_CONTEXT_TOKENS=8192
STUDIO_OLLAMA_OUTPUT_TOKENS=1100
STUDIO_OLLAMA_TIMEOUT_SECONDS=150
STUDIO_OLLAMA_THINK=false
STUDIO_GEMINI_ENABLED=false
STUDIO_GROQ_ENABLED=false
```

**Shared hosted settings** · both flags remain false until approval. Use an isolated billing account or a ledger namespace shared by every process using the same provider billing account. Confirm prices immediately before the trial. Price fields are USD micros per million tokens and caps are USD micros. The examples use the published peak rates. [DeepSeek models and pricing](https://api-docs.deepseek.com/quick_start/pricing/)

```dotenv
CITEWISE_HOSTED_DEEPSEEK_ENABLED=false
CITEWISE_HOSTED_DEEPSEEK_DATA_APPROVED=false
DEEPSEEK_API_KEY=<backend-secret>
DEEPSEEK_BILLING_ACCOUNT=<stable-approved-billing-account-id>
DEEPSEEK_LIMITS_JSON={"daily_micros":250000,"monthly_micros":250000,"qa_daily_micros":100000,"studio_daily_micros":150000,"concurrency":1,"minute_requests":2,"minute_tokens":56000}
DEEPSEEK_PRICES_JSON={"deepseek-flash":{"input_micros_per_million":300000,"output_micros_per_million":1200000,"cached_input_micros_per_million":6000},"deepseek-v4-pro":{"input_micros_per_million":1320000,"output_micros_per_million":3960000,"cached_input_micros_per_million":44000}}
```

- **Hosted Q&A only.** Set `RESEARCH_QA_PROVIDER=openrouter` and, after privacy approval, `OPENROUTER_REQUIRE_ZDR=false`. Keep the existing Studio flags. Define `CITEWISE_HOSTED_AI_ROUTES_JSON` with the Q&A profile below.
- **Hosted Studio only.** Keep the existing Q&A configuration, including its privacy flags. For the isolated hosted-only trial set `STUDIO_OLLAMA_ENABLED=false`, `STUDIO_GEMINI_ENABLED=false` and `STUDIO_GROQ_ENABLED=false`. Define `CITEWISE_HOSTED_AI_ROUTES_JSON` with the Studio profile below.
- **Both lanes hosted.** Use the Q&A selector and Studio flags above, and combine both objects under one `CITEWISE_HOSTED_AI_ROUTES_JSON` variable. Each role appears once. Keep unrelated OpenRouter settings for explicitly supported auxiliary routes. In the capped pilot set `OPENROUTER_RERANK_ENABLED=false` and `OPENROUTER_VISION_ENABLED=false` and send Q&A requests with `allow_external=false`.
- **Existing-provider rollback.** Set both hosted flags to `false`, remove the hosted secret from the service environment, and restore the previous `RESEARCH_QA_PROVIDER`, `OPENROUTER_REQUIRE_ZDR`, and `STUDIO_*_ENABLED` settings. Restore the previous build/configuration if needed. Retain the ledger, active holds, manuscript versions and saved drafts.

Q&A profile value

```json
{"qa":{"provider":"deepseek","model":"deepseek-flash","max_input_tokens":16000,"max_output_tokens":512,"timeout":25},"complex_synthesis":{"provider":"deepseek","model":"deepseek-flash","max_input_tokens":20000,"max_output_tokens":1024,"timeout":45},"evidence_assessment":{"provider":"deepseek","model":"deepseek-flash","max_input_tokens":20000,"max_output_tokens":1024,"timeout":40},"claim_verification":{"provider":"deepseek","model":"deepseek-flash","max_input_tokens":20000,"max_output_tokens":1024,"timeout":45},"recommendations":{"provider":"deepseek","model":"deepseek-flash","max_input_tokens":16000,"max_output_tokens":512,"timeout":25}}
```

Studio profile value

```json
{"manuscript_generation":{"provider":"deepseek","model":"deepseek-v4-pro","max_input_tokens":24000,"max_output_tokens":1536,"timeout":60},"manuscript_refinement":{"provider":"deepseek","model":"deepseek-v4-pro","max_input_tokens":24000,"max_output_tokens":1536,"timeout":60},"manuscript_verification":{"provider":"deepseek","model":"deepseek-flash","max_input_tokens":20000,"max_output_tokens":1024,"timeout":45}}
```

## Proposed first live trial

**Maximum 16 hosted dispatches and USD 0.25 total across one controlled UTC window, with concurrency one.** Use two or three public indexed sources with reviewer-checked passages, one authorized test account and isolated data. Disable optional recommendations, reranking, vision, external escalation, automatic paid fallback, and automatic redispatch after a provider attempt. Enforce the cumulative dispatch count in the trial runner before HTTP. The ledger's minute and spending limits alone do not enforce a 16-call trial total. Count every upstream attempt including a failed one. Stop if any cap, privacy check, or evidence gate fails.

| Case | Dispatch ceiling | Check |
| --- | ---: | --- |
| Simple fact | 2 | Direct answer, exact passage and PDF page |
| Numerical | 2 | Value, unit, denominator or cohort, and source page |
| Comparative | 3 | Separate source attribution and fair comparison |
| Conflicting | 3 | Both positions cited and uncertainty preserved |
| Unsupported | 2 | Clear abstention, zero invented citations |
| One Studio section | 2 | One draft and one verification batch, then approval and saved-version reload |
| Refine that section | 2 | One refinement and one verification batch, with verified claims and history preserved |

Use a short section that fits one verification batch. If correctness requires another call, stop that case and record the unmet check. At the example peak rates, the sum of worst-case reservations for 12 Flash Q&A calls, two Pro Studio calls, and two Flash Studio verification calls is about **USD 0.177**. The offline ledger calculation is 176,732 USD micros using per-request rounding, configured token ceilings and uncached input pricing. The amount is an estimate. Record per-case model, dispatches and cache hits, provider input/output/cache/unknown counts, finish reason, elapsed time, citation and unsupported-claim outcomes, and computed versus provider-billed cost. If invoice detail is unavailable, record billed cost as unknown until reconciliation. Only request approval for a full manuscript after these cases pass.

## Coordinated Markdown fix

The saved Phase 2 fixture already reproduces the defect. The active Markdown button still serializes editor text in the browser and sees legacy inline markers only. Clean text with current claim mappings therefore loses citations, and the browser-only path bypasses the server's publication-identity check.

- Add `markdown` to the existing authenticated, version-checked `ExportRequest.format` and use the same saved-project and approved-source snapshot as DOCX, LaTeX, PDF and archive. Replace the browser Blob path in `StudioReview` with the existing export API flow. Preserve tables, disclosure, the selected citation style and figure options. Reuse the server's draft consent and error handling.
- Share the committed `with_claim_citations` → `reference_records` → `draft_notice` logic across renderers. Compute ordered reference IDs once from the canonical rendered section order. Keep valid legacy markers but enforce the same approved-source and publication checks. Use the same source IDs and, for numeric styles, numbering in DOCX, Markdown, rendered PDF and LaTeX. Check bibliography ordering where the LaTeX venue applies its own style. Archives must ship the matching LaTeX/BibTeX pair and any Markdown copy must come from the same renderer. References-only mode keeps the same bibliography. Preserve existing draft labeling and explicit unverified-publication opt-in for drafts. Keep the default rejection and do not weaken evidence verification or promote an unchecked claim.
- After the fix, rerun the saved clean-body fixture plus legacy and mixed markers, repeated or multiple references, changed claim text or source version, removed/unapproved and cross-owner sources, unverified publication identity with and without draft opt-in, references-only mode, stale project versions, and archive/PDF rendering. Require parity in source identity, first use, draft labels and failure behavior. No fix was applied in Phase 5.

## Deployment gate for the 2 GB Vultr host

- **Atlas and indexes.** On staging use the release role and topology to prove session/transaction support with majority commit, account-wide concurrency under simultaneous requests, and safe rollback on a failed transaction. Confirm permission for reads, writes and index creation. Check `hosted_usage_counters.expires` TTL with `expireAfterSeconds=0`; check `hosted_usage_attempts` indexes on `(account,state,expires)`, `(account,operation_key)`, `(account,user,created desc)`, plus Studio lease and cache indexes. Historical reservations have no TTL. Check `auth_rate_buckets.expires_at` TTL and shared throttling, 429/Retry-After, and 503 on failed admission. [Atlas database users and roles](https://www.mongodb.com/docs/atlas/security-add-mongodb-users/) · [MongoDB transactions](https://www.mongodb.com/docs/manual/core/transactions/)
- **Network, sign-in and storage.** Validate Caddy config and certificate renewal, same-origin routes, trusted loopback forwarding and a private port 8000. Match `GOOGLE_CLIENT_ID` and `VITE_GOOGLE_CLIENT_ID` and verify the exact HTTPS origin, OAuth consent and secure cookies. Verify authenticated Cloudinary assets, signed URL expiry and owner isolation. Verify Chroma and uploads remain persistent. Validate the default 25 MiB file limit and 26 MiB request limit (`MAX_PDF_SIZE_MB`, `CITEWISE_UPLOAD_REQUEST_MAX`), including a JSON 413 from Caddy.
- **Capacity and recovery.** Start with one loopback Uvicorn worker and one hosted request in flight. Measure peak RSS, swap and headroom under representative indexing, one active generation, and separately one isolated PDF compilation before allowing overlap. Verify bounded compiler resources. Exercise provider 401/403, 402, 429, malformed output, timeout, and Mongo interruption. Kill/restart only a staging worker with a disposable job to verify leases, checkpoints, reconciliation and unchanged source authorization.
- **Release and rollback.** Keep secrets in the restricted backend environment file, never a `VITE_*` variable. Validate secret-safe logs, sanitized errors and service health/readiness. Keep the prior app/frontend/Caddy/service configuration and DB backup, and rehearse restoring them without deleting ledgers or undoing accepted draft revisions. Deploy infrastructure with hosting disabled first after approval, then validate one hosted lane at a time. Pause dispatches on elevated errors, budget drift or memory pressure.

**Remaining blockers** · Claude's finished revision and explicit integration approval, shared-branch startup/worker and export checks, Atlas role/transaction and Vultr capacity checks, provider privacy approval, and a bounded live trial. Existing Phase 4 test results are in `PHASE_4_HOSTED_DEEPSEEK.md`. Run only changed-path checks after integration.
