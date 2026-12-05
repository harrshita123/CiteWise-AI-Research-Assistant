"""Single-worker admission shared by the two Ollama inference adapters."""

from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from time import monotonic


class OllamaBusy(RuntimeError):
    pass


class OllamaPilotDenied(RuntimeError):
    pass


ollama_pilot_admin = ContextVar("ollama_pilot_admin", default=False)


class OllamaAdmission:
    def __init__(self, minute_requests, *, admin_only=False):
        self.minute_requests = minute_requests
        self.admin_only = admin_only
        self._active = Lock()
        self._starts = deque()

    def check_access(self):
        if self.admin_only and not ollama_pilot_admin.get():
            raise OllamaPilotDenied

    @contextmanager
    def dispatch(self):
        self.check_access()
        if not self._active.acquire(blocking=False):
            raise OllamaBusy
        try:
            now = monotonic()
            while self._starts and self._starts[0] <= now - 60:
                self._starts.popleft()
            if len(self._starts) >= self.minute_requests:
                raise OllamaBusy
            self._starts.append(now)
            yield
        finally:
            self._active.release()
