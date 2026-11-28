"""The fake provider: its command set, its bookkeeping, and its honesty about what it is."""
from __future__ import annotations

import platform
import unittest

from rsi_harness.core.errors import SandboxError
from rsi_harness.sandbox.fake import FakeProvider, content_for
from rsi_harness.sandbox.levels import RecoveryLevel
from tests.sandbox.common import SHA, digest_text, env_bundle

DATA_FILE = "/data/data.db"


class FakeProviderTests(unittest.TestCase):
    def setUp(self):
        self.provider = FakeProvider()
        self.sandbox = self.provider.acquire(env_bundle())
        self.addCleanup(self.sandbox.destroy)

    def test_declares_that_it_simulates_and_proves_nothing_about_performance(self):
        caps = self.provider.capabilities()
        notes = " ".join(caps.notes)
        self.assertIn("simulates", notes)
        self.assertIn("proves nothing about performance", notes)
        self.assertEqual("fake", caps.provider)
        self.assertEqual(platform.machine(), caps.arch)

    def test_exec_command_set(self):
        run = self.sandbox.exec
        echoed = run(["echo", "hello", "world"])
        self.assertEqual((0, "hello world\n", ""), (echoed.returncode, echoed.stdout, echoed.stderr))
        self.assertEqual(content_for(SHA), run(["cat", DATA_FILE]).stdout)
        self.assertEqual(0, run(["true"]).returncode)
        self.assertEqual(1, run(["false"]).returncode)
        self.assertEqual(1, run(["fail"]).returncode)
        missing = run(["cat", "/nope"])
        self.assertEqual((1, "", "cat: /nope: no such file"), (missing.returncode, missing.stdout, missing.stderr))
        with self.assertRaisesRegex(SandboxError, "^unsupported: fake cannot run command 'sh'"):
            run(["sh", "-c", "true"])

    def test_write_then_read_and_relative_paths_resolve_against_workdir(self):
        self.sandbox.exec(["write", "/tmp/answer", "42\n"])
        self.assertEqual("42\n", self.sandbox.exec(["cat", "/tmp/answer"]).stdout)
        self.sandbox.exec(["write", "note", "rel"], workdir="/tmp")
        self.assertEqual("rel", self.sandbox.exec(["cat", "tmp/note"]).stdout)

    def test_read_only_data_cannot_be_written_empty_writable_space_is_fresh_and_seeded_needs_l3(self):
        denied = self.sandbox.exec(["write", DATA_FILE, "changed"])
        self.assertEqual(1, denied.returncode)
        self.assertIn("read-only data mount", denied.stderr)
        self.assertEqual(content_for(SHA), self.sandbox.exec(["cat", DATA_FILE]).stdout)

        # writable: true is normalised to "empty": nothing is restored, so nothing is placed, and the
        # env keeps the recovery level it declared.
        empty = env_bundle(data=[{"path": "scratch", "sha256": SHA, "mount": "/scratch", "writable": True}])
        self.assertEqual("empty", empty.data[0]["writable"])
        self.assertEqual("L2", empty.recovery_level, "an empty writable space needs no data-state restore")
        fresh = self.provider.acquire(empty)
        self.addCleanup(fresh.destroy)
        self.assertEqual(1, fresh.exec(["cat", "/scratch/scratch"]).returncode, "an empty space is empty: no file is seeded")
        self.assertEqual(0, fresh.exec(["write", "/scratch/note", "ok"]).returncode, "and it can be written")
        self.assertEqual("ok", fresh.exec(["cat", "/scratch/note"]).stdout)

        # "seeded" restores a data state: core raises the env to L3, so it needs a provider that has L3.
        seeded = env_bundle(recovery_level="L2", data=[{"path": "db", "sha256": SHA, "mount": "/db", "writable": "seeded"}])
        self.assertEqual("L3", seeded.recovery_level)
        with self.assertRaises(SandboxError) as caught:
            FakeProvider().acquire(seeded)
        self.assertEqual("unsupported_level", caught.exception.reason)
        restored = FakeProvider(allow_l3=True).acquire(seeded)
        self.addCleanup(restored.destroy)
        self.assertEqual(content_for(SHA), restored.exec(["cat", "/db/db"]).stdout, "the seed is there")
        self.assertEqual(0, restored.exec(["write", "/db/db", "changed"]).returncode, "and the seeded state is writable")

    def test_sleep_reports_its_duration_without_sleeping_or_timing_out(self):
        import time
        started = time.monotonic()
        result = self.sandbox.exec(["sleep", "30"], timeout_s=60)
        self.assertLess(time.monotonic() - started, 5.0, "the fake must not actually wait")
        self.assertEqual(30.0, result.duration_s)
        self.assertEqual((0, False), (result.returncode, result.timed_out))

    def test_sleep_longer_than_the_timeout_is_reported_as_a_timeout(self):
        result = self.sandbox.exec(["sleep", "30"], timeout_s=2)
        self.assertTrue(result.timed_out)
        self.assertEqual(124, result.returncode)
        self.assertEqual(2.0, result.duration_s)

    def test_sleep_never_times_out_when_it_fits(self):
        result = self.sandbox.exec(["sleep", "2"], timeout_s=30)
        self.assertFalse(result.timed_out)

    def test_invalid_sleep_argument(self):
        for argv in (["sleep"], ["sleep", "abc"], ["sleep", "-1"]):
            self.assertEqual(2, self.sandbox.exec(argv).returncode, argv)

    def test_fail_exec_names(self):
        provider = FakeProvider(fail_exec_names=["cat"])
        sandbox = provider.acquire(env_bundle())
        self.addCleanup(sandbox.destroy)
        failed = sandbox.exec(["cat", DATA_FILE])
        self.assertEqual((1, "simulated failure: cat"), (failed.returncode, failed.stderr))
        self.assertEqual(0, sandbox.exec(["true"]).returncode, "only the named command fails")

    def test_truncation_is_flagged_and_output_is_cut_to_the_limit(self):
        provider = FakeProvider(max_output_bytes=8)
        sandbox = provider.acquire(env_bundle())
        self.addCleanup(sandbox.destroy)
        result = sandbox.exec(["echo", "x" * 40])
        self.assertTrue(result.truncated)
        self.assertLessEqual(len(result.stdout.encode()) + len(result.stderr.encode()), 8)
        self.assertEqual("xxxxxxxx", result.stdout)
        self.assertFalse(sandbox.exec(["echo", "short"]).truncated)

    def test_exec_is_recorded_for_assertions(self):
        self.sandbox.exec(["true"], timeout_s=5)
        self.assertEqual({"sandbox": self.sandbox.id, "argv": ["true"], "timeout_s": 5.0, "workdir": None, "returncode": 0,
                          "timed_out": False, "truncated": False}, self.provider.execs[-1])
        self.sandbox.exec(["true"], workdir="/tmp")
        self.assertEqual("/tmp", self.provider.execs[-1]["workdir"])

    def test_restore_time_is_configured_per_level_and_default_zero(self):
        provider = FakeProvider(restore_s={"L2": 1.5, RecoveryLevel.L0: 0.25})
        held = [provider.acquire(env_bundle(recovery_level=level)) for level in ("L2", "L0", "L1")]
        for box in held:
            self.addCleanup(box.destroy)
        self.assertEqual([1.5, 0.25, 0.0], [box.restore_s for box in held])
        for bad in ({"L2": -1}, {"L2": True}, {"nope": 1}, {"L2": "x"}):
            with self.assertRaises((ValueError, SandboxError), msg=repr(bad)):
                FakeProvider(restore_s=bad)

    def test_contents_must_match_their_digest(self):
        with self.assertRaises(ValueError):
            FakeProvider(contents={SHA: "not the content"})
        provider = FakeProvider(contents={digest_text("SELECT 1;\n"): "SELECT 1;\n"})
        sandbox = provider.acquire(env_bundle(data=[{"path": "q.sql", "sha256": digest_text("SELECT 1;\n"), "mount": "/q"}]))
        self.addCleanup(sandbox.destroy)
        self.assertEqual("SELECT 1;\n", sandbox.exec(["cat", "/q/q.sql"]).stdout)

    def test_entries_without_a_mount_are_not_seeded_and_guest_path_wins(self):
        env = env_bundle(data=[{"path": "orphan", "sha256": SHA},
                               {"path": "x", "sha256": SHA, "mount": "/m", "guest_path": "/custom/loc"}])
        sandbox = self.provider.acquire(env)
        self.addCleanup(sandbox.destroy)
        self.assertEqual(1, sandbox.exec(["cat", "/m/x"]).returncode)
        self.assertEqual(0, sandbox.exec(["cat", "/custom/loc"]).returncode)

    def test_a_name_already_in_use_is_refused(self):
        with self.assertRaisesRegex(SandboxError, "already in use"):
            self.provider.acquire(env_bundle(), name=self.sandbox.id)
        second = self.provider.acquire(env_bundle(), name="chosen-name")
        self.addCleanup(second.destroy)
        self.assertEqual("chosen-name", second.id)

    def test_exec_on_an_unknown_or_released_sandbox_is_refused(self):
        stranger = FakeProvider().acquire(env_bundle(), name="elsewhere")
        self.addCleanup(stranger.destroy)
        with self.assertRaisesRegex(SandboxError, "not live"):
            self.provider.exec_in(stranger, ["true"], 1.0, None)
        released = self.provider.release(stranger)
        self.assertTrue(released["cleanup_verified"])
        self.assertTrue(self.provider.release(stranger)["already_released"])

    def test_a_registered_handler_adds_a_command_without_a_subprocess(self):
        import base64

        def sh(vm, argv, workdir):
            # The shape runner.sandboxed uses to stage files: sh -c <script> sh <path> <base64>. Stands in for it here.
            if argv[2] == "WRITE" and argv[3] == "sh":
                vm.files[argv[4]] = base64.b64decode(argv[5]).decode("utf-8")
                return 0, "", "", False, None
            return 127, "", "sh: not supported by this handler", False, None

        provider = FakeProvider(handlers={"sh": sh})
        sandbox = provider.acquire(env_bundle())
        self.addCleanup(sandbox.destroy)
        written = sandbox.exec(["sh", "-c", "WRITE", "sh", "/workspace/task.json", base64.b64encode(b"{}").decode()])
        self.assertEqual(0, written.returncode)
        self.assertEqual("{}", sandbox.exec(["cat", "/workspace/task.json"]).stdout)
        self.assertEqual(127, sandbox.exec(["sh", "-c", "anything"]).returncode)
        for bad in ({"sh": "not callable"}, {"": sh}, {1: sh}):
            with self.assertRaises(ValueError, msg=repr(bad)):
                FakeProvider(handlers=bad)
        provider.handlers["true"] = lambda vm, argv, workdir: "not a 5-tuple"
        with self.assertRaisesRegex(SandboxError, "must return"):
            sandbox.exec(["true"])
        provider.handlers["false"] = lambda vm, argv, workdir: (1, "", "", False, None)
        self.assertEqual(1, sandbox.exec(["false"]).returncode, "a handler may replace a built-in")

    def test_simulated_acquisition_failure_counts_nothing(self):
        provider = FakeProvider(acquire_error="node out of memory")
        with self.assertRaisesRegex(SandboxError, "node out of memory"):
            provider.acquire(env_bundle())
        self.assertEqual({"acquires": 0, "releases": 0, "destroyed": 0, "forks": 0, "execs": 0, "live": 0}, provider.counters())


class LeakTests(unittest.TestCase):
    def test_every_acquire_is_tracked_until_released(self):
        provider = FakeProvider()
        held = [provider.acquire(env_bundle(recovery_level="L0")) for _ in range(5)]
        self.assertEqual(sorted(box.id for box in held), provider.live_ids())
        self.assertEqual(5, provider.acquires)
        for box in held[:3]:
            box.destroy()
        self.assertEqual(sorted(box.id for box in held[3:]), provider.live_ids())
        for box in held[3:]:
            box.destroy()
        self.assertEqual([], provider.live_ids())
        self.assertEqual((5, 5, 5), (provider.acquires, provider.releases, provider.destroyed))


if __name__ == "__main__":
    unittest.main()
