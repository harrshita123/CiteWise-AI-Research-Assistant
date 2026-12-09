import threading
import time
import unittest

from app.providers.ollama_admission import BACKGROUND, INTERACTIVE, OllamaAdmission, OllamaBusy, ollama_owner


class Holder:
    """Runs one dispatch on a thread and holds the model until released."""

    def __init__(self, admission, owner, kind, *, max_wait=None):
        self.admitted = threading.Event()
        self.release = threading.Event()
        self.outcome = None
        self.thread = threading.Thread(target=self._run, args=(admission, owner, kind, max_wait), daemon=True)

    def _run(self, admission, owner, kind, max_wait):
        ollama_owner.set(owner)
        try:
            with admission.dispatch(kind, max_wait=max_wait):
                self.outcome = "admitted"
                self.admitted.set()
                self.release.wait(5)
        except OllamaBusy:
            self.outcome = "busy"
            self.admitted.set()

    def start(self):
        self.thread.start()
        return self

    def finish(self):
        self.release.set()
        self.thread.join(5)


def admission(**options):
    defaults = dict(owner_requests=5, queue_size=4, wait_seconds=0.3, interactive_wait_seconds=2,
                    background_wait_seconds=2, interactive_grace_seconds=0.05)
    return OllamaAdmission(30, **{**defaults, **options})


def wait_until(predicate, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.005)
    return False


