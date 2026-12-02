# CiteWise deployment

For the isolated mentor demo, use [the demo setup guide](DEMO-LOCAL.md) and the demo environment template.

The template assumes one Linux VM with systemd, Python 3.13, Node.js 24, Caddy 2.10.2 or newer, and a public DNS name. Caddy serves the Vite build and proxies `/api/*`, `/health` and `/ready` to Uvicorn on loopback. Use a persistent disk for Chroma, cached models, and any legacy PDFs. Mount or copy the existing storage directory if the demo must include previously uploaded PDFs.

## Configuration

Use a dedicated `citewise` service user and a readable checkout at `/opt/citewise`. Create `/etc/citewise/backend.env` with access restricted to the operator. Use the current MongoDB Atlas database and OpenRouter key.

| Setting | Production value |
| --- | --- |
| `MONGODB_URI`, `MONGODB_DATABASE` | Existing Atlas connection and database. Allow the VM's egress IP in Atlas. |
| `STORAGE_DIRECTORY` | Existing or restored persistent storage, such as `/var/lib/citewise`. The service user needs write access. |
| `JWT_SECRET` | A server-only secret of at least 32 characters. Preserve the existing secret to keep current sessions valid. |
| `ALLOWED_ORIGINS` | Exact public origin, including `https://` and without a trailing slash. |
| `SESSION_COOKIE_SECURE` | `true` |
| `GOOGLE_CLIENT_ID`, `VITE_GOOGLE_CLIENT_ID` | Same Google OAuth web client ID. Register the public HTTPS origin under Authorized JavaScript origins. If the consent screen is in Testing, add the mentor as a test user. |
| `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY`, `CLOUDINARY_API_SECRET` | Existing configured Cloudinary environment and authenticated PDF access. |
| `OPENROUTER_API_KEY` | Existing server-only key. Keep the same account ledger and quota settings. |
| `TAVILY_API_KEY` and academic-source credentials | Existing values if those optional integrations are used. |
| `VITE_API_BASE_URL` | Empty for same-origin API routing. Set before building. |
| `CITEWISE_DOMAIN` | Hostname in Caddy's service environment. Point DNS to the VM and permit inbound ports 80 and 443. |

### Authentication and uploads

Set the optional `AUTH_RATE_*` variables in the backend service environment. Defaults use a 60-second fixed window with 60 password login requests per client network and 10 per account within that network. Registration allows 15 requests per network, Google sign-in allows 60, and demo workspace creation allows 6. The full variable names are listed below.

| Variable | Default |
| --- | ---: |
| `AUTH_RATE_WINDOW_SECONDS` | 60 |
| `AUTH_RATE_LOGIN_NETWORK` | 60 |
| `AUTH_RATE_LOGIN_ACCOUNT_NETWORK` | 10 |
| `AUTH_RATE_SIGNUP_NETWORK` | 15 |
| `AUTH_RATE_GOOGLE_NETWORK` | 60 |
| `AUTH_RATE_DEMO_NETWORK` | 6 |
| `AUTH_RATE_CONCURRENT` | 4 |

The concurrency setting applies per process, to password hashing and Google separately. IPv4 is grouped by address and IPv6 by /64. Counters are shared across processes in MongoDB and expire through the `auth_rate_buckets.expires_at` TTL index. Ensure the backend database role can create that index before rollout. Failed counter access returns 503. Exceeded quotas return 429 with `Retry-After`.

Use the supplied direct-to-Caddy topology. Caddy replaces the incoming forwarded client address and Uvicorn trusts only the loopback proxy. If a CDN or load balancer sits in front of Caddy, independently validate and configure its trusted ranges before rollout. Without that configuration, users behind that proxy share its network bucket. Keep the backend port private.

The file limit stays at 25 MiB by default. The API also limits the entire request to the configured `MAX_PDF_SIZE_MB` plus 1 MiB for multipart framing. Caddy's `CITEWISE_UPLOAD_REQUEST_MAX` is expressed in integer bytes and defaults to 27,262,976 (26 MiB). When lowering the file limit, set Caddy's value to `(MAX_PDF_SIZE_MB + 1) × 1,048,576`. Other API request bodies use their existing rules. Validate the Caddyfile on the target binary and smoke-test HTTP 413 before changing the service.

## Commands after approval

