# Hosted DeepSeek configuration

Hosted inference is **disabled by default** and is a paid service. Enable it only after the owner approves it and
after a data-handling review (uploaded paper passages are sent to the provider). Ollama and OpenRouter support remain;
nothing falls back automatically to another paid provider.

Models confirmed on DeepSeek's official documentation on 3 December 2026
([pricing](https://api-docs.deepseek.com/quick_start/pricing),
[chat completions](https://api-docs.deepseek.com/api/create-chat-completion)): `deepseek-flash`
(DeepSeek-V4.1-Flash-1017) and `deepseek-v4-pro` (DeepSeek-V4-Pro-0813). Both support JSON output and thinking mode;
thinking is on by default at the provider, and CiteWise sends `thinking: disabled` unless a route sets
`"thinking": true`. Legacy names (`deepseek-v4-flash`) are retired. Re-check models and prices immediately before
enabling; prices are configuration, not code.

## Variables (backend service environment or `backend/.env`; never `VITE_*`)

| Variable | Value |
| --- | --- |
| `CITEWISE_HOSTED_DEEPSEEK_ENABLED` | `true` to enable; anything else keeps it off |
| `CITEWISE_HOSTED_DEEPSEEK_DATA_APPROVED` | `true` after the data-handling review; startup refuses otherwise |
| `DEEPSEEK_API_KEY` | Backend secret. Never logged, never returned by an API |
| `DEEPSEEK_BILLING_ACCOUNT` | Stable ledger namespace shared by every process using this billing account |
| `DEEPSEEK_LIMITS_JSON` | Integer USD micros and counts: `daily_micros`, `monthly_micros`, `qa_daily_micros`, `studio_daily_micros`, `concurrency`, `minute_requests`, `minute_tokens` |
| `DEEPSEEK_PRICES_JSON` | Per model, USD micros per million tokens: `input_micros_per_million`, `output_micros_per_million`, `cached_input_micros_per_million`. Use peak rates (reservations are worst case) |
| `CITEWISE_HOSTED_AI_ROUTES_JSON` | One object per role: `provider` (`deepseek`), `model`, `max_input_tokens`, `max_output_tokens`, `timeout` (seconds), optional `thinking` |
| `RESEARCH_QA_PROVIDER` | `openrouter` when any Q&A role is hosted (startup rejects `ollama` with hosted Q&A roles) |
| `OPENROUTER_REQUIRE_ZDR` | must be `false` for hosted Q&A roles (adapter refuses otherwise); only after the privacy review |
| `OPENROUTER_RESEARCH_DISPATCH_LIMIT` | per-question model call cap, applies to hosted Q&A too |

Startup with hosting enabled fails closed on: invalid JSON or roles, a model without a price, unapproved data handling,
local Q&A combined with hosted Q&A roles, a database without multi-document transactions (Atlas or a replica set is
required), or failed ledger index creation. Startup dispatches no completion; it settles expired reservations and
then repeats that every 5 minutes (no redispatch, no refund for uncertain attempts).

## Roles

Research Q&A and Research Studio are configured independently: a lane uses hosted inference only for the roles
listed. An unlisted Q&A role keeps its OpenRouter route; an unlisted Studio role keeps the configured legacy Studio
transport, and with no legacy transport the task is refused before any dispatch.

| Role | Used for |
| --- | --- |
| `qa` | simple PDF questions |
| `numerical` | questions asking for a count, amount, rate or statistic (optional; else `qa`/`complex_synthesis`) |
| `complex_synthesis` | other PDF questions |
| `multi_paper` | questions across 2 to 4 papers (optional; else `complex_synthesis`) |
| `external_evidence` | answers that use external sources (optional; else `complex_synthesis`) |
| `evidence_assessment` | evidence sufficiency assessment and reassessment |
| `claim_verification` | Q&A claim verification |
| `recommendations` | suggested questions |
| `manuscript_planning` | Studio outline, purpose check, literature matrix, assistant, figure plan |
| `manuscript_generation` | Studio section and literature drafting (new or regenerated text) |
| `manuscript_refinement` | Studio improve, expand and correct actions, and revision of unsupported statements |
| `manuscript_verification` | Studio claim verification and manuscript review |

## Example profile (peak prices of 3 December 2026)

```dotenv
CITEWISE_HOSTED_DEEPSEEK_ENABLED=true
CITEWISE_HOSTED_DEEPSEEK_DATA_APPROVED=true
DEEPSEEK_API_KEY=<backend secret>
DEEPSEEK_BILLING_ACCOUNT=<stable id of the approved billing account>
DEEPSEEK_LIMITS_JSON={"daily_micros":250000,"monthly_micros":250000,"qa_daily_micros":100000,"studio_daily_micros":150000,"concurrency":1,"minute_requests":2,"minute_tokens":56000}
DEEPSEEK_PRICES_JSON={"deepseek-flash":{"input_micros_per_million":300000,"output_micros_per_million":1200000,"cached_input_micros_per_million":6000},"deepseek-v4-pro":{"input_micros_per_million":1320000,"output_micros_per_million":3960000,"cached_input_micros_per_million":44000}}
CITEWISE_HOSTED_AI_ROUTES_JSON={"qa":{"provider":"deepseek","model":"deepseek-flash","max_input_tokens":16000,"max_output_tokens":512,"timeout":25},"numerical":{"provider":"deepseek","model":"deepseek-flash","max_input_tokens":16000,"max_output_tokens":512,"timeout":25},"complex_synthesis":{"provider":"deepseek","model":"deepseek-flash","max_input_tokens":20000,"max_output_tokens":1024,"timeout":45},"multi_paper":{"provider":"deepseek","model":"deepseek-flash","max_input_tokens":20000,"max_output_tokens":1024,"timeout":45},"external_evidence":{"provider":"deepseek","model":"deepseek-flash","max_input_tokens":20000,"max_output_tokens":1024,"timeout":45},"evidence_assessment":{"provider":"deepseek","model":"deepseek-flash","max_input_tokens":20000,"max_output_tokens":1024,"timeout":40},"claim_verification":{"provider":"deepseek","model":"deepseek-flash","max_input_tokens":20000,"max_output_tokens":1024,"timeout":45},"recommendations":{"provider":"deepseek","model":"deepseek-flash","max_input_tokens":16000,"max_output_tokens":512,"timeout":25},"manuscript_generation":{"provider":"deepseek","model":"deepseek-v4-pro","max_input_tokens":24000,"max_output_tokens":1536,"timeout":60},"manuscript_refinement":{"provider":"deepseek","model":"deepseek-v4-pro","max_input_tokens":24000,"max_output_tokens":1536,"timeout":60},"manuscript_verification":{"provider":"deepseek","model":"deepseek-flash","max_input_tokens":20000,"max_output_tokens":1024,"timeout":45}}
RESEARCH_QA_PROVIDER=openrouter
OPENROUTER_REQUIRE_ZDR=false
OPENROUTER_RERANK_ENABLED=false
OPENROUTER_VISION_ENABLED=false
STUDIO_OLLAMA_ENABLED=false
STUDIO_GROQ_ENABLED=false
STUDIO_GEMINI_ENABLED=false
```

For the first trial leave `manuscript_planning` out (use an author-approved outline) and keep external search on the
saved fixture or off. Studio-only: omit the Q&A roles and keep the existing Q&A settings. Q&A-only: omit the
`manuscript_*` roles and keep the Studio flags.

## Spending controls (all enforced before any request is sent)

- Atomic MongoDB transaction per admission: daily, monthly and per-lane (Q&A vs Studio) budgets reserved at the
  worst-case price of the route's token limits; actual cost settles from provider usage; missing usage keeps the full
  reserve; a reported overage freezes admission.
- Per-minute request and token limits, account-wide concurrency, provider cooldown after 401/402/403/429/5xx.
- Duplicate guard (same user, lane, scope and body in flight) and operation guard: a Studio dispatch id is
  run:cursor:retry_count:role:subcall, so a worker restart can never bill the same operation twice; an author-approved
  retry is a new operation. Per-question Q&A cap and per-run Studio request/token fences still apply.
- Usage is recorded per user (hashed) and per lane in `hosted_usage_attempts`.

## Bounded trial (not run; needs approval and configuration)

`backend/benchmarks/hosted_trial/plan.json` and `run_trial.py`: 7 cases, at most 16 dispatches, USD 0.25, concurrency 1.

| Case | Ceiling | Check |
| --- | ---: | --- |
| Simple PDF question (PLOS walking trial, follow-up length) | 2 | direct answer, exact passage, page |
| Numerical (minutes per week, nurse vs control) | 3 | value, unit, cohort, page |
| Multi-paper (PLOS trial vs daily-steps study) | 2 | separate attribution, no pooled figure |
| External evidence (Ioannidis reply, saved 2007 excerpts) | 3 | PDF and external sections separate, DOI citation |
| Unsupported (sleep duration, steps study) | 2 | abstention, no invented citation |
| One Studio section | 2 | one draft, one verification batch, saved version reloads |
| Refine that section (improve) | 2 | one refinement, one verification batch, verified statements kept |

Worst-case reservations at peak prices: 12 Flash Q&A calls at 20,000/1,024 tokens (86,748 micros) plus two Pro
Studio calls at 24,000/1,536 (75,526) plus two Flash verifications (14,458) = **176,732 micros, about USD 0.18**,
inside the USD 0.25 daily cap. Off-peak prices are half. The runner refuses to start without
`CITEWISE_TRIAL_APPROVED=yes` and `--i-have-approval`, checks the ledger before each case and stops when a case needs
more than its ceiling. It records per case: models, dispatches, input, output, reasoning and cached tokens, latency,
status, answer, claims and cited pages, calculated and accounted micros; correctness and billed cost are filled in by
the reviewer from the output and the provider invoice.