class FairSchedulingTests(unittest.TestCase):
    def test_interactive_request_is_admitted_before_waiting_background_work(self):
        gate = admission(fair=True)
        studio = Holder(gate, "owner-a", BACKGROUND).start()
        self.assertTrue(studio.admitted.wait(1))
        queued_studio = Holder(gate, "owner-b", BACKGROUND).start()
        self.assertTrue(wait_until(lambda: gate.state()["waiting_background"] == 1))
        question = Holder(gate, "owner-c", INTERACTIVE).start()
        self.assertTrue(wait_until(lambda: gate.state()["waiting_interactive"] == 1))
        studio.finish()
        self.assertTrue(question.admitted.wait(1))
        self.assertEqual(question.outcome, "admitted")
        self.assertFalse(queued_studio.admitted.is_set())  # the running call was never interrupted; order changed
        question.finish()
        self.assertTrue(queued_studio.admitted.wait(1))
        self.assertEqual(queued_studio.outcome, "admitted")
        queued_studio.finish()

    def test_a_questions_next_call_continues_before_queued_background_work(self):
        gate = admission(fair=True, interactive_grace_seconds=0.5)
        ollama_owner.set("owner-q")
        with gate.dispatch(INTERACTIVE):
            studio = Holder(gate, "owner-s", BACKGROUND).start()
            self.assertTrue(wait_until(lambda: gate.state()["waiting_background"] == 1))
        time.sleep(0.05)  # the question prepares its next stage; the slot stays reserved for it
        self.assertFalse(studio.admitted.is_set())
        with gate.dispatch(INTERACTIVE):
            self.assertEqual(gate.state()["active"], INTERACTIVE)
        self.assertTrue(studio.admitted.wait(1.5))  # the reservation lapses and the background job runs
        self.assertEqual(studio.outcome, "admitted")
        studio.finish()
        other = Holder(gate, "owner-x", INTERACTIVE)
        ollama_owner.set("owner-q")
        with gate.dispatch(INTERACTIVE):
            pass
        other.start()  # another account waits out the reservation rather than taking the slot
        time.sleep(0.1)
        self.assertFalse(other.admitted.is_set())
        self.assertTrue(other.admitted.wait(1.5))
        self.assertEqual(other.outcome, "admitted")
        other.finish()

    def test_without_fair_scheduling_the_queue_stays_first_in_first_out(self):
        gate = admission()
        studio = Holder(gate, "owner-a", BACKGROUND).start()
        self.assertTrue(studio.admitted.wait(1))
        queued_studio = Holder(gate, "owner-b", BACKGROUND).start()
        self.assertTrue(wait_until(lambda: gate.state()["waiting_background"] == 1))
        question = Holder(gate, "owner-c", INTERACTIVE).start()
        self.assertTrue(wait_until(lambda: gate.state()["waiting_interactive"] == 1))
        studio.finish()
        self.assertTrue(queued_studio.admitted.wait(1))
        self.assertEqual(queued_studio.outcome, "admitted")
        self.assertTrue(question.admitted.wait(1))
        self.assertEqual(question.outcome, "busy")  # the 0.3 s legacy wait expired behind the background call
        queued_studio.finish()

    def test_background_work_is_not_starved_by_a_run_of_interactive_requests(self):
        gate = admission(fair=True, interactive_streak=1)
        first = Holder(gate, "owner-a", INTERACTIVE).start()
        self.assertTrue(first.admitted.wait(1))
        studio = Holder(gate, "owner-s", BACKGROUND).start()
        self.assertTrue(wait_until(lambda: gate.state()["waiting_background"] == 1))
        second = Holder(gate, "owner-b", INTERACTIVE).start()
        self.assertTrue(wait_until(lambda: gate.state()["waiting_interactive"] == 1))
        first.finish()
        self.assertTrue(second.admitted.wait(1))  # one interactive dispatch while background work waits
        third = Holder(gate, "owner-c", INTERACTIVE).start()
        self.assertTrue(wait_until(lambda: gate.state()["waiting_interactive"] == 1))
        second.finish()
        self.assertTrue(studio.admitted.wait(1))  # the streak limit admits the background job next
        self.assertEqual(studio.outcome, "admitted")
        self.assertFalse(third.admitted.is_set())
        studio.finish()
        self.assertTrue(third.admitted.wait(1))
        third.finish()

    def test_own_background_job_does_not_block_the_same_persons_question_only_under_fair_scheduling(self):
        for fair, expected in ((True, "admitted"), (False, "busy")):
            with self.subTest(fair=fair):
                gate = admission(fair=fair)
                studio = Holder(gate, "owner-a", BACKGROUND).start()
                self.assertTrue(studio.admitted.wait(1))
                question = Holder(gate, "owner-a", INTERACTIVE).start()
                if fair:
                    self.assertTrue(wait_until(lambda: gate.state()["waiting_interactive"] == 1))
                studio.finish()
                self.assertTrue(question.admitted.wait(1))
                self.assertEqual(question.outcome, expected)
                question.finish()

    def test_one_waiting_request_per_account_and_kind_and_a_bounded_queue(self):
        gate = admission(fair=True, queue_size=2)
        running = Holder(gate, "owner-a", BACKGROUND).start()
        self.assertTrue(running.admitted.wait(1))
        waiting = Holder(gate, "owner-b", INTERACTIVE).start()
        self.assertTrue(wait_until(lambda: gate.state()["waiting_interactive"] == 1))
        duplicate = Holder(gate, "owner-b", INTERACTIVE).start()
        self.assertTrue(duplicate.admitted.wait(1))
        self.assertEqual(duplicate.outcome, "busy")
        other = Holder(gate, "owner-c", BACKGROUND).start()
        self.assertTrue(wait_until(lambda: gate.state()["waiting_background"] == 1))
        overflow = Holder(gate, "owner-d", INTERACTIVE).start()
        self.assertTrue(overflow.admitted.wait(1))
        self.assertEqual(overflow.outcome, "busy")
        running.finish()
        for holder in (waiting, other):
            self.assertTrue(holder.admitted.wait(2))
            holder.finish()

    def test_waits_expire_and_leave_the_queue(self):
        gate = admission(fair=True, interactive_wait_seconds=0.2)
        running = Holder(gate, "owner-a", BACKGROUND).start()
        self.assertTrue(running.admitted.wait(1))
        question = Holder(gate, "owner-b", INTERACTIVE).start()
        self.assertTrue(question.admitted.wait(1))
        self.assertEqual(question.outcome, "busy")
        self.assertEqual(gate.state(), {"active": BACKGROUND, "waiting_interactive": 0, "waiting_background": 0})
        capped = Holder(gate, "owner-c", BACKGROUND, max_wait=0.1).start()  # a call deadline caps the wait
        self.assertTrue(capped.admitted.wait(1))
        self.assertEqual(capped.outcome, "busy")
        running.finish()

    def test_a_failed_dispatch_releases_the_slot_but_still_counts_as_a_start(self):
        gate = OllamaAdmission(2, owner_requests=1, fair=True)
        owner = ollama_owner.set("failed-studio-owner")
        try:
            with self.assertRaises(ConnectionError):
                with gate.dispatch(BACKGROUND):
                    raise ConnectionError("fixture tunnel disconnected during inference")
            self.assertIsNone(gate.state()["active"])

            ollama_owner.set("interactive-owner")
            with gate.dispatch(INTERACTIVE):
                self.assertEqual(gate.state()["active"], INTERACTIVE)

            ollama_owner.set("next-studio-owner")
            with self.assertRaises(OllamaBusy):
                with gate.dispatch(BACKGROUND, max_wait=0):
                    self.fail("An attempted inference must consume its start")
        finally:
            ollama_owner.reset(owner)

    def test_start_limits_still_apply_under_fair_scheduling(self):
        gate = OllamaAdmission(2, owner_requests=1, fair=True)
        ollama_owner.set("owner-a")
        with gate.dispatch(INTERACTIVE):
            pass
        with self.assertRaises(OllamaBusy):  # per-account limit of one start a minute
            with gate.dispatch(BACKGROUND):
                pass
        ollama_owner.set("owner-b")
        with gate.dispatch(INTERACTIVE):
            pass
        ollama_owner.set("owner-c")
        with self.assertRaises(OllamaBusy):  # shared limit of two starts a minute
            with gate.dispatch(INTERACTIVE):
                pass


