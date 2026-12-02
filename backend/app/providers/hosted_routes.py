"""Opt-in role routing over existing CiteWise prompt and transport contracts."""

from dataclasses import dataclass, replace
import json
from uuid import uuid4

from pydantic import SecretStr

from ..repositories.hosted_usage import HostedLimits, HostedPrice, HostedUsage
from ..telemetry import event, research_operation_id
from .answers import AnswerRateLimitError
from .hosted_deepseek import DeepSeekChat, DeepSeekError, DeepSeekRoute
from .openrouter_answers import (
    OpenRouterAnswerProvider, model_log_fields, model_runs, openrouter_cache_scope, research_dispatch_budget,
)

QA_ROLES = {
    "citewise_evidence_assessment": "evidence_assessment",
    "citewise_evidence_reassessment": "evidence_assessment",
    "citewise_claim_verification": "claim_verification",
    "citewise_question_recommendations": "recommendations",
}
STUDIO_ROLES = {
    "section": "manuscript_generation", "literature": "manuscript_generation",
    "refine": "manuscript_refinement", "revise": "manuscript_refinement",
    "verify": "manuscript_verification", "manuscript_review": "manuscript_verification",
}
ROLES = frozenset({
    "qa", "complex_synthesis", *QA_ROLES.values(), *STUDIO_ROLES.values(),
})


@dataclass(frozen=True)
class HostedConfiguration:
    account: str
    key: SecretStr
    limits: HostedLimits
    prices: dict[str, HostedPrice]
    routes: dict[str, DeepSeekRoute]

    @classmethod
    def from_environment(cls, env):
        if env.get("CITEWISE_HOSTED_DEEPSEEK_ENABLED") != "true":
            return None
        if env.get("CITEWISE_HOSTED_DEEPSEEK_DATA_APPROVED") != "true":
            raise ValueError("Hosted DeepSeek data handling requires explicit approval.")
        try:
            account = env["DEEPSEEK_BILLING_ACCOUNT"].strip()
            key = env["DEEPSEEK_API_KEY"].strip()
            limits = HostedLimits(**json.loads(env["DEEPSEEK_LIMITS_JSON"]))
            prices = {model: HostedPrice(**row) for model, row in json.loads(env["DEEPSEEK_PRICES_JSON"]).items()}
            configured = json.loads(env["CITEWISE_HOSTED_AI_ROUTES_JSON"])
            routes = {}
            for role, row in configured.items():
                provider = row["provider"]
                if role not in ROLES or provider != "deepseek":
                    raise ValueError
                routes[role] = DeepSeekRoute(**{field: value for field, value in row.items() if field != "provider"})
            if not account or not key or not routes or any(route.model not in prices for route in routes.values()):
                raise ValueError
        except (AttributeError, KeyError, TypeError, ValueError):
            raise ValueError("Invalid hosted DeepSeek backend configuration.") from None
        return cls(account, SecretStr(key), limits, prices, routes)

    def create_chat(self, database, *, http_client=None):
        ledger = HostedUsage(database, self.account, self.limits)
        ledger.ensure_indexes()
        return DeepSeekChat(self.key.get_secret_value(), ledger, self.prices, http_client=http_client)