Prepare the service user and storage on the VM. Restore the existing storage before starting the service if the demo needs existing papers.

```bash
getent passwd citewise || sudo useradd --system --home-dir /var/lib/citewise --shell /usr/sbin/nologin citewise
sudo install -d -m 0750 -o citewise -g citewise /var/lib/citewise
sudo install -d -m 0750 /etc/citewise
sudo touch /etc/citewise/backend.env
sudo chmod 0600 /etc/citewise/backend.env
sudoedit /etc/citewise/backend.env
```

Run `sudo systemctl edit caddy` and add this drop-in with the real hostname.

```ini
[Service]
Environment=CITEWISE_DOMAIN=citewise.example.com
```

```bash
cd /opt/citewise/backend
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt

cd /opt/citewise/frontend
npm ci
VITE_API_BASE_URL= VITE_GOOGLE_CLIENT_ID='<public-web-client-id>' npm run build

cd /opt/citewise
sudo install -m 0644 deploy/citewise.service /etc/systemd/system/citewise.service
sudo install -m 0644 deploy/Caddyfile /etc/caddy/Caddyfile
sudo systemctl daemon-reload
sudo systemctl enable citewise
sudo systemctl restart citewise
curl --fail --silent http://127.0.0.1:8000/health
sudo env CITEWISE_DOMAIN='<public-hostname>' caddy validate --config /etc/caddy/Caddyfile
sudo systemctl enable caddy
sudo systemctl restart caddy
curl --fail --silent 'https://<public-hostname>/health'
```

Caddyfile-only edits can be applied with `sudo systemctl reload caddy`. Keep the previous release and Caddyfile for rollback. Check Google sign-in, PDF upload, and passage search on the public origin. The Research composer switches to passage search while an answer cooldown is active. An answer requires a legitimately available local reservation and an eligible upstream provider.

## Observability

The production template defaults to one JSON object per journal line with
`LOG_FORMAT=json`, `LOG_COLOR=false`, and `LOG_LEVEL=INFO`. Keep
`--no-access-log` on the live command so Uvicorn's reloader or server cannot
duplicate the application's HTTP completion events. The response
`X-Request-ID` ties browser API failures to server events. Client-side diagnostics
are available in the browser console. Server events cover process startup, HTTP
status and duration, PDF processing, research stages, and provider attempts.

`/health` is a process liveness check. `/ready` checks the existing MongoDB
connection and returns a generic failure status. Both endpoints can be checked
without calling an AI provider.

Run these commands from the reviewed application checkout on the VM with an
authorized administrator account.

```bash
sudo systemctl status citewise
sudo journalctl -u citewise -n 100 -o cat --no-pager
sudo journalctl -u citewise -f -o cat
sudo journalctl -u citewise --since '1 hour ago' -o cat --no-pager | jq -R 'fromjson? | select(.level == "WARNING" or .level == "ERROR")'
sudo journalctl -u citewise --since '1 hour ago' -o cat --no-pager | jq -R --arg id '<request-id>' 'fromjson? | select(.request_id == $id)'
sudo journalctl -u citewise --since '1 hour ago' -o cat --no-pager | python3 deploy/journald/summarize.py
```

The journal drop-in sets persistent storage with a system-wide 500 MB cap and
a 14-day maximum retention period. Review the VM's existing journal settings
before copying `deploy/journald/50-citewise.conf` into
`/etc/systemd/journald.conf.d/` and applying it with
`sudo systemctl restart systemd-journald`. Keep journal read access limited to
authorized administrators.

Before rollout, retain the deployed release, frontend assets, systemd unit, and
Caddy configuration. Compare against the deployed source and stage just the
observability changes. Add the `/ready` proxy to the existing Caddy site and
disable Uvicorn's raw access log with `--no-access-log` in the existing service
unit. Apply the three logging settings in the existing backend environment
file. Keep a restricted backup of the previous environment file and any
journald drop-in. Compare the installed unit and site before applying the
change. Keep existing hostname, credential, and storage configuration in place.
Verify both health endpoints and inspect a correlated request in the journal.
For rollback, restore the previous release and service configuration, reload
systemd and Caddy as needed, then verify `/health`. Restore the previous
backend environment and journal drop-in if they changed during rollout.
An HTTP check and review of correlated startup and request events can be
performed without consuming inference quota.

