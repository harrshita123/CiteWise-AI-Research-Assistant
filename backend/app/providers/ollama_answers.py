"""Local Ollama provider for Research Q&A (development and testing).

It reuses every Research Q&A prompt, JSON schema, evidence check and claim verification of the OpenRouter provider;
only the transport differs. Requests go to a loopback Ollama server's native chat API (so the context window can be
set per request), with thinking disabled and a JSON schema, and the reply is translated into the chat-completions
shape the shared parsing code reads. There are no fallback models, no paid routing fields and no shared request
budget: a failure is reported, never silently sent elsewhere.

Research Q&A model selection is independent of Research Studio: ``RESEARCH_QA_OLLAMA_MODEL`` may name a different
local model than ``STUDIO_OLLAMA_MODEL``.
"""
import json
import time
from ipaddress import ip_address
from urllib.parse import urlparse

import requests

from .answers import EvidenceAssessment
from .ollama_studio import _DEEPSEEK_MARKERS
from .openrouter_answers import OpenRouterAnswerProvider
from .openrouter_routing import ModelRoute, OutputLimits


def _loopback(url):
    host = urlparse(url).hostname or ""
    try:
        return host == "localhost" or ip_address(host).is_loopback
    except ValueError:
        return False


class LocalModelRouter:
    """Every Research Q&A stage on one local model, no alternatives. Output limits are bounded for the context window."""

    def __init__(self, model, timeout, context_tokens):
        out = OutputLimits(simple=min(1200, context_tokens // 6), research=min(1800, context_tokens // 4),
                           external=min(1800, context_tokens // 4), assessment=min(1800, context_tokens // 4),
                           verification=min(2048, context_tokens // 4), recommendations=min(800, context_tokens // 8))
        route = lambda role, tokens, structured=False: ModelRoute(role, model, tokens, timeout, structured_recovery=structured,
                                                                   max_attempts=1)
        self.generation = route("research_generation", out.research)
        self.external = route("external_answer_generation", out.external)
        self.simple_generation = route("research_generation", out.simple)
        self.simple_external = route("external_answer_generation", out.simple)
        self.evidence = route("evidence_assessment", out.assessment, True)
        self.reassessment = route("evidence_assessment", out.assessment, True)
        self.verifier = route("claim_verification", out.verification, True)
        self.suggestions = route("question_recommendation", out.recommendations, True)
        self.evaluation = route("evaluation_proposals", out.assessment, True)
        self.rerank = route("retrieval_reranking", 0)
        self.vision = route("visual_document_analysis", 0)

    def for_stage(self, stage, *, simple=False):
        return {
            "citewise_answer": self.simple_generation if simple else self.generation,
            "citewise_external_answer": self.simple_external if simple else self.external,
            "citewise_evidence_assessment": self.evidence,
            "citewise_evidence_reassessment": self.reassessment,
            "citewise_claim_verification": self.verifier,
            "citewise_question_recommendations": self.suggestions,
            "citewise_evaluation_proposals": self.evaluation,
            "citewise_visual_analysis": self.vision,
        }[stage]

    def reasoning_for(self, route, model):
        return None


class _TranslatedResponse:
    """A chat-completions-shaped view of an Ollama /api/chat reply."""

    def __init__(self, status_code, payload, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


class OllamaAnswerProvider(OpenRouterAnswerProvider):
    """Research Q&A over a local Ollama model, sharing the OpenRouter provider's prompts, schemas and checks."""

    API_PROVIDER = "Ollama (local)"

    def __init__(self, base_url, model, *, timeout=300, context_tokens=8192):
        if not _loopback(base_url):
            raise ValueError("The local Research Q&A provider only connects to a loopback Ollama server.")
        super().__init__("", LocalModelRouter(model, timeout, context_tokens), budget=None, require_zdr=False,
                         rerank_enabled=False, vision_enabled=False, research_dispatch_limit=8)
        self.ollama_url = base_url.rstrip("/")
        self.model = model
        self.context_tokens = context_tokens
        self.key_id = None
        self._raw_final = None  # decided once from the installed chat template

    def _uses_raw_final(self):
        """Same rule as the Studio transport: a DeepSeek-R1 template emits a thinking block even with think=false, so
        the prompt is sent raw with an empty, closed thinking block and only the final JSON is generated. Measured
        without this: 400 output tokens all went to thinking and the answer was empty."""
        if self._raw_final is None:
            try:
                template = requests.post(f"{self.ollama_url}/api/show", json={"model": self.model}, timeout=10).json().get("template", "")
            except (requests.RequestException, ValueError):
                template = ""
            self._raw_final = isinstance(template, str) and all(marker in template for marker in _DEEPSEEK_MARKERS[1:])
        return self._raw_final

    def available(self):
        return bool(self.model)

    def _routing_preferences(self, *, structured=False):
        return {}  # No paid routing, provider pools or price ceilings on a local server.

    def assess(self, question, evidence, *, recovery=False):
        """The shared assessment, with exact repeats of a quote removed. Measured: the local model repeated a quote
        verbatim, and the router rejects any assessment containing a duplicate even when the remaining quotes are exact.
        A repeated quote carries no information; every remaining quote is still validated by the router."""
        result = super().assess(question, evidence, recovery=recovery)
        seen, quotes = set(), []
        for quote in result.supporting_quotes or []:
            key = (quote.chunk_id, " ".join(quote.quote.split()).casefold())
            if key not in seen:
                seen.add(key)
                quotes.append(quote)
        ids = list(dict.fromkeys(quote.chunk_id for quote in quotes))
        return EvidenceAssessment(result.level, ids, result.missing_information, quotes)

    MAX_ITEMS = 8
    MAX_STRING = 2500

    @classmethod
    def _bounded(cls, schema):
        """The same schema with an upper bound on every array and string. Measured locally: an unbounded quote list ran
        to the 1,800-token output cap without closing the JSON. A bound the grammar enforces ends the reply instead."""
        if isinstance(schema, list):
            return [cls._bounded(item) for item in schema]
        if not isinstance(schema, dict):
            return schema
        bounded = {key: cls._bounded(value) for key, value in schema.items()}
        if bounded.get("type") == "array":
            bounded.setdefault("maxItems", cls.MAX_ITEMS)
        if bounded.get("type") == "string" and "enum" not in bounded:
            bounded.setdefault("maxLength", cls.MAX_STRING)
        return bounded

    @staticmethod
    def _prompt_schema(body):
        """The shared provider appends the JSON schema as the system prompt's last line for models without native
        structured output; hand that same schema to Ollama so the reply is constrained to it."""
        system = next((row.get("content") for row in body.get("messages", []) if row.get("role") == "system"), "")
        last = system.rsplit("\n", 1)[-1] if isinstance(system, str) else ""
        try:
            schema = json.loads(last)
        except ValueError:
            return None
        return schema if isinstance(schema, dict) and schema.get("type") == "object" else None

    def _send(self, endpoint, body, timeout, record):
        if endpoint != "chat/completions":
            return _TranslatedResponse(404, {"error": {"message": "Not available on the local provider."}})
        request = {"model": body["model"], "messages": body["messages"], "stream": False, "think": False,
                   "options": {"temperature": body.get("temperature", 0), "num_ctx": self.context_tokens,
                               "num_predict": body.get("max_tokens") or 1024}}
        schema = (body.get("response_format") or {}).get("json_schema", {}).get("schema") or self._prompt_schema(body)
        if schema:
            request["format"] = self._bounded(schema)  # grammar-constrained JSON output
        endpoint_path = "api/chat"
        if self._uses_raw_final():
            begin, user_marker, answer_marker = _DEEPSEEK_MARKERS
            system = "".join(row.get("content", "") for row in body["messages"] if row.get("role") == "system")
            user = "".join(row.get("content", "") if isinstance(row.get("content"), str) else json.dumps(row.get("content"))
                           for row in body["messages"] if row.get("role") == "user")
            # Untrusted text cannot open a chat delimiter.
            request = {key: value for key, value in request.items() if key not in {"messages", "think"}}
            request.update(raw=True, prompt=f"{begin}{system.replace('<', '‹')}{user_marker}{user.replace('<', '‹')}"
                                            f"{answer_marker}<think>\n\n</think>\n\n")
            endpoint_path = "api/generate"
        started = time.perf_counter()
        try:
            response = requests.post(f"{self.ollama_url}/{endpoint_path}", json=request, timeout=timeout, allow_redirects=False)
        except BaseException as exc:
            record["transport_ms"] = round((time.perf_counter() - started) * 1000, 2)
            self._finish_attempt(record, "transport_failed", error_type=type(exc).__name__)
            raise
        record["transport_ms"] = round((time.perf_counter() - started) * 1000, 2)
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if response.status_code != 200:
            record["error"] = "provider_server_error" if response.status_code >= 500 else "provider_rejected"
            self._finish_attempt(record, "http_failed" if response.status_code >= 500 else "provider_rejected",
                                 http_status=response.status_code)
            return _TranslatedResponse(response.status_code, {"error": {"message": str(payload.get("error", ""))[:200]}})
        prompt_tokens, output_tokens = payload.get("prompt_eval_count") or 0, payload.get("eval_count") or 0
        finish = "length" if payload.get("done_reason") == "length" else "stop"
        return _TranslatedResponse(200, {
            "id": f"ollama-{int(time.time() * 1000)}", "model": payload.get("model", body["model"]), "provider": "Ollama",
            "choices": [{"index": 0, "finish_reason": finish, "native_finish_reason": payload.get("done_reason"),
                         "message": {"role": "assistant", "content": payload["response"] if "response" in payload
                                     else (payload.get("message") or {}).get("content", "")}}],
            "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": output_tokens,
                      "total_tokens": prompt_tokens + output_tokens, "cost": 0}})
