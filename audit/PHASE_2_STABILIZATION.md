# CiteWise Phase 2 stabilization

December 2, 2026 · `audit/product-readiness` · Independent audit baseline `0e49158`

## Outcome

Authentication throttling, bounded PDF upload requests, and the duplicate ready-paper fetch were addressed in the isolated audit worktree. The original checkout still contains separate in-progress Studio/provider work. The Markdown citation defect reproduces on the committed baseline and is handed off below.

## Authentication

The baseline had no auth throttle in the routes, application middleware, or checked-in Caddy configuration. Password login performed account lookup and password verification on every valid payload. Registration hashed a password before attempting the unique database insert. No password reset route is implemented.

- Password login, signup, Google token exchange, and demo guest creation now consult shared MongoDB counters before their expensive or state-changing work. Login uses a broad client-network quota and a smaller per-account quota within that network. A blocked account/network pair leaves other accounts eligible until the broad quota is exhausted. IPv6 clients are grouped by /64.
- Limits are configurable. The default window is 60 seconds and the quotas are 60 logins per network, 10 logins per account within that network, 15 signups, 60 Google exchanges, and 6 demo starts per network. Argon2 work and Google verification have separate per-process concurrency pools, each defaulting to four slots.
- Fixed-window, expiring HMAC keys avoid retaining raw IP addresses or emails in the limiter collection. MongoDB applies the increment atomically and saturates a blocked bucket. The TTL index is created during user repository initialization. Two loopback clients sent 24 simultaneous admissions against one bucket and exactly five were admitted under a cap of five.
- Excessive traffic receives a generic 429 and Retry-After. The database failure path returns 503 without invoking credential work. Invalid and unknown login credentials already give the same response. Registration now uses generic failure wording. Its existing 409 contract is still distinguishable from successful signup, so complete registration enumeration resistance would need a confirmation flow with indistinguishable responses.
- The app uses the ASGI client address. Uvicorn trusts forwarding from loopback only. The direct Caddy proxy replaces client-supplied X-Forwarded-For with its observed peer. The local proxy smoke confirmed replacement. A preceding CDN or load balancer needs explicitly verified trust ranges to preserve correct attribution. The current quotas reduce repeated attempts from one network and do not impose a cross-network account lockout.

## PDF uploads

The baseline checked auth and ownership, MIME and PDF magic bytes, file size, page count, extracted-character count, damaged and password-protected files, and storage cleanup. The file-size check ran after multipart parsing. Caddy had no upload limit.

- The upload endpoint now checks declared length before parsing and counts streamed bytes as they arrive. It accepts one file, closes partial multipart spools on oversized and disconnected streams, sanitizes the display basename and keeps the PDF suffix. The generated storage ID remains independent of the upload name.
- **25 MiB PDF support is unchanged by default.** The whole-body limit is the configured PDF size plus 1 MiB for framing. The Caddy default is 26 MiB and the deployment guide documents keeping the values aligned. Known oversized requests are rejected before app multipart parsing, and streaming overflows return 413 with safe text. Caddy 2.10.2 can forward headers or a bounded prefix before rejecting. The smoke test verified that no oversized body completed upstream.
- Existing extraction and ingestion safeguards were retained. A parser process isolation or hard CPU deadline would be a separate change. The 2 GB VM should be checked with representative PDFs one at a time before enabling broader load.

## Research requests and Q&A

The baseline's WorkspaceLayout and ResearchPage both fetched the same first 100 ready papers on mount. This was reproduced in a production build, independently of React Strict Mode. The in-flight request is now shared per owner without retaining settled results. Upload, deletion and manual Library refresh invalidate the request and refresh the sidebar. Old sidebar results cannot overwrite a newer fetch. Signing out clears outstanding request references. React Strict Mode and the 100-item selector limit are unchanged.

| Same isolated Chrome fixture | Before | After |
| --- | ---: | ---: |
| Ready-paper requests on direct Research entry | 2 | 1 |
| Unstubbed routes in final run | — | 0 |

The browser also observed the add, remove and rename effects in the ready-paper sidebar after upload, deletion and fixture-backed Library refresh. Research opened after deletion without including the deleted paper in its selector.

The relevant backend and frontend fixtures cover OpenRouter request configuration, bounded timeouts and retries, invalid or truncated responses, provider unavailability, HTTP 429 and Retry-After, concurrent/client submission handling, Q&A citations and abstention, Tavily fallback behavior, and conversation persistence with in-memory fixtures. Model routing, credentials and quota records were untouched. The optional public-PDF concurrent integration fixture was skipped because its PDF was absent in the audit worktree. No live inference or external provider request was part of this run.

## Markdown citation handoff

- Affected code is `frontend/src/studio/model.ts`, function `manuscriptMarkdown`, called by the Markdown action in `frontend/src/studio/StudioReview.tsx`. The export scans section strings for legacy inline markers. The current editor stores clean text and keeps source and passage IDs, status and section ID in separate claim mappings. Without a marker, the Markdown export never enters the citation registration branch.
- The fixture has clean Introduction text, one supported claim mapped to an approved source, one unchecked claim, and an incomplete review. The downloaded Markdown keeps the draft notice but has neither the supported citation number nor its source. See `artifacts/phase2-browser/fixture-draft.md` and `artifacts/phase2-browser/results.json`.
- Server DOCX uses `with_claim_citations` in `backend/app/services/orchestra_docx.py`. LaTeX, BibTeX, source archive and the PDF source path use the same mapping through `backend/app/services/orchestra_export.py`. Fixture tests covered the server citation mapping, bibliography order and unverified-source gate. The missing-marker defect is in the separate browser Markdown path.
- Both Studio frontend files and the server export code overlap with active writing work. Implement Markdown mapping alongside the current manuscript/export implementation. Reuse the same eligible, current claim-to-source rules and first-use reference ordering as the other formats. Preserve legacy markers, skip stale or unchecked claims, and preserve draft and unverified-source handling. Add a test with two sources cited in reverse library order, an edited claim, an unchecked claim and an unresolved publication. Check that Markdown and server exports agree about numbered references.