### Release gate for research routing

1. Run the backend and frontend suites and build the frontend in the reviewed
   checkout. Repeat the public-PDF fixture with mocked transport and an
   isolated loopback ledger.
2. Reuse the saved ERNIE response for the public PLOS ONE fixture and retrieve
   the original supporting passage from page 14. The claim is “Each simulation
   collected 5,000 published findings.” Keep the PDF hash and source identifier
   checks. Preparing these inputs requires no model dispatch.
3. With explicit approval, run one live claim verification using
   `inclusionai/ling-3.2-flash:free` with fallback disabled and a fresh
   isolated loopback ledger. Keep the existing privacy filters and zero-price
   ceiling. The single-dispatch cap applies across all attempts. Report the
   provider status, finish reason, usage, latency, and reservation outcome.
   Require a completed schema-valid response, a supported claim, and a
   supporting quote that matches the retrieved passage and original PDF
   page. Stop on failure or success. Any new live attempt requires approval.
4. Before requesting deployment approval, confirm a restorable backup for
   the Atlas data and PDF/index storage. Compare the production model IDs,
   privacy filters and quota overrides using redacted configuration. Record
   the running revision and retain its frontend assets, restricted
   environment backup, systemd unit, and proxy configuration.
5. After live verification passes and deployment is separately approved,
   deploy the reviewed revision on the existing Vultr instance. Keep the
   existing storage, credentials, Atlas ledger, and HTTPS configuration.
   Check `/health` and `/ready` locally and through Caddy, then check frontend
   API connectivity and correlated logs. Run one separately approved
   end-to-end smoke test. If a release check fails, restore the prior
   revision, assets and configuration, restart the service, and repeat the
   health and connectivity checks.

### Recommendation rollout checks

Use a reviewed frontend and backend release together. Take a restorable
backup and record the previous release and proxy configuration. Recommendation
caching is in memory and requires no database migration. After separate
deployment approval, check `/health` and `/ready`, then use a signed-in test
account with two authorized papers. Confirm a text-rich paper shows specific
suggestions with page references and a sparse paper displays an evidence
message. Confirm page selection, follow-ups, and refreshes make zero automatic
OpenRouter calls. On a repeated request, check the cache outcome and the
`X-Request-ID` and `X-Recommendation-Operation-ID` headers against
`recommendation_summary` in the journal. A positive stored chunk count
with no matching index entries is an index issue. Confirm recommendation
recovery is tagged `original_pdf` and links to real pages without rebuilding
the index or calling a model. Search and question answering still rely on
the searchable index. Review the existing indexing procedure for that paper
before any reprocessing. Roll back both application releases if the
recommendation or research smoke checks regress.

Each OpenRouter call has a CiteWise request ID and an operation ID. Attempts in
one operation share that ID. An `openrouter_outcome` event carries the OpenRouter
generation ID when available, along with the finish reason, token usage,
upstream provider, and schema outcome. A `research_summary` event uses stage
and attempt events to report what ran, including steps that never started.
A schema-valid provider response is distinct from the application's final
citation and verification result.

```bash
sudo journalctl -u citewise --since '1 hour ago' -o cat --no-pager \
  | jq -R --arg id '<operation-id>' 'fromjson? | select(.operation_id == $id)'
```

Stage and verify logging as its own release. Keep the previous release and
environment file available for rollback. Review any model, token policy, retry,
or fallback changes separately, with mocked coverage and an explicitly approved
run against public fixture papers before enabling revised routes in production.

### Controlled routing check after approval

Before rollout, verify the existing Vultr backup and record the previous
release, unit, environment and Caddy configuration. Confirm the production
route overrides, privacy settings and remaining shared budget using read-only
checks. Leave all database and storage paths in place.

On an explicitly approved live run, use an existing test account and the
public Neves et al. 2022 PLOS ONE article (`10.1371/journal.pone.0277935`).
Check one simple question about what the simulations varied, one complex
question comparing the continuous model with the cited Ioannidis model, and
one set of starter suggestions. Use the public Ioannidis article and correction
for the external-source check. Compare cited page numbers and quotes to the
originals and verify PDF and external evidence labels. Record each model,
provider, attempts, finish reason, duration, quota usage and incurred cost.
Keep failure injection, quota exhaustion, and timeout testing in mocks.
