"""Cached reachability check for a loopback Ollama server.

A reverse SSH tunnel can keep its port open while nothing answers behind it, so an open port says nothing about the
model. The check reads Ollama's model list (``GET /api/tags``): it never starts an inference, it is bounded by short
connect and read timeouts, and its result is cached briefly so that page loads and dispatches share one request.
A failure is cached for less time than a success, so a restored connection is noticed within seconds.
"""
import json
from threading import Lock
from time import monotonic

import requests

READY, UNAVAILABLE, MODEL_MISSING = "ready", "unavailable", "model_missing"
MAX_TAGS_BYTES = 512 * 1024


class OllamaUnavailable(requests.ConnectionError):
    """Raised before a dispatch when the last check found the server or model unavailable.

    It subclasses ``requests.ConnectionError`` so every caller handles it exactly like a failed connection.
    """

    def __init__(self, state):
        super().__init__(f"local model {state}")
        self.state = state


class OllamaHealth:
    def __init__(self, base_url, *, connect_timeout=2.0, read_timeout=3.0, ready_ttl=15.0, failure_ttl=5.0,
                 clock=monotonic, session_factory=requests.Session):
        self.base_url = base_url.rstrip("/")
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout
        self.ready_ttl = ready_ttl
        self.failure_ttl = failure_ttl
        self._clock = clock
        self._session_factory = session_factory
        self._lock = Lock()
        self._models = None  # installed model names from the last successful check; None if it failed
        self._expires = float("-inf")

    def _probe(self):
        try:
            with self._session_factory() as session:
                session.trust_env = False
                with session.get(f"{self.base_url}/api/tags", stream=True, allow_redirects=False,
                                 timeout=(self.connect_timeout, self.read_timeout)) as response:
                    if response.status_code != 200:
                        return None
                    data = bytearray()
                    for chunk in response.iter_content(16_384):
                        data.extend(chunk)
                        if len(data) > MAX_TAGS_BYTES:
                            return None
            models = json.loads(data).get("models")
        except (requests.RequestException, ValueError, AttributeError):
            return None
        if not isinstance(models, list):
            return None
        return frozenset(row["name"] for row in models if isinstance(row, dict) and isinstance(row.get("name"), str))

    def state(self, model):
        """``ready``, ``model_missing`` or ``unavailable``; at most one bounded request per cache period."""
        with self._lock:  # concurrent callers share one probe instead of starting their own
            if self._clock() >= self._expires:
                self._models = self._probe()
                self._expires = self._clock() + (self.ready_ttl if self._models is not None else self.failure_ttl)
            models = self._models
        if models is None:
            return UNAVAILABLE
        return READY if model in models else MODEL_MISSING

    def require(self, model):
        state = self.state(model)
        if state != READY:
            raise OllamaUnavailable(state)

    def invalidate(self):
        """Forget the last result, for example after a dispatch lost its connection."""
        with self._lock:
            self._expires = float("-inf")


_shared = {}
_shared_lock = Lock()


def ollama_health(base_url):
    """One check per server, shared by the Research Q&A and Studio adapters that use it."""
    key = base_url.rstrip("/")
    with _shared_lock:
        return _shared.setdefault(key, OllamaHealth(key))
