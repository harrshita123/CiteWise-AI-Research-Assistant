# Staging and production checklist (integration/citewise-production)

Nothing here has been deployed. Every step that touches the VPS, Atlas, Cloudinary, DNS or a paid provider needs the
owner's approval. The existing deployment steps are in [README.md](README.md); hosted inference in
[HOSTED_DEEPSEEK.md](HOSTED_DEEPSEEK.md).

## Target topology (2 GB Vultr VPS)

- One Uvicorn worker on `127.0.0.1:8000` behind Caddy (HTTPS, same-origin `/api/*`, `/health`, `/ready`).
- No local model on the VPS: `STUDIO_OLLAMA_ENABLED=false` and `RESEARCH_QA_PROVIDER` is not `ollama`. Inference is
  OpenRouter (existing) and, after approval, hosted DeepSeek with concurrency 1.
- MongoDB Atlas (transactions required when hosted inference is on), Cloudinary for PDFs, Chroma and model cache on
  the persistent disk (`STORAGE_DIRECTORY`). LaTeX PDF export runs only if the compiler image is configured; otherwise
  PDF export reports itself unavailable and the other five formats work.
- Swap of at least 1 GB is recommended: embedding model plus one indexing job is the memory peak.

## Staging (isolated; never the production database)

1. Create a separate Atlas database (for example `citewise_staging`) or cluster, a separate Cloudinary folder or
   environment, a staging hostname and a staging Google OAuth origin. Use a separate `JWT_SECRET`.
2. Check out `integration/citewise-production` to `/opt/citewise-staging`, install, build the frontend with
   `VITE_API_BASE_URL=` and the staging `VITE_GOOGLE_CLIENT_ID`.
3. Write `/etc/citewise/staging.env` from `backend/.env.example`: hosting disabled at first.
4. Run the read-only preflight: `.venv/bin/python scripts/staging_preflight.py --env-file /etc/citewise/staging.env`
   (add `--check-cloudinary` for an authenticated ping). It checks settings (names only), HTTPS origins, secure
   cookies, local model off, upload-limit consistency, Atlas reachability, transaction support, index privileges, TTL and
   ledger indexes, memory and swap. Fix every `fail`; `warn` lines for indexes clear after the first start.
5. Start the service, run the preflight again (indexes now present), then `curl /health` and `/ready`.
6. Functional smoke test on staging, with no paid provider: sign-up and sign-in (password and Google), sign-out
   revokes the session (a copied cookie returns 401), 429 after repeated failed sign-ins, PDF upload (25 MiB file
   limit, JSON 413 above it from Caddy), Library edition choice, passage search, a Studio project reopened twice with
   no new work in the log (`benchmarks/studio_manuscript/harness/count_work.py` on the journal export), and draft
   export (DOCX, Markdown, LaTeX, BibTeX, archive).
7. Memory: record peak RSS and swap (`systemctl status citewise`, `free -m`) during one PDF indexing and one Studio
   run; keep one worker and one hosted request in flight unless the measurement leaves at least 300 MB headroom.
8. Failure drills with a disposable job: restart the service mid-run (the job resumes from its saved step and a
   hosted operation is not billed twice), Atlas network interruption (503 and recovery), provider 401/402/429 using an
   invalid key on staging only.
9. Hosted trial (after approval only): enable the profile in `HOSTED_DEEPSEEK.md` on staging, then run
   `benchmarks/hosted_trial/run_trial.py`. Stop on any cap, privacy or evidence-gate failure.

## Production (after staging passes and the owner approves)

1. Back up: Atlas snapshot or `mongodump` of the production database (users, papers, conversations, studio projects,
   orchestra runs, ledgers), the storage directory, `/etc/citewise/backend.env`, the current Caddyfile, systemd unit
   and frontend build. Record the deployed commit.
2. Keep `JWT_SECRET` unchanged. Cookies issued before this release stay valid until their own expiry (at most 60
   minutes) and do not slide; new sign-ins get revocable sliding sessions.
