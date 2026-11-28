"""The provider interface and the post-restore probe gate, exercised through the fake provider.

These tests prove control flow and failure handling only. The fake simulates timing;
no number here says anything about performance.
"""
from __future__ import annotations

import unittest

from rsi_harness.core.bundles import TEMPLATE_BEHAVIOURAL_KEYS, EnvBundle, guest_location, template_digest
from rsi_harness.core.errors import SandboxError
from rsi_harness.sandbox.fake import FakeProvider, content_for
from rsi_harness.sandbox.levels import RecoveryLevel
from rsi_harness.sandbox.provider import ExecResult, Sandbox, attach_cleanup, gated_restore, guest_path, restore_and_probe
from tests.sandbox.common import SHA, digest_text, env_bundle

DATA_FILE = "/data/data.db"


class GuestLocationTests(unittest.TestCase):
    """Where a data entry appears in the guest is the contract's rule (core.guest_location), applied once."""

    def test_guest_path_is_core_s_guest_location(self):
        entries = [{"path": "data.db", "sha256": SHA, "mount": "/data"},
                   {"path": "store/2026/data.db", "sha256": SHA, "mount": "/data"},
                   {"path": "x", "sha256": SHA, "mount": "/m", "guest_path": "/custom/loc"},
                   {"path": "x", "sha256": SHA, "guest_path": "/only/guest_path"},
                   {"path": "orphan", "sha256": SHA}]
        for entry in entries:
            self.assertEqual(guest_location(entry), guest_path(entry), entry)

    def test_mount_plus_basename_guest_path_wins_unplaced_is_none(self):
        self.assertEqual("/data/data.db", guest_path({"path": "store/2026/data.db", "sha256": SHA, "mount": "/data"}),
                         "the asset's host path is not the guest path: only its basename is")
        self.assertEqual("/custom/loc", guest_path({"path": "x", "sha256": SHA, "mount": "/m", "guest_path": "/custom/loc"}))
        self.assertEqual("/only/guest_path", guest_path({"path": "x", "sha256": SHA, "guest_path": "/only/guest_path"}))
        self.assertIsNone(guest_path({"path": "orphan", "sha256": SHA}))

    def test_the_fake_seeds_where_the_contract_says_and_the_identity_records_it(self):
        env = env_bundle(data=[{"path": "store/2026/data.db", "sha256": SHA, "mount": "/data"}])
        sandbox = FakeProvider().acquire(env)
        self.addCleanup(sandbox.destroy)
        self.assertEqual(content_for(SHA), sandbox.exec(["cat", "/data/data.db"]).stdout)
        self.assertEqual([{"sha256": SHA, "writable": False, "guest": "/data/data.db"}], env.identity["data"])


