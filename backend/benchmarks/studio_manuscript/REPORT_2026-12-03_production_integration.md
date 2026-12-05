# Production integration report, 3 December 2026

The integration branch was local during this report: nothing pushed,
merged into `main`, or deployed. No paid provider was enabled and no billable call was made. Production data, the Vercel
demo were untouched.

## Checkpoints and commits

| Ref | Commit | Content |
| --- | --- | --- |
| `local stabilization checkpoint` | `db5bb9e` | Snapshot of the stabilization branch's uncommitted product work on `main` (130 files; no credentials, PDFs, databases or benchmark artifacts). `main`'s checkout and index are unchanged. |
| `local product-readiness checkpoint` | `392411b` | The integration branch's `audit/product-readiness` (its checkout was clean) |
| `integration/citewise-production` | `7d4d8a3` | Merge of the integration branch onto the stabilization branch's checkpoint, conflicts and semantic fixes |
| | `4240f09` | Hosted DeepSeek integration, trial runner, staging preflight, documentation, tests |
| | (this report) | |

## Conflicts and semantic fixes

- Textual (3): `providers/openrouter_answers.py` (kept the integration branch's `developer` field with the stabilization branch's provider label),
  `pages/PapersPage.tsx` and `pages/ResearchPage.tsx` (union of imports; the integration branch's shared ready-paper loader feeds
  the stabilization branch's multi-paper panel).
- Semantic: the integration branch's sign-in throttle runs before the stabilization branch's revocable session is created (test added: a throttled
  sign-in creates no session); the integration branch's auth audit now uses a session store and checks that sign-out revokes a copied
  cookie; choosing a publication edition now notifies other views (the integration branch's ready-paper cache); `/compare` had no usage
  scope, so every hosted multi-paper call would have been refused by the integration branch's adapter (fixed).

## Hosted DeepSeek integration (disabled by default)

- Startup: configuration from the service environment or `backend/.env`; fails closed on invalid configuration,
  unapproved data handling, local Q&A with hosted Q&A roles, missing MongoDB transactions or failed ledger setup;
  reconciles expired holds at startup and every 5 minutes; no completion at startup; hosted Studio uses the writing
  cache.
- Roles: `qa`, `numerical`, `complex_synthesis`, `multi_paper`, `external_evidence`, `evidence_assessment`,
  `claim_verification`, `recommendations`, `manuscript_planning`, `manuscript_generation`, `manuscript_refinement`,
  `manuscript_verification`. Q&A and Studio are configured independently. Optional Q&A kinds default to the same
  provider's base route; nothing falls back to another paid provider.
- `RoutedResearchProvider.route_fingerprint` isolates saved answers and suggestions by hosted model and limits.
- `DeepSeekError` is reported with the same safe message in `/ask` and `/compare`.
- Studio: per-dispatch hosted transport bound to owner, project and operation id `run:cursor:retry_count:role:subcall`
  (a restart cannot bill twice; an approved retry is a new operation); improve, expand and correct use the refinement
  route; the hosted ledger alone accounts for hosted spend; runs pinned to the route profile; hosted-only tasks with an
  unconfigured route are refused before any dispatch; deterministic verification guards apply to the hosted model.
- Compound multi-paper questions: the best passage for each requested detail from every paper, then the whole
  question, within the same 3-passage limit (no model call).
- Models confirmed on DeepSeek's official docs (3 Dec 2026): `deepseek-flash`, `deepseek-v4-pro`; peak prices match
  the configured example.

Spending controls are the integration branch's, unchanged: transactional reservations, daily, monthly and per-lane budgets, per-minute
request and token limits, concurrency, cooldowns, duplicate and operation guards, per-user (hashed) attempt records.

## Tests

| Suite | Result |
| --- | --- |
| Backend, full, scratch MongoDB | 841 tests OK (11 skipped: explicit live-model, Groq and real-Nature-PDF trials) |
| Hosted adapter and ledger, replica-set MongoDB (`audit/run-phase4.sh`) | 16 OK + 172 regression OK |
| Authentication audit and hosted contract (`audit/test_auth.py`, `test_hosted_deepseek_contract.py`) | 13 OK |
| New `tests/test_hosted_integration.py` | 16 OK (part of the 841) |
| Frontend | 85 pass; TypeScript clean; production build passes |
| Live reopen check on the integration branch (4 written projects, refresh, Library, Research; restart; repeat) | 0 discovery, model, PDF, matrix, verification or suggestion work in both passes |
| Staging preflight on a disposable replica set | transactions, session TTL, hosted counters TTL and 3 ledger indexes present |

## Deliverables

- `deploy/HOSTED_DEEPSEEK.md`: variables, roles, example profile, spending controls, trial.
- `deploy/STAGING_AND_PRODUCTION.md`: staging, production checklist and rollback.
- `backend/scripts/staging_preflight.py`: read-only preflight (no AI call, no write, no secret printed).
- `backend/benchmarks/hosted_trial/`: 7-case plan (16 dispatches, USD 0.25, worst case USD 0.18) and runner that
  refuses to start without approval.
- `backend/.env.example`: session and hosted variables (disabled).

## Remaining limitations

1. Hosted inference is untested against the real API (by design until approval). Answer quality, latency and cost are
   unmeasured; the trial measures them.
2. A hosted Studio dispatch that receives 429 after sending is recorded as dispatched; the step retries under a new
   operation id within the step limit, and an author retry is a new operation.
3. Immediate Studio features that use the local semantic verifier (`studio_model_runtime`) are unavailable in a
   hosted-only Studio configuration.
4. "Supported" precision for manuscript verification: 79% on the unseen AI-labelled set (local model); not
   human-validated.
5. Compound-question retrieval is deterministic splitting on question words; unusual phrasing falls back to the
   whole-question retrieval.
6. Not tested on Atlas, Cloudinary, Caddy, Google OAuth or the VPS (staging checklist).
