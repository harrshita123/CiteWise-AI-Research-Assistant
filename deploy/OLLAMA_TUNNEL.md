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