class ConcurrentUsersTests(unittest.TestCase):
    """Several people on one shared model, with a fake model call (sleep) and no inference."""

    def run_mix(self, fair):
        gate = admission(fair=fair, owner_requests=20, queue_size=4, interactive_wait_seconds=3, background_wait_seconds=3,
                         wait_seconds=3, interactive_grace_seconds=0.05)
        gate.minute_requests = 200
        call, studio_calls, question_calls = 0.12, 6, 3
        waits, outcomes, lock = [], [], threading.Lock()

        def calls(owner, kind, count, pause):
            ollama_owner.set(owner)
            for _ in range(count):
                queued = time.monotonic()
                try:
                    with gate.dispatch(kind):
                        with lock:
                            waits.append((owner, kind, time.monotonic() - queued))
                        time.sleep(call if kind == BACKGROUND else call / 3)
                    outcome = "done"
                except OllamaBusy:
                    outcome = "busy"
                with lock:
                    outcomes.append((owner, kind, outcome))
                time.sleep(pause)

        threads = [threading.Thread(target=calls, args=("studio-owner", BACKGROUND, studio_calls, 0.01))]
        threads += [threading.Thread(target=calls, args=(f"reader-{index}", INTERACTIVE, question_calls, 0.01))
                    for index in range(3)]
        threads[0].start()
        time.sleep(call / 2)  # the manuscript job is already running when the questions arrive
        for thread in threads[1:]:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(gate.state(), {"active": None, "waiting_interactive": 0, "waiting_background": 0})
        return waits, outcomes

    def test_a_manuscript_job_does_not_hold_back_other_peoples_questions(self):
        waits, outcomes = self.run_mix(fair=True)
        self.assertTrue(all(outcome == "done" for *_, outcome in outcomes), outcomes)
        self.assertEqual(sum(kind == BACKGROUND for _, kind, _ in waits), 6)  # the manuscript job still finishes
        longest_question_wait = max(wait for _, kind, wait in waits if kind == INTERACTIVE)
        # A question waits at most for the call already running plus the other people's question calls ahead of it,
        # never for the manuscript job's remaining calls.
        self.assertLess(longest_question_wait, 0.12 + 9 * 0.04 + 0.25)

    def slowest_question(self, fair, studio_jobs, studio_call=0.2, question_call=0.04):
        gate = admission(fair=fair, owner_requests=40, queue_size=6, interactive_wait_seconds=20,
                         background_wait_seconds=20, wait_seconds=20, interactive_grace_seconds=0.05)
        gate.minute_requests = 400
        latency, lock = [], threading.Lock()

        def studio(owner):
            ollama_owner.set(owner)
            for _ in range(4):
                with gate.dispatch(BACKGROUND):
                    time.sleep(studio_call)
                time.sleep(0.01)

        def question(owner):
            ollama_owner.set(owner)
            start = time.monotonic()
            for _ in range(3):  # assessment, answer and verification calls
                with gate.dispatch(INTERACTIVE):
                    time.sleep(question_call)
            with lock:
                latency.append(time.monotonic() - start)

        jobs = [threading.Thread(target=studio, args=(f"studio-{index}",)) for index in range(studio_jobs)]
        for thread in jobs:
            thread.start()
        time.sleep(studio_call / 2)
        readers = [threading.Thread(target=question, args=(f"reader-{index}",)) for index in range(2)]
        for thread in readers:
            thread.start()
            time.sleep(0.02)
        for thread in jobs + readers:
            thread.join(30)
        return max(latency)

    def test_a_question_does_not_wait_longer_when_more_manuscript_jobs_are_queued(self):
        first_come = self.slowest_question(False, 2)
        fair = self.slowest_question(True, 2)
        # Fair: one manuscript call already running, then the two questions' own calls; never the other job's calls.
        self.assertLess(fair, 0.2 + 6 * 0.04 + 0.2)
        self.assertGreater(first_come, fair * 1.5)

    def test_an_error_inside_a_call_releases_the_model_for_everyone_waiting(self):
        gate = admission(fair=True)
        failing = threading.Event()

        def cancelled_call():
            ollama_owner.set("reader-1")
            try:
                with gate.dispatch(INTERACTIVE):
                    failing.wait(1)
                    raise RuntimeError("request cancelled")
            except RuntimeError:
                pass

        thread = threading.Thread(target=cancelled_call)
        thread.start()
        self.assertTrue(wait_until(lambda: gate.busy()))
        studio = Holder(gate, "studio-owner", BACKGROUND).start()
        self.assertTrue(wait_until(lambda: gate.state()["waiting_background"] == 1))
        failing.set()
        thread.join(2)
        self.assertTrue(studio.admitted.wait(1))
        self.assertEqual(studio.outcome, "admitted")
        studio.finish()
        self.assertFalse(gate.busy())