class RoutedResearchProvider(OpenRouterAnswerProvider):
    """Use the existing research prompts, response parsing and validation for both providers."""

    def __init__(self, api_key, router, *, hosted, routes, **kwargs):
        super().__init__(api_key, router, **kwargs)
        if self.require_zdr and any(role in {"qa", "complex_synthesis", *QA_ROLES.values()} for role in routes):
            raise ValueError("Hosted DeepSeek routes cannot inherit OpenRouter zero-data-retention settings.")
        self.hosted, self.hosted_routes = hosted, dict(routes)

    def available(self):
        return super().available() or any(role in self.hosted_routes for role in {"qa", "complex_synthesis", *QA_ROLES.values()})

    def _complete(self, name, schema, system, user, *, allowed_sources=frozenset(), simple=False):
        generation = name in {"citewise_answer", "citewise_external_answer"}
        role = ("qa" if simple else "complex_synthesis") if generation else QA_ROLES.get(name)
        route = self.hosted_routes.get(role)
        if route is None:
            return super()._complete(name, schema, system, user, allowed_sources=allowed_sources, simple=simple)

        scope = openrouter_cache_scope.get()
        if not scope:
            raise DeepSeekError("provider_usage_scope_required")
        if generation and simple:
            system += "\nAnswer the single question directly in one short paragraph or less."
        budget = research_dispatch_budget.get()
        claimed = False

        def claim():
            nonlocal claimed
            if budget:
                budget.claim()
                claimed = True

        operation = research_operation_id() or uuid4().hex
        record = {"stage": name, "task_label": role, "operation_id": operation, "model_id": route.model,
                  "api_provider": "DeepSeek", "developer": "DeepSeek",
                  "upstream_provider": "DeepSeek", "max_tokens": route.max_output_tokens, "attempt": 1}
        dispatched = False
        try:
            result = self.hosted.complete(route, [{"role": "system", "content": system},
                                                {"role": "user", "content": user}],
                                          user=scope[0], scope=scope[1:], lane="qa", operation=f"{operation}:{name}",
                                          schema=schema, before_dispatch=claim)
            dispatched = True
            record.update(status=200, total_tokens=result.usage.total_tokens, finish_reason=result.finish,
                          logged_usage=_research_usage(result.usage))
            return result.value
        except DeepSeekError as exc:
            dispatched = exc.dispatched
            if claimed and not exc.dispatched:
                budget.release_before_dispatch()
            record.update(status=exc.status_code, error=exc.category, finish_reason=exc.finish,
                          total_tokens=exc.usage.total_tokens, cached=not exc.dispatched,
                          logged_usage=_research_usage(exc.usage))
            if exc.category in {"provider_rate_limited", "provider_rate_wait", "provider_cooldown",
                                "provider_budget_exhausted", "provider_request_in_progress"}:
                source = "hosted_budget_exhausted" if exc.category == "provider_budget_exhausted" else "hosted_deepseek"
                raise AnswerRateLimitError(str(exc.retry_after) if exc.retry_after is not None else None,
                                           limit_source=source) from None
            raise
        finally:
            if (runs := model_runs.get()) is not None:
                runs.append(record)
            event("hosted_research_outcome", **model_log_fields(record), dispatch_count=int(dispatched),
                  outcome=record.get("error") or ("success" if dispatched else "blocked"),
                  status=record.get("status"), finish_reason=record.get("finish_reason"),
                  upstream_provider="DeepSeek", **record.get("logged_usage", {}))

def _research_usage(usage):
    return {"prompt_tokens": usage.input_tokens, "completion_tokens": usage.output_tokens,
            "reasoning_tokens": usage.reasoning_tokens, "total_tokens": usage.total_tokens}


class HostedStudioTransport:
    """Per-owner, per-role transport for Studio's existing Gemini-shaped contract."""

    name = "DeepSeek"
    compact_context = False

    def __init__(self, hosted, route, *, user, project, operation):
        self.hosted, self.route = hosted, route
        self.user, self.project, self.operation = user, project, operation
        self.model = route.model
        self.budget_version = f"deepseek-json-v1:{route.model}:{route.thinking}:{route.max_input_tokens}:{route.max_output_tokens}"
        self.request_capacity = route.max_input_tokens + route.max_output_tokens

    def _request_args(self, payload):
        config = payload["generationConfig"]
        messages = [{"role": "system", "content": "".join(part["text"] for part in payload["systemInstruction"]["parts"])}]
        messages.extend({"role": "assistant" if row["role"] == "model" else row["role"],
                         "content": "".join(part["text"] for part in row["parts"])} for row in payload["contents"])
        limit = min(self.route.max_output_tokens, config["maxOutputTokens"])
        route = replace(self.route, max_output_tokens=limit)
        return messages, config["responseJsonSchema"], route

    def prepare(self, payload):
        messages, schema, route = self._request_args(payload)
        self.hosted.prepare(route, messages, schema=schema)
        return payload, route.max_input_tokens, route.max_output_tokens

    def generate_prepared(self, payload):
        messages, schema, route = self._request_args(payload)
        completion = self.hosted.complete(route, messages, user=self.user, lane="studio",
                                          scope=(self.project,), operation=self.operation, schema=schema)
        usage = completion.usage
        output = (usage.output_tokens - usage.reasoning_tokens
                  if usage.output_tokens is not None and usage.reasoning_tokens is not None
                  and usage.reasoning_tokens <= usage.output_tokens else usage.output_tokens)
        return {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": completion.content}]}}],
                "usageMetadata": {"promptTokenCount": usage.input_tokens, "candidatesTokenCount": output,
                                  "thoughtsTokenCount": usage.reasoning_tokens, "totalTokenCount": usage.total_tokens}}

    def generate_content(self, model, payload):
        if model != self.model:
            raise DeepSeekError("provider_model_unavailable")
        return self.generate_prepared(payload)


def studio_transport_for_role(hosted, routes, role, existing, *, user, project, operation):
    route = routes.get(STUDIO_ROLES.get(role))
    return HostedStudioTransport(hosted, route, user=user, project=project, operation=operation) if route else existing
