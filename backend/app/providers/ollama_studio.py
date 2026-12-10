"""Loopback-only Ollama transport for the existing Studio structured calls."""
import json
from contextvars import ContextVar
import re
from contextlib import nullcontext
from ipaddress import ip_address
from threading import Lock
from time import monotonic
from urllib.parse import urlparse

import requests
from urllib3.exceptions import MaxRetryError, NewConnectionError

from .gemini_transport import MAX_REPLY_BYTES, structured_schema
from .ollama_health import READY, UNAVAILABLE, ollama_health
from .groq_studio import compact
from .ollama_admission import BACKGROUND, OllamaBusy, OllamaPilotDenied

MODEL = "deepseek-r1:8b"
ROOT = "http://127.0.0.1:11434"
_CACHE_VERSION = "ollama-studio-v5"


def ollama_url(value):
    parsed = urlparse(value)
    host = parsed.hostname
    try:
        local = host == "localhost" or bool(host and ip_address(host).is_loopback)
        port = parsed.port
    except ValueError:
        local = False
        port = None
    if (not local or parsed.scheme != "http" or not port or parsed.username or parsed.password
            or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
        raise ValueError("Ollama requires a loopback HTTP origin with an explicit port.")
    return value.rstrip("/")
# Measured on indexed academic passages with deepseek-r1:8b (Qwen3 tokenizer): 3.8-4.8 UTF-8 bytes
# per token for prose and ~3.9 for JSON passage payloads. Three bytes per token over-estimates
# safely; the actual prompt_eval_count is still recorded for every call.
BYTES_PER_TOKEN = 3.0
TEMPLATE_TOKENS = 64


def estimate_tokens(text):
    return int(len(text.encode()) / BYTES_PER_TOKEN) + TEMPLATE_TOKENS
_LEGACY_THINKING = re.compile(r"\A\s*<think>.*?</think>\s*", re.DOTALL)
_DEEPSEEK_MARKERS = ("<｜begin▁of▁sentence｜>", "<｜User｜>", "<｜Assistant｜>")


class OllamaStudioError(RuntimeError):
    def __init__(self, category, status_code=None, *, dispatched=False):
        super().__init__(category)
        self.category = category
        self.status_code = status_code
        self.dispatched = dispatched


studio_inference_started = ContextVar("studio_inference_started", default=None)


class OllamaRESTTransport:
    name = "Ollama"
    compact_context = True

    def __init__(self, context_tokens=8192, output_tokens=1100, timeout_seconds=150, *, think=False,
                 base_url=None, model=MODEL, admission=None):
        self.model = model
        self.base_url = ollama_url(base_url or ROOT)
        self.admission = admission
        self.context_tokens = context_tokens
        self.request_capacity = context_tokens
        self.output_tokens = output_tokens
        self.timeout = timeout_seconds
        self.think = think
        self.ready = False
        self.health = ollama_health(self.base_url)
        self.budget_version = _CACHE_VERSION
        self._raw_final = False
        self._generation = Lock()

    def _request(self, method, path, *, body=None, deadline):
        dispatched = path in {"api/chat", "api/generate"}
        try:
            with requests.Session() as session:
                session.trust_env = False
                with session.request(method, f"{self.base_url}/{path}", json=body, stream=True, allow_redirects=False,
                                     timeout=(3, max(0.1, deadline - monotonic()))) as response:
                    if response.status_code != 200:
                        raise OllamaStudioError("ollama_http_error", response.status_code, dispatched=dispatched)
                    data = bytearray()
                    for chunk in response.iter_content(16_384):
                        data.extend(chunk)
                        if len(data) > MAX_REPLY_BYTES:
                            raise OllamaStudioError("ollama_response_limit", 200, dispatched=dispatched)
                        if monotonic() > deadline:
                            raise OllamaStudioError("ollama_timeout", 200, dispatched=dispatched)
                    reply = json.loads(data)
                    if not isinstance(reply, dict):
                        raise ValueError()
                    return reply
        except requests.ConnectTimeout:
            raise OllamaStudioError("ollama_unreachable") from None
        except requests.Timeout:
            raise OllamaStudioError("ollama_timeout", dispatched=dispatched) from None
        except requests.ConnectionError as exc:
            cause = exc.args[0] if exc.args else None
            if isinstance(cause, MaxRetryError) and isinstance(cause.reason, NewConnectionError):
                raise OllamaStudioError("ollama_unreachable") from None
            category = "ollama_timeout" if "timed out" in str(exc).casefold() else "ollama_unreachable"
            raise OllamaStudioError(category, dispatched=dispatched) from None
        except (requests.RequestException, ValueError):
            raise OllamaStudioError("ollama_invalid_response", dispatched=dispatched) from None

    def preflight(self):
        self.ready = False
        result = self._request("GET", "api/tags", deadline=monotonic() + 5)
        models = result.get("models")
        entry = next((row for row in models if isinstance(row, dict) and row.get("name") == self.model), None) if isinstance(models, list) else None
        digest = entry.get("digest") if entry else None
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise OllamaStudioError("ollama_model_not_installed")
        if not self.think:
            info = self._request("POST", "api/show", body={"model": self.model}, deadline=monotonic() + 5)
            template = info.get("template", "")
            self._raw_final = isinstance(template, str) and all(marker in template for marker in _DEEPSEEK_MARKERS[1:])
        self.budget_version = f"{_CACHE_VERSION}:{digest}:{self.context_tokens}:{self.output_tokens}:{int(self.think)}:{int(self._raw_final)}"
        self.ready = True

    def prepare(self, payload):
        config = payload["generationConfig"]
        instruction = "".join(part["text"] for part in payload["systemInstruction"]["parts"])
        # Keep the task instructions and the common grounding rules. When an
        # upstream prompt is long, omit its bulk examples instead of evidence.
        if len(instruction) > 2800:
            instruction = instruction[:1600] + "\n" + instruction[-650:]
        data = json.loads(payload["contents"][0]["parts"][0]["text"])
        output = min(config["maxOutputTokens"], self.output_tokens)
        # A requested alternative (Refine & Polish "Another version") samples with a seed; everything else is deterministic.
        variant = data.pop("variant", 0) if isinstance(data, dict) else 0
        sampling = {"temperature": 0.7, "seed": int(variant)} if isinstance(variant, int) and variant > 0 else {"temperature": 0}
        body = {"model": self.model, "stream": False, "think": self.think, "keep_alive": "5m",
                "options": {"num_ctx": self.context_tokens, "num_predict": output, **sampling},
                "format": structured_schema(config["responseJsonSchema"])}
        system = instruction + "\nReturn only the JSON object required by the schema."
        prepared = compact(data)
        if isinstance(data.get("passages"), list):
            prepared = {**prepared, "passages": data["passages"][:8]}
        for key in ("written_sections", "prior_sections", "section_purpose", "paper_type"):
            if key in data:
                prepared[key] = data[key]
        if self._raw_final:
            # This installed template emits thinking even with think=false.
            # Close its empty thinking block and let Ollama constrain the final JSON.
            # Escape all untrusted markup before adding the three model delimiters.
            begin, question, answer = _DEEPSEEK_MARKERS
            safe_system = system.replace("<", "‹")
        # Drop the least useful context first. Continuity with earlier sections is kept longest
        # because losing it causes repetition across sections.
        for drop in (None, "citation_bank", "citation_library", "figure_context", "agent_outline", "outline",
                     "verified_literature", "trim_passages", "shorten_passages", "prior_sections", "written_sections"):
            if drop == "trim_passages" and isinstance(prepared.get("passages"), list):
                prepared["passages"] = prepared["passages"][:5]
            elif drop == "shorten_passages" and isinstance(prepared.get("passages"), list):
                prepared["passages"] = [{**row, "text": row["text"][:360].rsplit(" ", 1)[0]}
                                        if isinstance(row, dict) and isinstance(row.get("text"), str) and len(row["text"]) > 360
                                        else row for row in prepared["passages"]]
            elif drop is not None:
                prepared.pop(drop, None)
            user = json.dumps(prepared, ensure_ascii=False, separators=(",", ":"))
            if self._raw_final:
                safe_user = user.replace("<", r"\u003c")
                body.update(raw=True, prompt=f"{begin}{safe_system}{question}{safe_user}{answer}<think>\n\n</think>\n\n")
            else:
                body["messages"] = [{"role": "system", "content": system}, {"role": "user", "content": user}]
            # The schema constrains decoding outside the model context.
            prompt_text = body["prompt"] if self._raw_final else system + user
            incoming = estimate_tokens(prompt_text)
            if incoming + output <= self.context_tokens:
                return body, incoming, output
        raise OllamaStudioError("model_context_too_large")

    def busy(self):
        """True while another Studio generation (for example a manuscript run) holds the local model."""
        return self._generation.locked()

    def model_status(self):
        """``ready``, ``busy`` or ``unavailable``, without an inference call. Blocking: run it in a thread."""
        if not self.ready or self.health.state(self.model) != READY:
            return UNAVAILABLE
        return "busy" if self.busy() or (self.admission and self.admission.busy()) else READY

    def generate_prepared(self, body):
        if not self.ready:
            raise OllamaStudioError("ollama_preflight_required")
        deadline = monotonic() + self.timeout
        legacy_lock = not (self.admission and self.admission.owner_requests)
        if legacy_lock and not self._generation.acquire(timeout=self.timeout):
            raise OllamaStudioError("ollama_queue_timeout")
        try:
            if monotonic() >= deadline:
                raise OllamaStudioError("ollama_queue_timeout")
            if self.health.state(self.model) != READY:
                # Nothing was sent, so the run is deferred and resumes from its saved checkpoint.
                raise OllamaStudioError("ollama_unreachable")
            progress = studio_inference_started.get()
            if progress:
                progress("waiting_model")
            fair = bool(self.admission and getattr(self.admission, "fair", False))
            with (self.admission.dispatch(BACKGROUND, max_wait=None if fair else deadline - monotonic())
                  if self.admission else nullcontext()):
                if fair:
                    # The fair queue bounds the wait itself; the call keeps its full timeout once admitted.
                    deadline = monotonic() + self.timeout
                if progress:
                    progress("generating")
                reply = self._request("POST", "api/generate" if body.get("raw") else "api/chat", body=body, deadline=deadline)
        except OllamaBusy:
            raise OllamaStudioError("ollama_capacity") from None
        except OllamaStudioError as exc:
            if exc.category in {"ollama_unreachable", "ollama_timeout"}:
                self.health.invalidate()  # check the connection again before the next dispatch
            raise
        except OllamaPilotDenied:
            raise OllamaStudioError("ollama_pilot_admin_only") from None
        finally:
            if legacy_lock:
                self._generation.release()
        try:
            if reply["model"] != self.model or reply["done"] is not True:
                raise ValueError()
            content = reply["response"] if body.get("raw") else reply["message"]["content"]
            if not isinstance(content, str):
                raise ValueError()
            # The daemon's thinking field is never copied into the response,
            # cache, diagnostics or editor. Older templates can inline it.
            content = _LEGACY_THINKING.sub("", content, count=1).strip()
            raw_finish = reply["done_reason"]
            finish = {"stop": "STOP", "length": "MAX_TOKENS"}.get(raw_finish, "OTHER")
            if finish == "STOP" and not content:
                raise OllamaStudioError("ollama_empty_output", 200, dispatched=True)
            prompt, output = reply.get("prompt_eval_count"), reply.get("eval_count")
            usage = {"promptTokenCount": prompt, "candidatesTokenCount": output,
                     "totalTokenCount": prompt + output if type(prompt) is int and type(output) is int else None}
            timings = {
                name: round(value / 1_000_000, 2)
                for name, key in (("load_ms", "load_duration"), ("prefill_ms", "prompt_eval_duration"),
                                  ("decode_ms", "eval_duration"), ("daemon_ms", "total_duration"))
                if type(value := reply.get(key)) is int and value >= 0
            }
            # A component longer than the daemon's entire request is not a usable speed sample.
            if total := timings.get("daemon_ms"):
                timings = {name: value for name, value in timings.items() if value <= total}
            if timings.get("decode_ms") and type(output) is int and output >= 0:
                timings["decode_tokens_per_second"] = round(output * 1000 / timings["decode_ms"], 2)
            return {"candidates": [{"finishReason": finish, "content": {"parts": [{"text": content}]}}],
                    "usageMetadata": usage, "ollamaTimings": timings}
        except (KeyError, TypeError, ValueError):
            raise OllamaStudioError("ollama_invalid_response", 200, dispatched=True) from None

    def generate_content(self, model, payload):
        if model != self.model:
            raise OllamaStudioError("ollama_model_not_installed")
        body, _, _ = self.prepare(payload)
        return self.generate_prepared(body)