class FairSchedulingWiringTests(unittest.TestCase):
    def test_a_queued_manuscript_call_keeps_its_full_timeout_after_admission(self):
        from unittest.mock import patch
        from app.providers.ollama_studio import OllamaRESTTransport

        gate = admission(fair=True, background_wait_seconds=2)
        adapter = OllamaRESTTransport(timeout_seconds=10, admission=gate)
        adapter.ready = True
        seen = {}

        def request(method, path, *, body=None, deadline):
            seen["remaining"] = deadline - time.monotonic()
            return {"model": adapter.model, "done": True, "done_reason": "stop", "message": {"content": "{}"},
                    "prompt_eval_count": 1, "eval_count": 1}

        running = Holder(gate, "owner-a", INTERACTIVE).start()
        self.assertTrue(running.admitted.wait(1))
        threading.Timer(0.5, running.finish).start()
        ollama_owner.set("owner-s")
        with patch("app.providers.ollama_health.OllamaHealth.state", return_value="ready"), \
                patch.object(adapter, "_request", side_effect=request):
            adapter.generate_prepared({})
        self.assertGreater(seen["remaining"], 9.5)  # waited about 0.5 s, yet the call has its whole 10 s

    def test_settings_keep_a_queued_manuscript_call_inside_the_run_lease(self):
        from pydantic import ValidationError
        from app.config import Settings

        base = dict(mongodb_uri="mongodb://localhost", google_client_id="client", session_secret="s" * 32,
                    ollama_shared_minute_requests=6, ollama_owner_minute_requests=5)
        Settings(**base, ollama_fair_scheduling_enabled=True)
        with self.assertRaises(ValidationError):
            Settings(**base, ollama_fair_scheduling_enabled=True, ollama_background_wait_seconds=120,
                     studio_ollama_timeout_seconds=150)
        self.assertFalse(Settings(**base).ollama_fair_scheduling_enabled)


if __name__ == "__main__":
    unittest.main()
