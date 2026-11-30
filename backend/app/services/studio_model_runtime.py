"""Use the same provider admission ledger for immediate Studio actions and jobs."""
from datetime import timedelta
from time import monotonic

from anyio import from_thread

from ..repositories.gemini_budget import GeminiAdmissionError
from ..repositories.orchestra_runs import now
from ..telemetry import event
from .studio_writing import WritingProviderError


class StudioModelRuntime:
    def __init__(self, transport, ledger):
        self.transport, self.ledger = transport, ledger

    def scoped(self, operation):
        return AccountedStudioTransport(self.transport, self.ledger, operation)


class AccountedStudioTransport:
    def __init__(self, transport, ledger, operation):
        self.transport, self.ledger, self.operation = transport, ledger, operation
        self.model = transport.model
        self.name = transport.name
        self.compact_context = transport.compact_context
        self.cache_version = transport.budget_version
        self.dispatches = 0

    def generate_content(self, model, payload):
        if model != self.model:
            raise WritingProviderError("provider_model_unavailable")
        attempt, usage, cooldown, dispatched = None, {}, None, False
        timings = {}
        started, outcome, reason = monotonic(), "failed", None
        try:
            wire, incoming, outgoing = self.transport.prepare(payload)
            if self.ledger is not None:
                attempt = from_thread.run(self.ledger.admit, model, incoming, outgoing)
            response = self.transport.generate_prepared(wire)
            dispatched = True
            if self.name == "Ollama":
                timings = response.get("ollamaTimings") or {}
            source = response["usageMetadata"]
            usage = {"input_tokens": source.get("promptTokenCount"), "output_tokens": source.get("candidatesTokenCount"),
                     "reasoning_tokens": source.get("thoughtsTokenCount"), "total_tokens": source.get("totalTokenCount"),
                     "http_status": 200}
            outcome = "received"
            return response
        except GeminiAdmissionError as exc:
            reason = exc.category
            raise WritingProviderError(exc.category) from None
        except WritingProviderError as exc:
            reason = exc.category
            raise
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            dispatched = bool(getattr(exc, "dispatched", False))
            usage = {"http_status": status}
            if status in {429, 502, 503}:
                cooldown = now() + timedelta(seconds=max(getattr(exc, "retry_after", None) or 0, 60))
            category = {429: "provider_rate_limited", 502: "provider_busy", 503: "provider_busy"}.get(status)
            reason = category or getattr(exc, "category", "provider_transport_error")
            raise WritingProviderError(reason) from None
        finally:
            self.dispatches += int(dispatched)
            if attempt:
                async def settle():
                    await self.ledger.settle(attempt, model, usage, cooldown, dispatched=dispatched)
                try:
                    from_thread.run(settle)
                except Exception:
                    raise WritingProviderError("provider_accounting_unavailable") from None
            event("studio_provider_attempt", operation_id=self.operation, provider=self.name, model=model,
                  dispatch_count=int(dispatched), outcome=outcome, reason=reason,
                  duration_ms=round((monotonic() - started) * 1000, 2), **usage, **timings)


class StudioSemanticVerifier:
    def __init__(self, accounted):
        self.accounted = accounted
        self.name = accounted.name
        self.strict_errors = accounted.name == "Ollama"

    def assess(self, claims, evidence):
        from ..providers.answers import ClaimAssessment, ClaimQuote
        from .orchestra_agents import OrchestraAgents

        needed = {claim.id: set(claim.cited_ids) for claim in claims}
        ids = set().union(*needed.values())
        result = OrchestraAgents(self.accounted).run("verify", {
            "claims": [{"claim_id": claim.id, "text": claim.text, "passages": sorted(needed[claim.id])} for claim in claims],
            "passages": [{"id": item.id, "text": item.text[:720] if self.name == "Ollama" else item.text[:550]}
                         for item in evidence if item.id in ids],
        }, self.accounted.operation)
        rows = []
        seen = set()
        for row in result["reviews"]:
            claim = row["claim_id"]
            if claim not in needed or claim in seen:
                raise WritingProviderError("unknown_or_duplicate_claim")
            seen.add(claim)
            support = [ClaimQuote(row["source_id"], row["quote"])] if row["source_id"] in needed[claim] and row["quote"] else []
            opposing = [ClaimQuote(row["opposing_source_id"], row["opposing_quote"])] if row["opposing_source_id"] in ids and row["opposing_quote"] else []
            rows.append(ClaimAssessment(claim, row["status"], support, opposing))
        return rows