class LevelSelectionTests(unittest.TestCase):
    def test_uses_lowest_level_at_or_above_the_env_minimum(self):
        provider = FakeProvider()
        self.assertIs(RecoveryLevel.L0, provider.acquire(env_bundle(recovery_level="L0")).level)
        self.assertIs(RecoveryLevel.L1, provider.acquire(env_bundle(recovery_level="L1")).level)
        self.assertIs(RecoveryLevel.L2, provider.acquire(env_bundle(recovery_level="L2")).level)

    def test_refuses_a_level_the_provider_does_not_support(self):
        provider = FakeProvider()
        with self.assertRaises(SandboxError) as caught:
            provider.acquire(env_bundle(recovery_level="L3"))
        self.assertEqual("unsupported_level", caught.exception.reason)
        self.assertIn("unsupported recovery level L3", str(caught.exception))
        self.assertEqual(0, provider.acquires, "the same provider that was asked must not have acquired anything")

    def test_l3_only_when_configured_and_fork_needs_it(self):
        strict, capable = FakeProvider(), FakeProvider(allow_l3=True)
        self.assertEqual([RecoveryLevel.L0, RecoveryLevel.L1, RecoveryLevel.L2], list(strict.capabilities().levels))
        self.assertIs(RecoveryLevel.L3, capable.acquire(env_bundle(recovery_level="L3")).level)
        self.assertTrue(capable.capabilities().fork)
        self.assertFalse(strict.capabilities().fork)

    def test_an_explicit_level_can_raise_the_bar_but_never_lower_it(self):
        provider = FakeProvider(allow_l3=True)
        raised = provider.acquire(env_bundle(recovery_level="L1"), level="L3")
        self.assertIs(RecoveryLevel.L3, raised.level)
        lowered = provider.acquire(env_bundle(recovery_level="L2"), level="L0")
        self.assertIs(RecoveryLevel.L2, lowered.level, "the env's declared minimum must win over a lower request")

    def test_l4_is_refused_even_if_asked_for(self):
        with self.assertRaisesRegex(SandboxError, "build-pipeline only"):
            FakeProvider().acquire(env_bundle(recovery_level="L0"), level="L4")

    def test_seeded_data_needs_l3_and_an_empty_writable_space_stays_at_the_env_s_level(self):
        seeded = env_bundle(recovery_level="L0", data=[{"path": "d", "sha256": SHA, "mount": "/d", "writable": "seeded"}])
        self.assertEqual("L3", seeded.recovery_level, "core raises an env with a seeded data directory to L3")
        with self.assertRaises(SandboxError) as caught:
            FakeProvider().acquire(seeded)
        self.assertEqual("unsupported_level", caught.exception.reason)
        held = FakeProvider(allow_l3=True).acquire(seeded)
        self.addCleanup(held.destroy)
        self.assertIs(RecoveryLevel.L3, held.level)

        empty = env_bundle(recovery_level="L0", data=[{"path": "d", "sha256": SHA, "mount": "/d", "writable": "empty"}])
        self.assertEqual("L0", empty.recovery_level, "an empty writable space restores nothing, so it needs no L3")
        fresh = FakeProvider().acquire(empty)
        self.addCleanup(fresh.destroy)
        self.assertIs(RecoveryLevel.L0, fresh.level)


class TemplateKeyRuleTests(unittest.TestCase):
    """core.TEMPLATE_BEHAVIOURAL_KEYS are honoured or refused. The fake honours none, so it refuses all."""

    def test_a_behavioural_template_key_is_refused_never_skipped(self):
        for key in TEMPLATE_BEHAVIOURAL_KEYS:
            provider = FakeProvider()
            with self.assertRaises(SandboxError, msg=key) as caught:
                provider.acquire(env_bundle(template={"kind": "x", "digest": SHA, key: "something"}))
            self.assertEqual("unsupported", caught.exception.reason, key)
            self.assertIn("fake cannot honour env template key(s): " + key, str(caught.exception))
            self.assertEqual(0, provider.acquires, "refused before anything is acquired")

    def test_all_skipped_keys_are_named_in_core_s_order(self):
        env = env_bundle(template={"digest": SHA, "machine_config": {}, "image": "x", "architecture": "amd64"})
        with self.assertRaisesRegex(SandboxError, "cannot honour env template key\\(s\\): image, architecture, machine_config"):
            FakeProvider().acquire(env)

    def test_descriptive_keys_are_ignored_and_the_digest_is_not_checked(self):
        env = env_bundle(template={"kind": "snapshot", "digest": SHA, "built_at": "yesterday", "note": "not a constraint"})
        sandbox = FakeProvider().acquire(env)
        self.addCleanup(sandbox.destroy)
        self.assertNotEqual(template_digest(env.template), SHA, "the digest here is a declaration nobody verifies")


