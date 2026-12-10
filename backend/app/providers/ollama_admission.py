"""Single-worker admission shared by the two Ollama inference adapters.

One generation runs at a time. Requests that find the model busy may wait in a bounded queue. With fair
scheduling enabled, a waiting interactive request (a research answer) is admitted at the next call boundary
ahead of background manuscript work, background work is still admitted after a bounded run of interactive
dispatches, and a person's own background job no longer blocks their interactive request. A running call is
never interrupted, and the shared and per-account start limits apply unchanged.
"""

from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Condition
from time import monotonic

from ..telemetry import event

INTERACTIVE = "interactive"
BACKGROUND = "background"


class OllamaBusy(RuntimeError):
    pass


class OllamaPilotDenied(RuntimeError):
    pass


ollama_pilot_admin = ContextVar("ollama_pilot_admin", default=False)
ollama_owner = ContextVar("ollama_owner", default=None)


class OllamaAdmission:
    def __init__(self, minute_requests, *, admin_only=False, owner_requests=0, queue_size=4, wait_seconds=12,
                 fair=False, interactive_wait_seconds=None, background_wait_seconds=None, interactive_streak=2,
                 interactive_grace_seconds=3.0, clock=monotonic):
        self.minute_requests = minute_requests
        self.admin_only = admin_only
        self.owner_requests = owner_requests
        self.queue_size = queue_size
        self.wait_seconds = wait_seconds
        self.fair = fair
        self.interactive_wait_seconds = interactive_wait_seconds or wait_seconds
        self.background_wait_seconds = background_wait_seconds or wait_seconds
        self.interactive_streak = max(1, interactive_streak)
        # A research answer makes several calls in a row; its next call may start within this grace period
        # before queued work, so one question is not split by a background call between its own stages.
        self.interactive_grace_seconds = interactive_grace_seconds
        self._reserved = None  # (owner, until) after an interactive call under fair scheduling
        self._clock = clock
        self._condition = Condition()
        self._active = None
        self._active_kind = None
        self._waiting = deque()
        self._starts = deque()
        self._streak = 0  # interactive dispatches admitted in a row while background work waited

    def check_access(self):
        if self.admin_only and not ollama_pilot_admin.get():
            raise OllamaPilotDenied
        if self.owner_requests and ollama_owner.get() is None:
            raise OllamaPilotDenied

    def busy(self):
        """True while a generation holds the local model (other requests would wait or be refused)."""
        with self._condition:
            return self._active is not None

    def active_owner(self):
        """The account whose generation holds the model, if any (status only: never exposed to other accounts)."""
        with self._condition:
            return self._active if isinstance(self._active, str) else None

    def state(self):
        """What runs and how many requests wait, by kind, for status reporting (no positions or time estimates)."""
        with self._condition:
            return {"active": self._active_kind,
                    "waiting_interactive": sum(entry[2] == INTERACTIVE for entry in self._waiting),
                    "waiting_background": sum(entry[2] == BACKGROUND for entry in self._waiting)}

    def _next(self):
        """The waiting entry admitted when the model frees: FIFO, or interactive first under fair scheduling."""
        if not self._waiting:
            return None
        if not self.fair:
            return self._waiting[0]
        interactive = next((entry for entry in self._waiting if entry[2] == INTERACTIVE), None)
        background = next((entry for entry in self._waiting if entry[2] == BACKGROUND), None)
        if interactive is None or background is not None and self._streak >= self.interactive_streak:
            return background
        return interactive

    def _refuse_waiting(self, owner, kind):
        if not self.owner_requests or len(self._waiting) >= self.queue_size:
            return True
        if not self.fair:
            return self._active == owner or any(entry[1] == owner for entry in self._waiting)
        # One waiting request per account and kind; a person's own running job of the other kind does not block.
        return (self._active == owner and self._active_kind == kind
                or any(entry[1] == owner and entry[2] == kind for entry in self._waiting))

    def _reservation(self, now):
        if self._reserved and self._reserved[1] <= now:
            self._reserved = None
        return self._reserved

    @contextmanager
    def dispatch(self, kind=INTERACTIVE, max_wait=None):
        self.check_access()
        owner = ollama_owner.get()
        ticket = object()
        queued_at = self._clock()
        waited = continuation = False
        with self._condition:
            reserved = self._reservation(queued_at)
            continuation = (self.fair and kind == INTERACTIVE and reserved is not None and owner is not None
                            and reserved[0] == owner and self._active is None)
            held_for_other = reserved is not None and not continuation
            if not continuation and (self._active is not None or self._waiting or held_for_other):
                if self._refuse_waiting(owner, kind):
                    self._log(kind, "refused", "queue_full_or_duplicate", 0)
                    raise OllamaBusy
                entry = (ticket, owner, kind)
                self._waiting.append(entry)
                waited = True
                if not self.fair:
                    limit = self.wait_seconds
                else:
                    limit = self.interactive_wait_seconds if kind == INTERACTIVE else self.background_wait_seconds
                if max_wait is not None:
                    limit = max(0.0, min(limit, max_wait))
                end = queued_at + limit
                try:
                    while True:
                        now = self._clock()
                        reserved = self._reservation(now)
                        if (self._active is None and self._next() == entry
                                and (reserved is None or reserved[0] == owner and kind == INTERACTIVE)):
                            break
                        if now >= end:
                            self._log(kind, "expired", "wait_limit", now - queued_at)
                            raise OllamaBusy
                        # Wake when the slot is released, or when a continuation reservation lapses.
                        self._condition.wait(min(end, reserved[1]) - now if reserved else end - now)
                finally:
                    self._waiting.remove(entry)
                    self._condition.notify_all()
            now = self._clock()
            while self._starts and self._starts[0][0] <= now - 60:
                self._starts.popleft()
            if (len(self._starts) >= self.minute_requests or self.owner_requests
                    and sum(account == owner for _, account in self._starts) >= self.owner_requests):
                self._log(kind, "refused", "start_limit", now - queued_at)
                raise OllamaBusy
            self._starts.append((now, owner))
            self._reserved = None
            background_waiting = any(entry[2] == BACKGROUND for entry in self._waiting)
            if not continuation:
                self._streak = self._streak + 1 if kind == INTERACTIVE and background_waiting else 0
            self._active = owner if owner is not None else ticket
            self._active_kind = kind
            if waited:
                self._log(kind, "admitted", "after_wait", now - queued_at)
        try:
            yield
        finally:
            with self._condition:
                self._active = None
                self._active_kind = None
                if self.fair and kind == INTERACTIVE and owner is not None and self.interactive_grace_seconds > 0:
                    self._reserved = (owner, self._clock() + self.interactive_grace_seconds)
                self._condition.notify_all()

    def _log(self, kind, outcome, reason, waited_seconds):
        event("ollama_scheduler", outcome=outcome, reason=reason, request_kind=kind, fair=self.fair,
              wait_ms=round(waited_seconds * 1000, 1), waiting=len(self._waiting))
