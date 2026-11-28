#!/usr/bin/env python3
"""Concurrency limits for sandboxes and for model slots.

Scope: two independent counting semaphores (`sandbox_slot`, `model_slot`) and a
small thread-pool helper. Nothing here schedules across nodes; a `Fleet` lives in
one process.

Why two limits: for query-type agents a rollout spends most of its wall time
waiting on the model and on the database, not on a sandbox. The concurrency
ceiling therefore usually comes from the model pool, not from the number of
sandboxes (design doc §2.6). If rollouts are throttled only by sandbox count,
they queue at the model and that queueing is charged to the agent's own timeout.
So each unit of work takes the slots it actually uses, and waiting is a separate,
observable state (`waiting_*` in `stats()`).

Limitations: this is a lower bound on model concurrency (each holder uses at
most one slot at a time); it does not know about tokens per minute. Waiting
blocks up to a timeout and then raises `SlotTimeout`, which is both a
`SandboxError` and a `TimeoutError`. 0 means unlimited.

When one item raises, `run_with_fleet` still attempts every other item, then
raises the first failure in input order. This differs from
`concurrent.futures.Executor.map`, which cancels whichever items happen not to
have started yet when the iterator reaches the failure.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import math
import threading
import time

from ..core.errors import SandboxError
from .reasons import ACQUIRE_FAILED

_KINDS = ("sandbox", "model")


def _valid_timeout(value) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and value > 0


class SlotTimeout(SandboxError, TimeoutError):
    """No slot became free within the timeout. The work was never started. Reason: "acquire_failed".

    It is not "exec_timeout": nothing ran in a guest. It is still a TimeoutError for callers
    that only care about the wait.
    """

    def __init__(self, message: str):
        super().__init__(message, ACQUIRE_FAILED)


class Fleet:
    """Thread-safe counters with limits for sandboxes and model slots."""

    def __init__(self, max_sandboxes: int, max_model_slots: int = 0, timeout_s: float | None = None):
        for label, value in (("max_sandboxes", max_sandboxes), ("max_model_slots", max_model_slots)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(label + " must be an integer >= 0 (0 = unlimited)")
        if timeout_s is not None and not _valid_timeout(timeout_s):
            raise ValueError("timeout_s must be a finite positive number or None")
        self.max_sandboxes = max_sandboxes
        self.max_model_slots = max_model_slots
        self.timeout_s = timeout_s
        self._condition = threading.Condition()
        self._active = {kind: 0 for kind in _KINDS}
        self._peak = {kind: 0 for kind in _KINDS}
        self._waiting = {kind: 0 for kind in _KINDS}

    def sandbox_slot(self, timeout_s: float | None = None):
        """Hold one sandbox slot. A bad timeout is refused here, at the call, not on entry."""
        return self._slot("sandbox", self.max_sandboxes, self._checked_timeout(timeout_s))

    def model_slot(self, timeout_s: float | None = None):
        """Hold one model slot. A bad timeout is refused here, at the call, not on entry."""
        return self._slot("model", self.max_model_slots, self._checked_timeout(timeout_s))

    def _checked_timeout(self, timeout_s):
        value = self.timeout_s if timeout_s is None else timeout_s
        if value is not None and not _valid_timeout(value):
            raise ValueError("slot timeout must be a finite positive number or None")
        return value

    def stats(self) -> dict:
        with self._condition:
            return {"active_sandboxes": self._active["sandbox"], "peak_sandboxes": self._peak["sandbox"],
                    "active_model_slots": self._active["model"], "peak_model_slots": self._peak["model"],
                    "waiting_sandboxes": self._waiting["sandbox"], "waiting_model_slots": self._waiting["model"],
                    "max_sandboxes": self.max_sandboxes, "max_model_slots": self.max_model_slots}

    @contextmanager
    def _slot(self, kind: str, limit: int, wait_timeout):
        with self._condition:
            deadline = None if wait_timeout is None else time.monotonic() + wait_timeout
            self._waiting[kind] += 1
            try:
                while limit and self._active[kind] >= limit:
                    remaining = None if deadline is None else deadline - time.monotonic()
                    if remaining is not None and remaining <= 0:
                        raise SlotTimeout("timed out waiting for a " + kind + " slot (limit " + str(limit) + ")")
                    self._condition.wait(remaining)
            finally:
                self._waiting[kind] -= 1
            self._active[kind] += 1
            self._peak[kind] = max(self._peak[kind], self._active[kind])
        try:
            yield
        finally:
            with self._condition:
                self._active[kind] -= 1
                self._condition.notify_all()


def run_with_fleet(fn, items, max_workers: int, fleet: Fleet | None = None, sandbox_slot: bool = True,
                   model_slot: bool = False, slot_timeout_s: float | None = None) -> list:
    """Apply `fn` to every item on a thread pool, each call holding the slots it names.

    Results come back in input order. Every item is attempted; if any raised, the
    first failure in input order is raised after all items have finished.
    """
    if isinstance(max_workers, bool) or not isinstance(max_workers, int) or max_workers < 1:
        raise ValueError("max_workers must be an integer >= 1")
    items = list(items)

    def run_one(item):
        with ExitStack() as stack:
            if fleet is not None:
                if sandbox_slot:
                    stack.enter_context(fleet.sandbox_slot(slot_timeout_s))
                if model_slot:
                    stack.enter_context(fleet.model_slot(slot_timeout_s))
            return fn(item)

    if not items:
        return []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        # Deliberately not Executor.map: that cancels whichever items happen not to have
        # started when the iterator reaches a failure, which depends on timing. Here every
        # item is attempted, and the first failure in input order is the one reported.
        futures = [pool.submit(run_one, item) for item in items]
        results, first_error = [], None
        for future in futures:
            try:
                results.append(future.result())
            except BaseException as exc:
                results.append(None)
                if first_error is None:
                    first_error = exc
    if first_error is not None:
        raise first_error
    return results
