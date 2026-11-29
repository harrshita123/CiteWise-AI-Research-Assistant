# Groq for Research Studio

Groq is a temporary backend transport for the existing Studio and PaperOrchestra pipelines. It uses only `openai/gpt-oss-120b`. Existing OpenRouter Q&A has its own configuration. Gemini stays disabled during this trial.

Groq's catalog supports [strict structured output](https://console.groq.com/docs/structured-outputs) for the [selected model](https://console.groq.com/docs/model/openai/gpt-oss-120b). Confirm the limits for the organization that owns the API key in [Groq Console](https://console.groq.com/settings/limits). The public [rate limits table](https://console.groq.com/docs/rate-limits) lists 30 requests/minute, 1,000 requests/day, 8,000 tokens/minute and 200,000 tokens/day for the model. Organization-specific limits may differ. Use the lower of the displayed account cap and the public Free limits. Where Groq shows split input and output caps, enter the smallest applicable token allowance to retain a conservative combined bound.

## Validate one literature section

1. On the same machine as the backend, store the key as `STUDIO_GROQ_API_KEY` in `backend/.env` with file permissions limited to the owner. Enter the organization's actual caps as `STUDIO_GROQ_MINUTE_REQUESTS`, `STUDIO_GROQ_DAILY_REQUESTS`, `STUDIO_GROQ_MINUTE_TOKENS`, and `STUDIO_GROQ_DAILY_TOKENS`. After confirming the organization is Free, set `STUDIO_GROQ_FREE_CONFIRMED=true`. Keep `STUDIO_GROQ_ENABLED=false`, `STUDIO_GROQ_TRIAL_PASSED=false`, and `STUDIO_GEMINI_ENABLED=false`.
2. Save the public [Prefix-Tuning PDF](https://aclanthology.org/2021.acl-long.353.pdf) as `acl.pdf` and the public [LoRA PDF](https://arxiv.org/pdf/2106.09685) as `lora.pdf` in one local test directory. Use a standalone loopback MongoDB instance and the existing local MiniLM checkpoint.
3. Run the trial from `backend`. It starts no public server and makes one authenticated model-list request before any inference. The trial reserves at most two completion attempts in a fresh local database. It requests a short literature review, checks claims with a separate model call and the existing local quotation/locator rules, then exercises acceptance and persistence for the test project. It prints sanitized provider, model, status, request counts, usage, and returned request/token limits. It discards its isolated data when done. Remove `CITEWISE_RUN_GROQ_LIVE=1` and use the `groq_literature_review_journey` filter for the equivalent mocked test.

```sh
CITEWISE_STUDIO_TEST_MONGO_URI=mongodb://127.0.0.1:27129 \
CITEWISE_GROQ_TRIAL_PDFS=/path/to/public-pdfs \
CITEWISE_RUN_GROQ_LIVE=1 \
.venv/bin/python -m unittest discover -s tests -p test_studio_journey.py -k groq_live_literature_review -v
```

After confirming the factual quality and both source locators, set `STUDIO_GROQ_ORGANIZATION` to a stable non-secret organization identifier shared by Studio workers. Then set `STUDIO_GROQ_TRIAL_PASSED=true` and `STUDIO_GROQ_ENABLED=true` for the local application. Recheck status in the editor before testing a full manuscript.

## Behavior

- The Groq request adapter translates the existing structured Studio contract to Chat Completions. It enforces a named-model allowlist and strict schemas. Requests use no tools or paid-model fallbacks. The local shared ledger reserves input and completion capacity before dispatch, enforces rolling request and token caps, and records reported usage when available. Throttles pause all Studio workers using that organization. Durable jobs retry the failed stage within their request budget. Immediate endpoints report failure and can be retried explicitly.
- Reference-topic suggestions, planning and gap proposals retain the existing approved evidence and validation gates. The writing assistant reads project context and routes claims through the same semantic verifier and local checks. Manuscript and literature jobs reuse the existing stages, scoped cache, and review process.
- In **Manuscript tools → Draft**, **Extract literature matrix notes** accepts indexed quotations for methods, findings and limitations. Each note retains its PDF page or XML section. Saving the reviewed notes fills empty cells and preserves author notes.
- Free-tier limits may force a smaller model context. The adapter removes redundant material and bounds excerpts. When a safe request still exceeds the cap, the operation reports the limit. Existing deterministic figures, bibliography handling, and author-supplied original results stay local. A provider failure cannot submit a generic writing placeholder as a Groq draft.
