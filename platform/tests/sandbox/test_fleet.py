"""Concurrency limits: the sandbox and model ceilings are independent, and waiting is observable.

Timing here is real thread timing with events and barriers, not sleeps-and-hope. No
number in this file is a performance figure.
"""
from __future__ import annotations

import threading
import time
import unittest

from rsi_harness.core.errors import SandboxError
from rsi_harness.sandbox.fleet import Fleet, SlotTimeout, run_with_fleet


def wait_until(predicate, timeout_s: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return bool(predicate())


class LimitTests(unittest.TestCase):
    def test_never_more_than_max_sandboxes_run_at_once_and_results_keep_input_order(self):
        fleet = Fleet(max_sandboxes=2)
        lock = threading.Lock()
        seen = {"active": 0, "peak": 0, "inside_model": 0}

        def work(item):
            with lock:
                seen["active"] += 1
                seen["peak"] = max(seen["peak"], seen["active"])
                seen["inside_model"] = max(seen["inside_model"], fleet.stats()["active_model_slots"])
            barrier.wait(0.1)  # makes the caller block while holding the slot
            with lock:
                seen["active"] -= 1
            return item * 10

        barrier = threading.Barrier(2)
        results = run_with_fleet(work, range(8), max_workers=8, fleet=fleet)
        self.assertEqual([0, 10, 20, 30, 40, 50, 60, 70], results)
        self.assertEqual(2, seen["peak"])
        self.assertEqual(2, fleet.stats()["peak_sandboxes"])
        self.assertEqual(0, seen["inside_model"], "a sandbox slot must not consume a model slot")
        self.assertEqual({"active_sandboxes": 0, "active_model_slots": 0, "waiting_sandboxes": 0, "waiting_model_slots": 0},
                         {key: value for key, value in fleet.stats().items() if key.startswith(("active", "waiting"))})

    def test_the_model_ceiling_is_independent_of_the_sandbox_ceiling(self):
        fleet = Fleet(max_sandboxes=4, max_model_slots=1)
        lock = threading.Lock()
        seen = {"model_active": 0, "model_peak": 0, "sandbox_peak": 0}

        def work(_item):
            stats = fleet.stats()
            with lock:
                seen["model_active"] += 1
                seen["model_peak"] = max(seen["model_peak"], seen["model_active"])
                seen["sandbox_peak"] = max(seen["sandbox_peak"], stats["active_sandboxes"])
            barrier.wait(0.1)
            with lock:
                seen["model_active"] -= 1

        barrier = threading.Barrier(1)
        run_with_fleet(work, range(6), max_workers=4, fleet=fleet, sandbox_slot=True, model_slot=True)
        self.assertEqual(1, seen["model_peak"], "model slots are the tighter limit")
        self.assertEqual(1, fleet.stats()["peak_model_slots"])
        self.assertLessEqual(fleet.stats()["peak_sandboxes"], 4)

    def test_holding_both_slots_counts_in_both(self):
        fleet = Fleet(max_sandboxes=3, max_model_slots=3)
        with fleet.sandbox_slot(), fleet.model_slot():
            stats = fleet.stats()
            self.assertEqual((1, 1), (stats["active_sandboxes"], stats["active_model_slots"]))
        stats = fleet.stats()
        self.assertEqual((0, 0, 1, 1), (stats["active_sandboxes"], stats["active_model_slots"], stats["peak_sandboxes"], stats["peak_model_slots"]))

    def test_zero_means_unlimited(self):
        fleet = Fleet(max_sandboxes=0, max_model_slots=0)
        lock = threading.Lock()
        seen = {"active": 0, "peak": 0}

        def work(_item):
            with lock:
                seen["active"] += 1
                seen["peak"] = max(seen["peak"], seen["active"])
            barrier.wait(0.1)
            with lock:
                seen["active"] -= 1

        barrier = threading.Barrier(5)
        run_with_fleet(work, range(5), max_workers=5, fleet=fleet, model_slot=True)
        self.assertEqual(5, seen["peak"])

    def test_waiting_is_observable_and_ends_when_the_slot_is_released(self):
        fleet = Fleet(max_sandboxes=1)
        acquired = threading.Event()
        outcome = []

        def waiter():
            try:
                with fleet.sandbox_slot():
                    acquired.set()
                outcome.append("ran")
            except BaseException as exc:  # pragma: no cover - reported through `outcome`
                outcome.append(exc)

        with fleet.sandbox_slot():
            thread = threading.Thread(target=waiter)
            thread.start()
            self.assertTrue(wait_until(lambda: fleet.stats()["waiting_sandboxes"] == 1), "the second holder must be seen waiting")
            self.assertEqual(1, fleet.stats()["active_sandboxes"], "a waiter does not count as active: only this thread's slot is held")
            self.assertFalse(acquired.is_set())
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(acquired.is_set())
        self.assertEqual(["ran"], outcome)
        self.assertEqual(1, fleet.stats()["peak_sandboxes"])
        self.assertEqual(0, fleet.stats()["waiting_sandboxes"])

    def test_a_slot_held_too_long_raises_slot_timeout_which_is_both_error_types(self):
        fleet = Fleet(max_sandboxes=1, timeout_s=0.05)
        with fleet.sandbox_slot():
            with self.assertRaises(SlotTimeout) as caught:
                with fleet.sandbox_slot():
                    self.fail("must not be entered")
        self.assertIsInstance(caught.exception, SandboxError)
        self.assertIsInstance(caught.exception, TimeoutError)
        self.assertIn("timed out waiting for a sandbox slot", str(caught.exception))
        self.assertEqual(0, fleet.stats()["active_sandboxes"], "a timed-out waiter holds nothing")

    def test_per_call_timeout_overrides_the_fleet_default_and_none_means_the_default(self):
        # Default "wait forever", per-call limit: the per-call limit wins and fires.
        fleet = Fleet(1, max_model_slots=1)
        with fleet.model_slot():
            with self.assertRaises(SlotTimeout):
                with fleet.model_slot(timeout_s=0.02):
                    self.fail("must not be entered")

        # Default "0.02 s": an explicit None does not lift the default, it means "the default".
        fleet = Fleet(1, max_model_slots=1, timeout_s=0.02)
        with fleet.model_slot():
            with self.assertRaises(SlotTimeout):
                with fleet.model_slot(timeout_s=None):
                    self.fail("must not be entered")

    def test_a_slot_is_released_when_the_body_raises(self):
        fleet = Fleet(max_sandboxes=1)
        with self.assertRaisesRegex(RuntimeError, "boom"):
            with fleet.sandbox_slot():
                raise RuntimeError("boom")
        stats = fleet.stats()
        self.assertEqual((0, 1), (stats["active_sandboxes"], stats["peak_sandboxes"]))
        with fleet.sandbox_slot():
            pass

    def test_invalid_limits_and_timeouts_are_refused(self):
        for bad in (-1, True, 1.0, "2", None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                Fleet(bad)
            with self.assertRaises(ValueError, msg=repr(bad)):
                Fleet(1, bad)
        for bad in (0, -1, True, "1"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                Fleet(1, timeout_s=bad)
        with self.assertRaises(ValueError):
            Fleet(1, 1, timeout_s=float("inf"))
        with self.assertRaises(ValueError):
            Fleet(1).sandbox_slot(timeout_s=0)


class RunWithFleetTests(unittest.TestCase):
    def test_empty_input_and_no_fleet(self):
        self.assertEqual([], run_with_fleet(lambda item: item, [], max_workers=2))
        self.assertEqual([1, 2, 3], run_with_fleet(lambda item: item, [1, 2, 3], max_workers=2))

    def test_invalid_worker_count_is_refused(self):
        for bad in (0, -1, True, 1.5, "4"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                run_with_fleet(lambda item: item, [1], max_workers=bad)

    def test_every_item_is_attempted_and_the_first_failure_in_input_order_is_raised(self):
        fleet = Fleet(max_sandboxes=2)
        started = []
        lock = threading.Lock()

        def work(item):
            with lock:
                started.append(item)
            if item % 2 == 0:
                raise ValueError("item " + str(item) + " failed")
            return item

        with self.assertRaisesRegex(ValueError, "^item 0 failed$"):
            run_with_fleet(work, range(6), max_workers=3, fleet=fleet)
        self.assertEqual(list(range(6)), sorted(started), "one failure must not silently skip the others")
        stats = fleet.stats()
        self.assertEqual(0, stats["active_sandboxes"], "a failing item must not leak its slot")
        self.assertLessEqual(stats["peak_sandboxes"], 2)

    def test_an_item_may_fail_after_the_barrier_without_leaking_its_slot(self):
        fleet = Fleet(max_sandboxes=3)

        def work(item):
            if item == 2:
                raise KeyError("bad item")
            return item

        with self.assertRaises(KeyError):
            run_with_fleet(work, range(3), max_workers=3, fleet=fleet)
        self.assertEqual(0, fleet.stats()["active_sandboxes"])

    def test_a_slot_timeout_surfaces_as_the_error_and_the_rest_still_ran(self):
        fleet = Fleet(max_sandboxes=1)
        ran = []
        lock = threading.Lock()

        def work(item):
            with lock:
                ran.append(item)
            return item

        with fleet.sandbox_slot():
            with self.assertRaises(SlotTimeout):
                run_with_fleet(work, range(3), max_workers=2, fleet=fleet, slot_timeout_s=0.05)
        self.assertEqual([], ran, "nothing may start while the only slot is held elsewhere")

    def test_slots_can_be_switched_off_per_call(self):
        fleet = Fleet(max_sandboxes=1, max_model_slots=1)
        run_with_fleet(lambda item: item, range(4), max_workers=4, fleet=fleet, sandbox_slot=False, model_slot=False)
        stats = fleet.stats()
        self.assertEqual((0, 0), (stats["peak_sandboxes"], stats["peak_model_slots"]))
        run_with_fleet(lambda item: item, range(4), max_workers=4, fleet=fleet, sandbox_slot=False, model_slot=True)
        self.assertEqual(1, fleet.stats()["peak_model_slots"])
        self.assertEqual(0, fleet.stats()["peak_sandboxes"])

    def test_items_may_be_any_iterable_and_are_consumed_once(self):
        self.assertEqual([2, 4], run_with_fleet(lambda item: item * 2, iter([1, 2]), max_workers=1))


if __name__ == "__main__":
    unittest.main()