class SandboxHandleTests(unittest.TestCase):
    def setUp(self):
        self.provider = FakeProvider()
        self.sandbox = self.provider.acquire(env_bundle())

    def test_exec_validates_argv_and_timeout(self):
        for argv in ([], ["true", 1], [""], ["a\x00b"], "true"):
            with self.assertRaises(SandboxError, msg=repr(argv)):
                self.sandbox.exec(argv)
        for timeout in (0, -1, True, float("inf"), float("nan"), "60"):
            with self.assertRaises(SandboxError, msg=repr(timeout)):
                self.sandbox.exec(["true"], timeout_s=timeout)
        self.assertIsInstance(self.sandbox.exec(["true"], timeout_s=1), ExecResult)

    def test_exec_after_destroy_is_refused(self):
        self.sandbox.destroy()
        with self.assertRaisesRegex(SandboxError, "destroyed"):
            self.sandbox.exec(["true"])

    def test_destroy_is_idempotent_and_reports_the_first_result(self):
        first = self.sandbox.destroy()
        self.assertTrue(first["cleanup_verified"])
        second = self.sandbox.destroy()
        self.assertTrue(second["already_destroyed"])
        self.assertTrue(second["cleanup_verified"])
        self.assertEqual((1, 1, 1), (self.provider.acquires, self.provider.releases, self.provider.destroyed))
        self.assertEqual([], self.provider.live_ids())

    def test_cleanup_is_not_claimed_verified_when_the_provider_did_not_verify(self):
        leaking = FakeProvider(fail_release=True)
        sandbox = leaking.acquire(env_bundle())
        result = sandbox.destroy()
        self.assertFalse(result["cleanup_verified"])
        self.assertEqual([sandbox.id], leaking.live_ids(), "a failed cleanup must stay visible, not disappear")
        self.assertEqual(0, leaking.destroyed)

    def test_a_release_that_answers_with_nothing_usable_is_an_unverified_cleanup(self):
        class Broken(FakeProvider):
            def release(self, sandbox):
                return "gone, trust me"

        provider = Broken()
        sandbox = provider.acquire(env_bundle())
        with self.assertRaises(SandboxError) as caught:
            sandbox.destroy()
        self.assertEqual("protocol", caught.exception.reason)
        self.assertEqual({"cleanup_verified": False}, caught.exception.detail, "the provider was asked and did not confirm")
        self.assertFalse(sandbox.destroyed, "so the handle does not claim it was destroyed either")
        self.assertIsNone(sandbox.to_dict()["cleanup_verified"], "and it has no cleanup result to report")

    def test_snapshot_and_fork_refuse_when_capabilities_say_no(self):
        with self.assertRaisesRegex(SandboxError, "^unsupported: provider fake cannot snapshot"):
            self.sandbox.snapshot()
        with self.assertRaisesRegex(SandboxError, "^unsupported: provider fake cannot fork"):
            self.sandbox.fork()

    def test_fork_when_supported_gives_an_independent_copy(self):
        provider = FakeProvider(allow_l3=True)
        parent = provider.acquire(env_bundle())
        parent.exec(["write", "/tmp/note", "parent"])
        child = parent.fork()
        self.assertIs(RecoveryLevel.L3, child.level)
        child.exec(["write", "/tmp/note", "child"])
        self.assertEqual("parent", parent.exec(["cat", "/tmp/note"]).stdout)
        self.assertEqual("child", child.exec(["cat", "/tmp/note"]).stdout)
        self.assertEqual(sorted([parent.id, child.id]), provider.live_ids())

    def test_to_dict_uses_core_level_strings(self):
        data = self.sandbox.to_dict()
        self.assertEqual("L2", data["level"])
        self.assertEqual("fake", data["provider"])
        self.assertEqual(env_bundle().digest, data["env_digest"])
        self.assertIsNone(data["cleanup_verified"])


