"""Single-worker admission shared by the two Ollama inference adapters."""

from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Condition
from time import monotonic


class OllamaBusy(RuntimeError):
    pass


class OllamaPilotDenied(RuntimeError):
    pass


ollama_pilot_admin = ContextVar("ollama_pilot_admin", default=False)
ollama_owner = ContextVar("ollama_owner", default=None)


class OllamaAdmission:
    def __init__(self, minute_requests, *, admin_only=False, owner_requests=0, queue_size=4, wait_seconds=12):
        self.minute_requests = minute_requests
        self.admin_only = admin_only
        self.owner_requests = owner_requests
        self.queue_size = queue_size
        self.wait_seconds = wait_seconds
        self._condition = Condition()
        self._active = None
        self._waiting = deque()
        self._starts = deque()

    def check_access(self):
        if self.admin_only and not ollama_pilot_admin.get():
            raise OllamaPilotDenied
        if self.owner_requests and ollama_owner.get() is None:
            raise OllamaPilotDenied

    def busy(self):
        """True while a generation holds the local model (other requests would wait or be refused)."""
        with self._condition:
            return self._active is not None

    @contextmanager
    def dispatch(self):
        self.check_access()
        owner = ollama_owner.get()
        ticket = object()
        with self._condition:
            if self._active is not None or self._waiting:
                if (not self.owner_requests or len(self._waiting) >= self.queue_size
                        or self._active == owner or any(entry[1] == owner for entry in self._waiting)):
                    raise OllamaBusy
                entry = (ticket, owner)
                self._waiting.append(entry)
                try:
                    if not self._condition.wait_for(
                        lambda: self._active is None and self._waiting[0] == entry, timeout=self.wait_seconds
                    ):
                        raise OllamaBusy
                finally:
                    self._waiting.remove(entry)
                    self._condition.notify_all()
            now = monotonic()
            while self._starts and self._starts[0][0] <= now - 60:
                self._starts.popleft()
            if (len(self._starts) >= self.minute_requests or self.owner_requests
                    and sum(account == owner for _, account in self._starts) >= self.owner_requests):
                raise OllamaBusy
            self._starts.append((now, owner))
            self._active = owner if owner is not None else ticket
        try:
            yield
        finally:
            with self._condition:
                self._active = None
                self._condition.notify_all()
