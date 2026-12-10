# Production Ollama pilot

Use a single CiteWise API worker. The two Ollama adapters share one in-process inference slot and one rolling request limit. For the pilot, the application checks the authenticated account's current administrator role before inference. The Studio worker rechecks the job owner's role. Verify that each end of the tunnel binds only to loopback. Prompts can include excerpts from PDFs and manuscripts. Confirm that the destination and its operator are approved for that data before broadening access.

Set the following in an environment overlay for the restricted Studio pilot:

```dotenv
STUDIO_OLLAMA_ENABLED=true
STUDIO_OLLAMA_URL=http://127.0.0.1:11435
STUDIO_OLLAMA_MODEL=deepseek-r1:8b
OLLAMA_SHARED_MINUTE_REQUESTS=6
OLLAMA_PILOT_ADMIN_ONLY=true
CITEWISE_HOSTED_DEEPSEEK_ENABLED=false
STUDIO_GEMINI_ENABLED=false
STUDIO_GROQ_ENABLED=false
```

Add the following to that overlay only after the separate Q&A quality checks pass. These settings leave Studio on its own model and remove OpenRouter from active inference:

```dotenv
RESEARCH_QA_PROVIDER=ollama
RESEARCH_QA_OLLAMA_URL=http://127.0.0.1:11435
RESEARCH_QA_OLLAMA_MODEL=qwen3:4b-instruct
OPENROUTER_API_KEY=
OPENROUTER_RERANK_ENABLED=false
OPENROUTER_VISION_ENABLED=false
```

Keep the existing Tavily credential, database, PDF storage and service identity. Back up the effective service environment with root-only access and record the previous release path. Keep the original release and environment available together for rollback.

To allow signed-in accounts after the rollout checks, deploy the matching frontend and set `OLLAMA_PILOT_ADMIN_ONLY=false` and `OLLAMA_OWNER_MINUTE_REQUESTS=5` in the final environment overlay. Keep `OLLAMA_SHARED_MINUTE_REQUESTS=6` and one API worker. One inference is active at a time, with up to four queued for 12 seconds. The Studio worker schedules one model job per account, with up to 12 active and pending jobs across accounts. Restore the previous environment and artifacts together if a rollback is needed.

The Research and Studio interfaces disclose that the connected device processes relevant excerpts and project text. Keep both tunnel endpoints on loopback and keep the device under the approved operator's control. For Research Q&A, external search requires a separate choice and sends the current user-entered question to Tavily. Use public papers for smoke tests.

On a running service, a refused connection during a Studio stage defers the current step. The existing job checkpoint retains prior work. A post-dispatch timeout requires an author retry. If the tunnel is down during API startup, Studio reports the connection problem and repeats the metadata probe every 30 seconds until the connection returns. These probes do not run inference.

Before clearing the public access restriction, verify the homepage, authenticated feature routes, citations and claim verification with public test papers. Test an interrupted draft, check the model admission limit across both lanes, and verify that reopening saved work makes no inference requests.

## macOS forwarding supervisor

`ollama_tunnel.py` uses the logged-in user's existing SSH agent and pinned
host key. Run it as a per-user LaunchAgent with `RunAtLoad` and `KeepAlive`.
Its arguments are the existing trusted SSH destination and a lock file in
a private directory. Remove the previous manual forward before the agent
claims its port. The server command assumes the current authorized deploy
account can run the metadata probe as the CiteWise service user.

The server sends a heartbeat only after a bounded `GET /api/tags` through the
forwarded address succeeds. A missing heartbeat terminates that SSH client.
Reconnection uses a two-second delay, doubling up to sixty seconds. The lock
and SSH bind check prevent conflicting launches. Logs contain connection
events and durations. No model is dispatched by the monitor. This setup
requires the Mac to be awake, the user logged in and the key available in
the login SSH agent.

Refinement retries for pre-dispatch connection failures default to two
retries, with a 15-second interval. Pending model refinement jobs that do
not progress for 180 seconds fail safely. These limits can be adjusted
independently of generation timeouts with `STUDIO_REFINE_CONNECTION_RETRIES`,
`STUDIO_REFINE_CONNECTION_RETRY_SECONDS` and
`STUDIO_REFINE_QUEUE_TIMEOUT_SECONDS`.

Set `STUDIO_REFINE_OLLAMA_MODEL=qwen3:4b-instruct` to select the preinstalled
Qwen model independently of manuscript writing and Research Q&A. An empty
setting uses the Studio model. If an explicitly selected model fails
preflight, Refine & Polish reports it as unavailable and retries the
metadata check in the background. Confirm `refine_model` and
`refine_model_status` on the authenticated Studio capabilities endpoint
before dispatching live validation. Quick Grammar Check uses local rules;
Deep Grammar Check uses the selected refinement model.