## Production configuration and remaining checks

| Area | Checked-in behavior | Remaining deployment check |
| --- | --- | --- |
| Auth and uploads | Atomic MongoDB limiter, loopback-only forwarding trust, capped multipart and JSON 413. | Confirm TTL permissions, run invalid-login and controlled cap tests in isolated staging, and establish correct client identity at the effective ingress. |
| HTTPS, cookies and CORS | Caddy hostname enables automatic HTTPS in production. Secure cookies and the exact allowed origin are documented. | Check deployed TLS, Google OAuth origin, secure-cookie setting and effective CORS. |
| Health and workers | `/health` is liveness. `/ready` uses a two-second MongoDB ping. The systemd unit uses one loopback Uvicorn process with structured logs. | Keep one worker on the 2 GB host until budget and resident memory are measured. Alert on readiness and verify service restart recovery. |
| Request deadlines and DB pool | Startup bounds the Mongo ping to 10 seconds and the auth counter access to 2 seconds total. The existing OpenRouter request timeout defaults to 120 seconds. Pool size and the Caddy read timeout are not explicit in the checked-in stack. | Measure real Mongo pool and VM behavior before tuning. Confirm the target ingress idle/read policy supports slow uploads without extending provider timeouts. |
| Secrets, logging and disk | Environment file is outside checkout. Uvicorn access logging is disabled in the unit, and logging redaction fixtures pass. The journal drop-in declares 500 MiB and 14 days. | Confirm env file permissions, installed retention settings, disk headroom and sign-in error telemetry. |
| Runtime | Local verification used macOS arm64, Python 3.14, Node 20.19 and Caddy 2.10.2. The Linux deploy guide specifies Python 3.13 and Node 24. | Validate the exact installed target versions and package compatibility. Studio quality and Markdown remain separate readiness gates. |

Production settings, current certificates, regional latency, Cloudinary/Atlas capacity, VM memory and active provider quotas were outside the local audit. No files were changed in the original checkout. No production server was contacted.

## Reproduction and artifacts

Run from the audit worktree using existing installed dependencies and a disposable local database. The Mongo concurrency test accepts a single loopback host and creates and removes only its randomly named test database.

```sh
TOKENIZERS_PARALLELISM=false OMP_NUM_THREADS=1 \
  CITEWISE_AUTH_TEST_MONGO=mongodb://127.0.0.1:27017 \
  AUDIT_PYTHON=/path/to/backend/.venv/bin/python sh audit/run-backend-fixtures.sh
(cd frontend && npm test && npm run build)
node audit/browser.mjs audit/artifacts/phase2-browser-repro
python3 audit/check_proxy.py /path/to/caddy
```

- Backend final run: **377 passed, 1 skipped, 0 failures**, including the two-client MongoDB test. The earlier pass summaries were followed by a native macOS teardown abort. The final run completed cleanly with native tokenizer concurrency bounded.
- Frontend: **55 passed**, zero failures, production build succeeded. Browser: **13 passed, 1 failed**. The only failed check is the existing Markdown citation regression. The fixture runner surfaces that failure with an exit status of 1.
- Caddy: checksum-verified v2.10.2 binary, configuration valid, health and synthetic proxy checks passed for header replacement and fixed and streamed oversized requests. No public listener or external TLS test was started.
- Artifacts are in `audit/artifacts/`. Use `phase2-backend-stable.log`, `phase2-frontend.log`, `phase2-build.log`, `phase2-caddy.log`, `phase2-browser/results.json`, and the browser screenshots and Markdown fixture. The prior measurement is in `browser-audit/results.json`.

## Integration order and local commits

1. Review `786ff8f` for `backend/app/services/auth_throttle.py`, `backend/app/repositories/users.py`, `backend/app/routers/auth.py`, auth/telemetry fixtures and `deploy/citewise.service`. Validate the MongoDB TTL index and forward-address handling in staging.
2. Review `2147b41` for `backend/app/routers/papers.py`, `backend/tests/test_papers.py`, `deploy/Caddyfile`, `deploy/README.md` and the `audit/check_proxy.py` smoke. Match the proxy cap to the backend setting and exercise upload boundaries.
3. Review `243b5ab` for `frontend/src/services/papersApi.ts`, `frontend/src/components/WorkspaceLayout.tsx`, `frontend/src/pages/ResearchPage.tsx`, `frontend/src/pages/PapersPage.tsx` and the Chrome regression. This can be integrated independently of runtime capacity changes.
4. Coordinate Markdown with the current writing changes, then rerun the existing export fixture and authorized staging checks on the combined tree. Keep the production release pending approval.

Reference: [Caddy request body limits](https://caddyserver.com/docs/caddyfile/directives/request_body) and [Caddy reverse proxy headers](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy).