class ProbeGateTests(unittest.TestCase):
    def test_passes_on_a_clean_restore(self):
        provider = FakeProvider(restore_s={"L2": 1.5})
        result = restore_and_probe(provider, env_bundle())
        self.assertTrue(result.passed)
        self.assertIs(RecoveryLevel.L2, result.level_used)
        self.assertEqual(1.5, result.restore_s, "reported by the fake; a configured number, not a measurement")
        check = result.checks[0]
        self.assertEqual(["cat", DATA_FILE], check["argv"])
        self.assertEqual(digest_text(content_for(SHA)), check["actual_sha256"])
        self.assertEqual(check["expected_sha256"], check["actual_sha256"])
        self.assertTrue(check["passed"])
        self.assertEqual("L2", result.to_dict()["level_used"])

    def test_a_passing_restore_hands_the_live_sandbox_to_the_caller(self):
        provider = FakeProvider()
        result = restore_and_probe(provider, env_bundle())
        self.assertIsInstance(result.sandbox, Sandbox)
        self.assertFalse(result.sandbox.destroyed)
        self.assertEqual([result.sandbox.id], provider.live_ids())
        self.assertEqual(result.sandbox.id, result.to_dict()["sandbox_id"])
        self.assertEqual("hello\n", result.sandbox.exec(["echo", "hello"]).stdout)
        self.assertTrue(result.sandbox.destroy()["cleanup_verified"])
        self.assertEqual([], provider.live_ids())

    def test_every_probe_runs_and_all_must_pass(self):
        env = env_bundle(probe=[{"argv": ["true"], "stdout_sha256": digest_text("")},
                                {"argv": ["cat", DATA_FILE], "stdout_sha256": digest_text("not the content")}])
        with self.assertRaises(SandboxError):
            restore_and_probe(FakeProvider(), env)

    def test_catches_restore_drift_and_destroys_the_sandbox(self):
        provider = FakeProvider(restore_drift={DATA_FILE: "tampered"})
        with self.assertRaisesRegex(SandboxError, "^post-restore probe failed"):
            restore_and_probe(provider, env_bundle())
        self.assertEqual([], provider.live_ids(), "the drifted sandbox must not be left behind")
        self.assertEqual((1, 1, 1), (provider.acquires, provider.releases, provider.destroyed))

    def test_a_drifted_restore_whose_cleanup_succeeds_says_so_in_detail(self):
        # The reason names the cause; the detail names what became of the sandbox. A caller reads
        # `detail["cleanup_verified"]`, never the `cleanup_verified=true` in the message.
        provider = FakeProvider(restore_drift={DATA_FILE: "tampered"})
        with self.assertRaises(SandboxError) as caught:
            restore_and_probe(provider, env_bundle())
        self.assertEqual(("probe_failed", {"cleanup_verified": True}), (caught.exception.reason, caught.exception.detail))
        self.assertIs(True, caught.exception.detail["cleanup_verified"])
        self.assertIn("cleanup_verified=true", str(caught.exception), "the message keeps saying it for people")
        self.assertEqual([], provider.live_ids())

    def test_a_drifted_restore_whose_cleanup_cannot_be_confirmed_says_so_in_detail(self):
        provider = FakeProvider(restore_drift={DATA_FILE: "tampered"}, fail_release=True)
        with self.assertRaises(SandboxError) as caught:
            restore_and_probe(provider, env_bundle())
        self.assertEqual(("probe_failed", {"cleanup_verified": False}), (caught.exception.reason, caught.exception.detail),
                         "the probe failure keeps its reason; the unconfirmed cleanup is a fact about it")
        self.assertIn("cleanup_verified=false", str(caught.exception))
        self.assertEqual(1, len(provider.live_ids()), "and it is true: the sandbox is still held")

    def test_nothing_held_means_no_cleanup_fact_rather_than_a_false_one(self):
        # Absent = nothing was ever held; False = held, released, not confirmed. The runner records the first as None.
        provider = FakeProvider()
        # Built directly: EnvBundle.from_dict refuses "/" as a probe workdir before a bundle exists.
        at_gate = EnvBundle("raw", "1", "fake", {"digest": SHA}, "L2", (),
                            ({"argv": ["true"], "stdout_sha256": digest_text(""), "workdir": "/"},), {}, "none", 3600, {})
        for refused in (env_bundle(probe=[]), at_gate):
            with self.assertRaises(SandboxError) as caught:
                restore_and_probe(provider, refused)
            self.assertEqual("probe_failed", caught.exception.reason)
            self.assertIsNone(caught.exception.detail)
        self.assertEqual(0, provider.acquires)

    def test_drift_only_on_selected_acquires_is_caught_there_and_not_elsewhere(self):
        provider = FakeProvider(restore_drift={DATA_FILE: "tampered"}, drift_on_acquires={2})
        first = restore_and_probe(provider, env_bundle())
        self.assertTrue(first.passed)
        self.assertEqual([first.sandbox.id], provider.live_ids(), "a passing sandbox is held until the caller destroys it")
        self.assertTrue(first.sandbox.destroy()["cleanup_verified"])
        with self.assertRaisesRegex(SandboxError, "post-restore probe failed"):
            restore_and_probe(provider, env_bundle())
        self.assertEqual([], provider.live_ids())

    def test_a_probe_whose_command_fails_does_not_verify_anything(self):
        env = env_bundle(probe=[{"argv": ["false"], "stdout_sha256": digest_text("")}])
        with self.assertRaisesRegex(SandboxError, "post-restore probe failed"):
            restore_and_probe(FakeProvider(), env)

    def test_a_probe_that_times_out_is_a_failure(self):
        env = env_bundle(probe=[{"argv": ["sleep", "30"], "stdout_sha256": digest_text("")}])
        with self.assertRaisesRegex(SandboxError, "post-restore probe failed"):
            restore_and_probe(FakeProvider(), env, probe_timeout_s=1)

    def test_a_probe_s_own_timeout_s_replaces_the_gate_default_in_both_directions(self):
        slow = env_bundle(probe=[{"argv": ["sleep", "30"], "stdout_sha256": digest_text(""), "timeout_s": 0.5}])
        provider = FakeProvider()
        with self.assertRaises(SandboxError) as caught:
            restore_and_probe(provider, slow, probe_timeout_s=60)
        self.assertEqual("probe_failed", caught.exception.reason)
        self.assertEqual(0.5, provider.execs[-1]["timeout_s"], "the probe's limit wins over a longer gate default")
        quick = env_bundle(probe=[{"argv": ["true"], "stdout_sha256": digest_text(""), "timeout_s": 5}])
        provider = FakeProvider()
        result = restore_and_probe(provider, quick, probe_timeout_s=0.001)
        self.assertTrue(result.passed, "and over a shorter one")
        self.assertEqual((5.0, None), (result.checks[0]["timeout_s"], result.checks[0]["workdir"]))

    def test_a_probe_workdir_is_passed_to_exec_only_when_the_probe_sets_one(self):
        provider = FakeProvider()
        unset = restore_and_probe(provider, env_bundle())
        self.assertIsNone(provider.execs[-1]["workdir"], "no workdir in the probe: none is passed")
        self.assertIsNone(unset.checks[0]["workdir"])
        self.assertTrue(unset.sandbox.destroy()["cleanup_verified"])
        placed = env_bundle(probe=[{"argv": ["cat", DATA_FILE], "stdout_sha256": digest_text(content_for(SHA)), "workdir": "/data"}])
        result = restore_and_probe(provider, placed)
        self.assertTrue(result.passed)
        self.assertEqual("/data", provider.execs[-1]["workdir"])
        self.assertEqual("/data", result.checks[0]["workdir"])

    def test_a_provider_that_refuses_the_workdir_fails_the_gate_instead_of_ignoring_it(self):
        class NoWorkdir(FakeProvider):
            def exec_in(self, sandbox, argv, timeout_s, workdir):
                if workdir is not None:
                    raise SandboxError("unsupported: this provider has no per-call workdir", "unsupported")
                return super().exec_in(sandbox, argv, timeout_s, workdir)

        provider = NoWorkdir()
        env = env_bundle(probe=[{"argv": ["cat", DATA_FILE], "stdout_sha256": digest_text(content_for(SHA)), "workdir": "/data"}])
        with self.assertRaises(SandboxError) as caught:
            restore_and_probe(provider, env)
        self.assertEqual("probe_failed", caught.exception.reason, "the gate reports the refusal as a failed probe")
        self.assertIn("no per-call workdir", str(caught.exception))
        self.assertEqual([], provider.live_ids(), "and the sandbox is destroyed first")

    def test_an_unusable_probe_workdir_or_timeout_is_refused_before_anything_is_acquired(self):
        for field, value in (("workdir", "relative"), ("workdir", "/"), ("workdir", "/a/../b"), ("timeout_s", 0), ("timeout_s", True),
                             ("timeout_s", float("inf")), ("timeout_s", "5")):
            probe = dict({"argv": ["true"], "stdout_sha256": digest_text("")}, **{field: value})
            # Built directly: EnvBundle.from_dict refuses these before a bundle exists.
            env = EnvBundle("raw", "1", "fake", {"digest": SHA}, "L2", (), (probe,), {}, "none", 3600, {})
            provider = FakeProvider()
            with self.assertRaises(SandboxError, msg=repr((field, value))) as caught:
                restore_and_probe(provider, env)
            self.assertEqual("probe_failed", caught.exception.reason)
            self.assertEqual(0, provider.acquires)
        with self.assertRaises(SandboxError) as bad_default:
            restore_and_probe(FakeProvider(), env_bundle(), probe_timeout_s=0)
        self.assertEqual("protocol", bad_default.exception.reason, "a bad gate argument is the caller's mistake, not a failed probe")

    def test_missing_probe_digest_is_refused_before_anything_is_acquired(self):
        env = EnvBundle("raw", "1", "fake", {"digest": SHA}, "L2", (), ({"argv": ["true"]},), {}, "none", 3600, {})
        provider = FakeProvider()
        with self.assertRaisesRegex(SandboxError, "without stdout_sha256"):
            restore_and_probe(provider, env)
        self.assertEqual(0, provider.acquires)

    def test_an_env_with_no_probe_is_not_accepted_as_verified(self):
        provider = FakeProvider()
        with self.assertRaisesRegex(SandboxError, "declares no probe"):
            restore_and_probe(provider, env_bundle(probe=[]))
        self.assertEqual(0, provider.acquires)
        self.assertTrue(restore_and_probe(provider, env_bundle(probe=[]), require_probe=False).passed)

    def test_an_unrunnable_probe_command_fails_the_gate_and_cleans_up(self):
        env = env_bundle(probe=[{"argv": ["rm", "-rf", "/"], "stdout_sha256": digest_text("")}])
        provider = FakeProvider()
        with self.assertRaisesRegex(SandboxError, "post-restore probe failed.*unsupported"):
            restore_and_probe(provider, env)
        self.assertEqual([], provider.live_ids())

    def test_acquisition_failure_is_not_disguised_as_a_probe_failure(self):
        provider = FakeProvider(acquire_error="simulated acquire failure")
        with self.assertRaisesRegex(SandboxError, "^simulated acquire failure$") as caught:
            restore_and_probe(provider, env_bundle())
        self.assertIsNone(caught.exception.detail, "nothing was held, so there is no cleanup to report")

    def test_reports_unverified_cleanup_when_probe_and_cleanup_both_fail(self):
        provider = FakeProvider(restore_drift={DATA_FILE: "x"}, fail_release=True)
        with self.assertRaisesRegex(SandboxError, r"post-restore probe failed.*cleanup_verified=false") as caught:
            restore_and_probe(provider, env_bundle())
        self.assertIs(False, caught.exception.detail["cleanup_verified"])
        self.assertEqual(1, len(provider.live_ids()))

    def test_a_crash_inside_the_gate_still_releases_the_sandbox_and_keeps_the_cause(self):
        class Buggy(FakeProvider):
            def exec_in(self, sandbox, argv, timeout_s, workdir):
                raise RuntimeError("bug in provider")

        provider = Buggy()
        with self.assertRaisesRegex(SandboxError, "post-restore probe failed: RuntimeError") as caught:
            restore_and_probe(provider, env_bundle())
        self.assertIs(True, caught.exception.detail["cleanup_verified"], "the sandbox was released after all")
        self.assertIsInstance(caught.exception.__cause__, RuntimeError)
        self.assertEqual([], provider.live_ids())

    def test_gated_restore_fits_a_restore_env_level_injection_point(self):
        # runner.SandboxedWorkload takes `restore(env, level) -> Sandbox`; this is that shape, with the gate inside.
        provider = FakeProvider(restore_drift={DATA_FILE: "tampered"}, drift_on_acquires={2})
        restore = gated_restore(provider)
        sandbox = restore(env_bundle(), None)
        self.assertIsInstance(sandbox, Sandbox)
        self.assertEqual([sandbox.id], provider.live_ids())
        with self.assertRaisesRegex(SandboxError, "post-restore probe failed"):
            restore(env_bundle(), None)
        self.assertEqual([sandbox.id], provider.live_ids(), "the drifted sandbox was destroyed; the first one is still held")
        self.assertTrue(sandbox.destroy()["cleanup_verified"])

    def test_a_crash_in_cleanup_does_not_hide_the_probe_failure(self):
        class BuggyCleanup(FakeProvider):
            def release(self, sandbox):
                raise OSError("supervisor vanished")

        provider = BuggyCleanup(restore_drift={DATA_FILE: "tampered"})
        with self.assertRaisesRegex(SandboxError, r"post-restore probe failed.*cleanup raised OSError: supervisor vanished; cleanup_verified=false") as caught:
            restore_and_probe(provider, env_bundle())
        self.assertIs(False, caught.exception.detail["cleanup_verified"], "a cleanup that raised is not a verified one")

    def test_an_interrupt_keeps_its_type_but_still_releases(self):
        class Interrupted(FakeProvider):
            def exec_in(self, sandbox, argv, timeout_s, workdir):
                raise KeyboardInterrupt

        provider = Interrupted()
        with self.assertRaises(KeyboardInterrupt) as caught:
            restore_and_probe(provider, env_bundle())
        self.assertNotIsInstance(caught.exception, SandboxError)
        self.assertEqual([], provider.live_ids())
        # Known limit, pinned by RERAISED in test_reasons.py: an interrupt is not ours to annotate, so the
        # outcome of this release cannot be put on it. Here it succeeded; a caller cannot tell from the exception.

    def test_a_raising_release_during_the_interrupt_cleanup_is_still_not_the_exception(self):
        class Interrupted(FakeProvider):
            def exec_in(self, sandbox, argv, timeout_s, workdir):
                raise KeyboardInterrupt

            def release(self, sandbox):
                raise OSError("supervisor vanished")

        provider = Interrupted()
        with self.assertRaises(KeyboardInterrupt):
            restore_and_probe(provider, env_bundle())
        self.assertEqual(1, len(provider.live_ids()), "the operator's interrupt is not replaced by the cleanup failure")

    def test_non_env_input_is_refused(self):
        with self.assertRaisesRegex(SandboxError, "needs an EnvBundle"):
            restore_and_probe(FakeProvider(), {"id": "not-an-env"})