3. New collections and indexes are created on start and do not modify existing documents: `auth_sessions` (TTL),
   `auth_rate_buckets` (TTL), `research_answer_cache` (TTL, first use), `hosted_usage_counters` and
   `hosted_usage_attempts` (only when hosting is on). Confirm the Atlas role has `createIndex`.
4. Deploy with hosting disabled: install requirements, build the frontend, install the unit and Caddyfile
   (`caddy validate` first), restart, check `/health`, `/ready`, sign-in and one passage search.
5. Watch the journal for one hour (`level` WARNING or ERROR, `hosted_*`, `orchestra_worker_error`, 5xx).
6. Enable one hosted lane at a time after approval, with the trial limits first; pause on elevated errors, budget
   drift (`hosted_usage_attempts` with `state: usage_unknown` or a frozen ledger) or memory pressure.

## Rollback

- Hosted inference only: set `CITEWISE_HOSTED_DEEPSEEK_ENABLED=false`, remove `DEEPSEEK_API_KEY` from the
  environment, restore the previous `RESEARCH_QA_PROVIDER`, `OPENROUTER_REQUIRE_ZDR` and `STUDIO_*_ENABLED` values and
  restart. Keep the ledger collections (they record what was spent and any open holds).
- Application: check out the previously recorded commit, restore the previous frontend build, unit and Caddyfile,
  restart and reload Caddy. The new collections are ignored by the old version and can stay; do not delete ledgers,
  manuscript versions or saved drafts.
- Data: restore from the backup taken in step 1 only if the release corrupted data; new sign-in sessions created by
  this release then stop working (users sign in again).
- Rehearse the application rollback on staging before the production deployment.

## Originality, scientific review and formatting release (review-only)

Not deployed. Follow the staging and production steps above; this section lists only what this release adds.

**Settings.** Keep both release switches off (the defaults):
`ORCHESTRA_AUTOMATIC_ORIGINALITY_REVISION_ENABLED=false` (the originality check reports; it never rewrites text) and
`ORCHESTRA_AI_CLAIM_CORRECTION_ENABLED=false` (the experimental correction proposal is hidden and its run is refused).
Authors correct flagged claims themselves; no model call is made by the check, the corrections or formatting.
PDF formatting stays unavailable until `ORCHESTRA_LATEX_IMAGE` and `ORCHESTRA_LATEX_SOCKET` are set by the separate,
approved compiler installation in [latex/README.md](latex/README.md); LaTeX source, BibTeX and the other exports work
without it.

**Data.** New collections `originality_reports` and `formatting_artifacts` (indexes by owner, project and cache key are
created on start). Studio projects gain `scientificReview`, `corrections` and `publication` fields, which older
projects simply lack; nothing existing is rewritten. Formatting artifacts store compiled PDFs (97 KB and 183 KB for the 4- and 8-page validation manuscripts);
watch Atlas storage after release.

**Installation.**
1. Back up as in Production step 1, and record the current values of the `ORCHESTRA_*` settings.
2. Deploy the reviewed commit with both switches off and compilation unconfigured; restart; check `/health`, `/ready`,
   sign-in and one passage search.
3. On a test project owned by a test account: run an originality check, open a flagged claim, check a correction
   without applying it, and export LaTeX source. Confirm the journal shows `ORIGINALITY_REPORT_COMPLETED` and no 5xx.
4. Only after the compiler is installed and approved: set the image digest and socket, restart, format IEEE and
   Springer LNCS previews for the test project and confirm a not-ready manuscript's download returns 409.

**Rollback.** Restore the previous application commit, frontend build and environment, and restart. The new
collections and project fields are ignored by the previous release and can stay; do not delete reports, audits or
manuscript versions, which record authors' decisions. To withdraw PDF formatting alone, clear `ORCHESTRA_LATEX_IMAGE`
and `ORCHESTRA_LATEX_SOCKET`, restart, and stop `citewise-latex.socket`. Restore data from the backup only if the
release corrupted it.