class AttachCleanupTests(unittest.TestCase):
    """The one place a cleanup-after-failure result is put on an error that is already raised (Firecracker)."""

    def test_it_adds_the_fact_and_keeps_what_is_already_there(self):
        error = SandboxError("half-restored", "acquire_failed", {"snapshot_sha256": SHA})
        attach_cleanup(error, True)
        self.assertEqual({"snapshot_sha256": SHA, "cleanup_verified": True}, error.detail)
        attach_cleanup(error, False)
        self.assertIs(False, error.detail["cleanup_verified"])

    def test_it_leaves_an_exception_that_is_not_ours_alone(self):
        error = SandboxError("x", "acquire_failed")
        attach_cleanup(error, None)  # whatever the helper returned: only a confirmed True counts as verified
        self.assertIs(False, error.detail["cleanup_verified"])
        interrupt = KeyboardInterrupt()
        attach_cleanup(interrupt, False)
        self.assertFalse(hasattr(interrupt, "detail"))
        bug = RuntimeError("provider bug")
        attach_cleanup(bug, True)
        self.assertFalse(hasattr(bug, "detail"))


class AbcTests(unittest.TestCase):
    def test_default_provider_refuses_snapshot_fork_and_prepare(self):
        class Minimal(FakeProvider):
            pass

        minimal = Minimal(allow_l3=True)
        sandbox = minimal.acquire(env_bundle())
        self.assertTrue(minimal.capabilities().fork)
        forked = sandbox.fork()
        self.assertIsInstance(forked, Sandbox)
        with self.assertRaisesRegex(SandboxError, "cannot snapshot"):
            minimal.snapshot(sandbox)

    def test_base_prepare_is_not_verified(self):
        from rsi_harness.sandbox.provider import SandboxProvider

        class NoPipeline(FakeProvider):
            prepare = SandboxProvider.prepare

        with self.assertRaisesRegex(SandboxError, "not verified"):
            NoPipeline().prepare(env_bundle())


if __name__ == "__main__":
    unittest.main()
