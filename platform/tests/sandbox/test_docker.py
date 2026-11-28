"""DockerProvider against a stub platform that records calls.

The stub is NOT Docker. These tests check that the adapter issues the calls the
v0.4.1 contract expects and reports cleanup honestly. They are not evidence about
real containers. STATE = 需节点验证.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unittest

from rsi_harness.core.bundles import TEMPLATE_BEHAVIOURAL_KEYS, EnvBundle
from rsi_harness.core.errors import ContractError, SandboxError
from rsi_harness.sandbox import docker
from rsi_harness.sandbox.docker import STATE, DockerProvider
from rsi_harness.sandbox.levels import RecoveryLevel
from rsi_harness.sandbox.provider import restore_and_probe
from tests.sandbox.common import SHA, digest_text, docker_env


def raw_env(**changes) -> EnvBundle:
    """An EnvBundle built WITHOUT core's validation (`EnvBundle.from_dict`).

    For the checks an adapter must make itself: core refuses these inputs before a bundle
    exists, and the adapter has to refuse them again for a bundle built any other way.
    """
    value = {"id": "nlq-env", "version": "1", "provider": "docker", "template": {"kind": "image", "digest": SHA, "image": "python:3.12-slim"},
             "recovery_level": "L2", "data": (), "probe": ({"argv": ["true"], "stdout_sha256": digest_text("")},),
             "resources": {"cpu_cores": 1.0, "memory_bytes": 268435456}, "network": "none", "ttl_s": 1800, "meta": {}}
    value.update(changes)
    return EnvBundle(**value)


class StubPlatformError(RuntimeError):
    """Stands in for sandbox_platform.common.PlatformError, which must not be imported here."""


class StubPlatform:
    """Records create/execute/destroy/inspect calls and returns contract-shaped dicts."""

    def __init__(self, cleanup_verified=True, omit_cleanup=False, omit_timings=False):
        self.calls = []
        self.cleanup_verified = cleanup_verified
        self.omit_cleanup = omit_cleanup
        self.omit_timings = omit_timings
        self.created: dict[str, dict] = {}
        self.create_error = None
        self.destroy_error = None

    def create(self, spec_path, name=None):
        self.calls.append(("create", str(spec_path), name))
        if self.create_error:
            raise StubPlatformError(self.create_error)
        self.created[name] = json.loads(Path(spec_path).read_text())
        manifest = {"schema_version": 1, "name": name, "allocation": "s" + "0" * 24, "status": "ready"}
        if not self.omit_timings:
            manifest["timings_s"] = {"compose": 0.01, "images": 0.2, "workspace": 0.1, "containers": 0.05,
                                     "ready": 0.02, "total": 0.42}
        return manifest

    def execute(self, name, component, argv, timeout_s=60):
        self.calls.append(("execute", name, component, list(argv), timeout_s))
        return {"returncode": 3, "stdout": "out\n", "stderr": "err\n", "timed_out": False, "truncated": False,
                "session_id": "x", "component": component, "status": "failed", "elapsed_s": 0.25}

    def destroy(self, name):
        self.calls.append(("destroy", name))
        if self.destroy_error:
            raise StubPlatformError(self.destroy_error)
        manifest = {"name": name, "status": "released"}
        if not self.omit_cleanup:
            manifest["cleanup"] = {"verified": self.cleanup_verified, "errors": [] if self.cleanup_verified else ["container: PlatformError"]}
        return manifest

    def inspect(self, name):
        self.calls.append(("inspect", name))
        return {"name": name, "status": "ready", "observed_containers": []}


class DockerAdapterTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="rsi-docker-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.stub = StubPlatform()
        self.provider = DockerProvider(self.stub, "rsi-sandbox", spec_dir=self.dir / "specs")

    def test_state_is_marked_for_node_verification(self):
        self.assertEqual("需节点验证", STATE)
        self.assertIn("NEVER been run", " ".join(docker.__doc__.split()))
        self.assertIn("against real Docker", " ".join(docker.__doc__.split()))

    def test_the_adapter_never_imports_the_old_platform(self):
        self.assertNotIn("sandbox_platform", sys.modules)

    def test_acquire_writes_a_v041_spec_and_calls_create(self):
        sandbox = self.provider.acquire(docker_env(ttl_s=900))
        self.assertEqual([("create", self.stub.calls[0][1], sandbox.id)], self.stub.calls)
        spec_path = Path(self.stub.calls[0][1])
        self.assertTrue(str(spec_path).startswith(str(self.dir / "specs")), "the spec goes under spec_dir")
        spec = json.loads(spec_path.read_text())
        self.assertEqual(1, spec["schema_version"])
        self.assertEqual(sandbox.id, spec["name"])
        self.assertEqual("none", spec["network"])
        self.assertEqual(900, spec["ttl_s"])
        self.assertNotIn("disk_reservation_bytes", spec)
        component = spec["components"][0]
        self.assertEqual({"name": "main", "base": "base.json", "command": ["sleep", "infinity"], "environment": {},
                          "resources": {"cpu_cores": 1.0, "memory_bytes": 268435456}}, component)
        self.assertEqual({"schema_version": 1, "kind": "base", "id": "rsi-sandbox-nlq-env", "version": "1",
                          "image": "python:3.12-slim", "architecture": "native"}, json.loads((spec_path.parent / "base.json").read_text()))
        self.assertIs(RecoveryLevel.L2, sandbox.level)
        self.assertEqual(0.42, sandbox.restore_s, "taken from the platform's timings_s.total")
        self.assertTrue(re.fullmatch(r"[a-z][a-z0-9-]{0,62}", sandbox.id))

    def test_env_fields_map_onto_the_spec(self):
        env = docker_env(
            resources={"cpu_cores": 2, "memory_bytes": 536870912, "pids": 64, "disk_reservation_bytes": 1073741824},
            network="internal", ttl_s=600, meta={"workdir": "/work", "user": "1000:1000"},
            template={"kind": "image", "digest": SHA, "image": "python:3.12-slim", "architecture": "arm64",
                      "toolkits": ["/node/assets/tools.json"], "workspace": "/node/assets/ws.json"})
        self.provider.acquire(env, name="chosen")
        spec = self.stub.created["chosen"]
        component = spec["components"][0]
        self.assertEqual({"cpu_cores": 2, "memory_bytes": 536870912, "pids": 64}, component["resources"])
        self.assertEqual("internal", spec["network"])
        self.assertEqual(600, spec["ttl_s"])
        self.assertEqual(1073741824, spec["disk_reservation_bytes"])
        self.assertEqual("/work", component["workdir"])
        self.assertEqual("1000:1000", component["user"])
        self.assertNotIn("volumes", component)
        self.assertEqual(["/node/assets/tools.json"], component["toolkits"])
        self.assertEqual("/node/assets/ws.json", component["workspace"])
        self.assertEqual("arm64", json.loads((Path(self.stub.calls[0][1]).parent / "base.json").read_text())["architecture"])

    def test_writable_data_maps_to_an_owned_named_volume_in_the_spec(self):
        # writable: true is normalised by core to "empty": a fresh writable space, nothing restored.
        env = docker_env(data=[{"path": "state", "sha256": SHA, "mount": "/var/lib/state", "writable": True}])
        self.assertEqual("empty", env.data[0]["writable"])
        spec, _base, unmounted = self.provider.build_spec(env, "writable")
        self.assertEqual([{"name": "data-0", "target": "/var/lib/state"}], spec["components"][0]["volumes"])
        self.assertEqual([], unmounted)

    def test_empty_writable_data_reaches_acquire_at_l1_and_l2(self):
        # An empty writable volume restores no data state, so it needs no L3 and this adapter can acquire it.
        for level, used in (("L1", RecoveryLevel.L1), ("L2", RecoveryLevel.L2)):
            env = docker_env(recovery_level=level, data=[{"path": "state", "sha256": SHA, "mount": "/var/lib/state", "writable": True}])
            self.assertEqual(level, env.recovery_level, "an empty writable space must not be raised to L3")
            sandbox = self.provider.acquire(env)
            self.assertIs(used, sandbox.level)
            self.assertEqual([{"name": "data-0", "target": "/var/lib/state"}], self.stub.created[sandbox.id]["components"][0]["volumes"])
        self.assertEqual(["create", "create"], [call[0] for call in self.stub.calls])

    def test_seeded_data_is_refused_because_restoring_a_data_directory_needs_a_snapshot(self):
        # "seeded" restores a data state for every rollout: core raises it to L3, which is refused by the level rule...
        env = docker_env(recovery_level="L1", data=[{"path": "state", "sha256": SHA, "mount": "/var/lib/state", "writable": "seeded"}])
        self.assertEqual("L3", env.recovery_level)
        with self.assertRaises(SandboxError) as caught:
            self.provider.acquire(env)
        self.assertEqual("unsupported_level", caught.exception.reason)
        self.assertIn("unsupported recovery level L3", str(caught.exception))
        # ...and a bundle built any other way, at a level this adapter has, is refused by name rather than seeded empty.
        with self.assertRaises(SandboxError) as seeded:
            self.provider.acquire(raw_env(data=({"path": "state", "sha256": SHA, "mount": "/var/lib/state", "writable": "seeded"},)))
        self.assertEqual("unsupported", seeded.exception.reason)
        self.assertIn("cannot honour a seeded env data entry", str(seeded.exception))
        self.assertEqual([], self.stub.calls, "nothing was created for either")

    def test_a_published_base_manifest_path_is_used_and_no_base_is_generated(self):
        env = docker_env(template={"kind": "image", "digest": SHA, "base_manifest": "/node/assets/base.json"})
        spec_path = Path(self.provider._write_spec(env, "withbase"))
        self.assertFalse((spec_path.parent / "base.json").exists())
        self.assertEqual("/node/assets/base.json", json.loads(spec_path.read_text())["components"][0]["base"])

    def test_image_or_architecture_together_with_base_manifest_is_refused_not_resolved(self):
        # The manifest is a node path this adapter cannot read, so it cannot confirm the manifest still is that
        # image. Declaring both used to be resolved by silently dropping `image`; it is now refused.
        for template in ({"kind": "image", "digest": SHA, "image": "ignored:1", "base_manifest": "/node/assets/base.json"},
                         {"kind": "image", "digest": SHA, "base_manifest": "/node/assets/base.json", "architecture": "arm64"}):
            with self.assertRaises(SandboxError, msg=repr(template)) as caught:
                self.provider.build_spec(docker_env(template=template), "both")
            self.assertEqual("unsupported", caught.exception.reason)
            self.assertIn("and base_manifest", str(caught.exception))

    def test_exec_maps_onto_platform_execute(self):
        sandbox = self.provider.acquire(docker_env())
        result = sandbox.exec(["python", "-c", "print(1)"], timeout_s=12)
        self.assertEqual(("execute", sandbox.id, "main", ["python", "-c", "print(1)"], 12.0), self.stub.calls[-1])
        self.assertEqual((3, "out\n", "err\n", False, False, 0.25),
                         (result.returncode, result.stdout, result.stderr, result.timed_out, result.truncated, result.duration_s))
        # Without env.meta.workdir nothing can be said about the directory, so even "/" is refused rather than ignored.
        for asked in ("/workspace", "/"):
            with self.assertRaisesRegex(SandboxError, "no per-call workdir \\(asked for " + asked):
                sandbox.exec(["true"], workdir=asked)

    def test_a_workdir_is_accepted_only_when_it_is_the_one_the_sandbox_already_runs_in(self):
        # runner.sandboxed passes workdir=<workspace> on every exec. That is a no-op when it equals env.meta.workdir.
        sandbox = self.provider.acquire(docker_env(meta={"workdir": "/work"}), name="wd")
        sandbox.exec(["true"], workdir="/work")
        sandbox.exec(["true"], workdir="/work/")
        self.assertEqual(2, len([call for call in self.stub.calls if call[0] == "execute"]))
        for asked in ("/", "/work/sub", "/wor"):
            with self.assertRaisesRegex(SandboxError, "this sandbox runs in /work"):
                sandbox.exec(["true"], workdir=asked)
        self.assertEqual(2, len([call for call in self.stub.calls if call[0] == "execute"]), "a refused call never reaches the platform")

    def test_destroy_calls_platform_destroy_and_propagates_verified_true(self):
        sandbox = self.provider.acquire(docker_env())
        result = sandbox.destroy()
        self.assertTrue(result["cleanup_verified"])
        self.assertEqual(("destroy", sandbox.id), self.stub.calls[-1])
        # spec_dir was given explicitly, so the spec stays as evidence: the platform's manifest cites it.
        self.assertTrue(Path(result["spec_dir"], "spec.json").is_file())

    def test_without_an_explicit_spec_dir_the_temporary_spec_is_removed_after_destroy(self):
        provider = DockerProvider(StubPlatform(), "p", allow_readonly_data_unmounted=True)
        sandbox = provider.acquire(docker_env())
        spec_dir = Path(provider._live[sandbox.id]["spec_dir"])
        self.assertTrue((spec_dir / "spec.json").is_file())
        sandbox.destroy()
        self.assertFalse(spec_dir.exists())

    def test_a_create_failure_removes_the_spec_dir_even_though_a_clean_one_is_kept(self):
        self.stub.create_error = "boom"
        with self.assertRaises(SandboxError):
            self.provider.acquire(docker_env())
        self.assertEqual([], list((self.dir / "specs").iterdir()))

    def test_destroy_propagates_verified_false_honestly(self):
        sandbox = DockerProvider(StubPlatform(cleanup_verified=False), "p", spec_dir=self.dir).acquire(docker_env())
        result = sandbox.destroy()
        self.assertFalse(result["cleanup_verified"])
        self.assertEqual(["container: PlatformError"], result["errors"])

    def test_destroy_without_a_cleanup_record_is_not_verified(self):
        sandbox = DockerProvider(StubPlatform(omit_cleanup=True), "p", spec_dir=self.dir).acquire(docker_env())
        self.assertFalse(sandbox.destroy()["cleanup_verified"])

    def test_a_failed_destroy_keeps_the_sandbox_tracked_and_retryable(self):
        stub = StubPlatform()
        stub.destroy_error = "docker daemon unreachable"
        provider = DockerProvider(stub, "p", spec_dir=self.dir)
        sandbox = provider.acquire(docker_env())
        with self.assertRaisesRegex(SandboxError, "docker platform destroy failed: StubPlatformError") as caught:
            sandbox.destroy()
        self.assertEqual(("cleanup_unverified", {"cleanup_verified": False}), (caught.exception.reason, caught.exception.detail),
                         "the reason and the detail agree: the reclaim was attempted and not confirmed")
        self.assertFalse(sandbox.destroyed)
        self.assertIn(sandbox.id, provider._live, "an un-destroyed sandbox must stay tracked")
        self.assertTrue(Path(stub.calls[0][1]).exists(), "the spec dir is kept while the sandbox is still held")
        stub.destroy_error = None
        self.assertTrue(sandbox.destroy()["cleanup_verified"])
        self.assertEqual({}, provider._live)

    def test_a_failed_probe_on_a_sandbox_that_cannot_be_destroyed_is_probe_failed_with_an_unverified_cleanup(self):
        # The stub's execute returns status 3, so the probe ["true"] fails the gate; destroy then raises.
        stub = StubPlatform()
        stub.destroy_error = "docker daemon unreachable"
        provider = DockerProvider(stub, "p", spec_dir=self.dir)
        with self.assertRaises(SandboxError) as caught:
            restore_and_probe(provider, docker_env())
        self.assertEqual(("probe_failed", {"cleanup_verified": False}), (caught.exception.reason, caught.exception.detail))
        self.assertIn("cleanup raised docker platform destroy failed", str(caught.exception))
        self.assertEqual(1, len(provider._live), "the sandbox is still tracked, so a later destroy can be retried")

    def test_a_failed_probe_on_a_sandbox_that_destroys_cleanly_is_probe_failed_with_a_verified_cleanup(self):
        stub = StubPlatform()
        provider = DockerProvider(stub, "p", spec_dir=self.dir)
        with self.assertRaises(SandboxError) as caught:
            restore_and_probe(provider, docker_env())
        self.assertEqual(("probe_failed", {"cleanup_verified": True}), (caught.exception.reason, caught.exception.detail))
        self.assertEqual({}, provider._live)

    def test_platform_errors_become_sandbox_errors_with_the_reason_of_the_call_that_failed(self):
        self.stub.create_error = "sandbox name is already allocated"
        with self.assertRaisesRegex(SandboxError, "docker platform create failed: StubPlatformError: sandbox name") as caught:
            self.provider.acquire(docker_env())
        self.assertEqual("acquire_failed", caught.exception.reason, "nothing was obtained")
        self.assertEqual([], list((self.dir / "specs").iterdir()), "a failed create removes the spec dir")
        self.assertEqual({}, self.provider._live)
        self.stub.create_error = None

        sandbox = self.provider.acquire(docker_env(), name="reasons")
        self.stub.execute = lambda *args: (_ for _ in ()).throw(StubPlatformError("container is gone"))
        with self.assertRaisesRegex(SandboxError, "docker platform execute failed") as failed_exec:
            sandbox.exec(["true"])
        self.assertEqual("guest_failed", failed_exec.exception.reason, "a live sandbox could not run the command")
        self.stub.inspect = lambda name: (_ for _ in ()).throw(StubPlatformError("daemon down"))
        with self.assertRaises(SandboxError) as failed_inspect:
            self.provider.inspect(sandbox)
        self.assertEqual("guest_failed", failed_inspect.exception.reason)
        self.stub.destroy_error = "docker daemon unreachable"
        with self.assertRaises(SandboxError) as failed_destroy:
            sandbox.destroy()
        self.assertEqual("cleanup_unverified", failed_destroy.exception.reason, "cleanup was attempted and not confirmed")
        self.assertEqual({"cleanup_verified": False}, failed_destroy.exception.detail)
        self.assertIn(sandbox.id, self.provider._live)

        with self.assertRaises(SandboxError) as reused:
            self.provider.acquire(docker_env(), name="taken")
            self.provider.acquire(docker_env(), name="taken")
        self.assertEqual("acquire_failed", reused.exception.reason)
        with self.assertRaises(SandboxError) as bad_name:
            self.provider.acquire(docker_env(), name="Upper")
        self.assertEqual("protocol", bad_name.exception.reason, "the caller broke the interface")

    def test_create_returning_nothing_usable_is_refused(self):
        self.stub.create = lambda spec_path, name=None: {"name": "someone-else"}
        with self.assertRaises(SandboxError) as caught:
            self.provider.acquire(docker_env())
        self.assertEqual("acquire_failed", caught.exception.reason)
        self.assertEqual({}, self.provider._live)

    def test_restore_time_is_none_when_the_platform_does_not_report_it(self):
        sandbox = DockerProvider(StubPlatform(omit_timings=True), "p", spec_dir=self.dir).acquire(docker_env())
        self.assertIsNone(sandbox.restore_s, "unmeasured stays None, never 0.0")

    def test_inspect_passes_through(self):
        sandbox = self.provider.acquire(docker_env())
        self.assertEqual("ready", self.provider.inspect(sandbox)["status"])


class DockerRefusalTests(unittest.TestCase):
    """Each refusal is the adapter saying "the v0.4.1 spec cannot express this", not an error to be fixed."""

    def setUp(self):
        self.provider = DockerProvider(StubPlatform(), "p", spec_dir=tempfile.mkdtemp(prefix="rsi-docker-"))
        self.addCleanup(shutil.rmtree, self.provider.spec_root, True)

    def test_levels_are_l1_and_l2_only(self):
        self.assertEqual((RecoveryLevel.L1, RecoveryLevel.L2), self.provider.capabilities().levels)
        self.assertFalse(self.provider.capabilities().snapshot)
        self.assertIsNone(self.provider.capabilities().arch, "only the Docker daemon knows the architecture")
        self.assertIs(RecoveryLevel.L1, self.provider.acquire(docker_env(recovery_level="L0")).level)
        self.assertIs(RecoveryLevel.L2, self.provider.acquire(docker_env(recovery_level="L2")).level)
        with self.assertRaisesRegex(SandboxError, "unsupported recovery level L3"):
            self.provider.acquire(docker_env(recovery_level="L3"))
        with self.assertRaises(SandboxError):
            self.provider.acquire(docker_env(), level="L4")

    def test_read_only_data_is_refused_unless_explicitly_accepted_as_unmounted(self):
        env = docker_env(data=[{"path": "data.db", "sha256": SHA, "mount": "/data"}])
        with self.assertRaisesRegex(SandboxError, "unsupported: 1 read-only env data entry cannot be mounted"):
            self.provider.acquire(env)
        lax = DockerProvider(StubPlatform(), "p", spec_dir=tempfile.mkdtemp(prefix="rsi-docker-"), allow_readonly_data_unmounted=True)
        self.addCleanup(shutil.rmtree, lax.spec_root, True)
        sandbox = lax.acquire(env)
        spec_dir = Path(lax.platform.calls[0][1]).parent
        self.assertNotIn("volumes", json.loads((spec_dir / "spec.json").read_text())["components"][0])
        recorded = json.loads((spec_dir / "data-ro.json").read_text())
        # The recorded entry is core's normalised form: the mode ("writable": false) is part of what the
        # build pipeline must bake in, so it is recorded rather than stripped.
        self.assertEqual([{"path": "data.db", "sha256": SHA, "mount": "/data", "writable": False}], recorded["entries"])

    def test_writable_data_needs_a_safe_absolute_mount(self):
        # An invalid mount is refused by the contract before a bundle exists...
        for mount in ("relative", "/a/../b"):
            with self.assertRaises(ContractError):
                docker_env(data=[{"path": "d", "sha256": SHA, "mount": mount, "writable": True}])
        # ...and by the adapter again for a bundle built any other way. Neither is ever quietly accepted.
        for mount in ("relative", "/a/../b"):
            env = raw_env(data=({"path": "d", "sha256": SHA, "mount": mount, "writable": "empty"},))
            with self.assertRaises(SandboxError) as caught:
                self.provider.build_spec(env, "check")
            self.assertEqual("unsupported", caught.exception.reason)
            self.assertIn("absolute mount path", str(caught.exception))
        # The v0.4.1 rules for volume targets. The root is refused by the contract first...
        with self.assertRaises(ContractError):
            docker_env(data=[{"path": "d", "sha256": SHA, "mount": "/", "writable": True}])
        # ...and by the adapter again for a bundle built any other way; /workspace and overlaps are the adapter's
        # own refusal, in core's vocabulary (an absolute guest path) or the adapter's.
        for mounts, reason in ((["/"], "cannot replace the root"), (["/workspace/data"], "cannot replace the root"),
                               (["/var/lib", "/var/lib/state"], "cannot overlap")):
            entries = [{"path": "d" + str(i), "sha256": SHA, "mount": mount, "writable": True} for i, mount in enumerate(mounts)]
            env = raw_env(data=tuple(entries)) if "/" in mounts else docker_env(data=entries)
            with self.assertRaisesRegex(SandboxError, reason):
                self.provider.build_spec(env, "check")

    def test_workdir_and_user_follow_the_platform_rules(self):
        for meta, reason in (({"workdir": "relative"}, "absolute container path"), ({"workdir": "/a/../b"}, "absolute container path"),
                             ({"user": "root; rm"}, "uid or name"), ({"user": 0}, "uid or name"), ({"user": ""}, "uid or name"),
                             ({"workdirr": "/typo"}, "unsupported env meta keys")):
            with self.assertRaisesRegex(SandboxError, reason):
                self.provider.acquire(docker_env(meta=meta))
        self.provider.acquire(docker_env(meta={"workdir": "/work", "user": "1000:1000"}), name="ok-user")
        component = self.provider.platform.created["ok-user"]["components"][0]
        self.assertEqual(("/work", "1000:1000"), (component["workdir"], component["user"]))

    def test_resources_and_template_are_validated(self):
        cases = [docker_env(resources={"cpu_cores": 1, "memory_bytes": 1, "gpus": 2}),
                 docker_env(resources={"memory_bytes": 1}),
                 docker_env(resources={"cpu_cores": 1}),
                 docker_env(resources={"cpu_cores": 0, "memory_bytes": 1}),
                 docker_env(template={"kind": "image", "digest": SHA}),
                 docker_env(template={"kind": "image", "digest": SHA, "image": "bad image"}),
                 docker_env(template={"kind": "image", "digest": SHA, "image": "x", "architecture": "riscv"})]
        for env in cases:
            with self.assertRaises(SandboxError, msg=repr((env.network, env.resources, env.template))) as caught:
                self.provider.acquire(env)
            self.assertEqual("unsupported", caught.exception.reason)
        self.assertEqual([], self.provider.platform.calls)

    def test_an_external_network_is_a_contract_error_and_is_refused_again_by_the_adapter(self):
        # "external" is not a provider limitation to work around: the contract refuses it before a bundle exists.
        with self.assertRaisesRegex(ContractError, "env network must be none or internal"):
            docker_env(network="external")
        for network in ("external", "", "bridge"):
            with self.assertRaises(SandboxError, msg=network) as caught:
                self.provider.acquire(raw_env(network=network))
            self.assertEqual("unsupported", caught.exception.reason)
            self.assertIn("v0.4.1 accepts none or internal", str(caught.exception))
        self.assertEqual([], self.provider.platform.calls)

    def test_machine_config_is_refused_and_never_skipped(self):
        # Of the behavioural keys the adapter honours five; a container has no machine config to set.
        self.assertEqual(("image", "base_manifest", "toolkits", "workspace", "architecture", "machine_config"),
                         TEMPLATE_BEHAVIOURAL_KEYS)
        for machine_config in ({"vcpu_count": 2}, {}):
            with self.assertRaises(SandboxError, msg=repr(machine_config)) as caught:
                self.provider.acquire(docker_env(template={"kind": "image", "digest": SHA, "image": "x", "machine_config": machine_config}))
            self.assertEqual("unsupported", caught.exception.reason)
            self.assertIn("docker cannot honour env template key(s): machine_config", str(caught.exception))
        self.assertEqual([], self.provider.platform.calls, "refused before anything is created")
        self.assertIn("refuses template.machine_config", " ".join(self.provider.capabilities().notes))

    def test_the_template_digest_is_a_declaration_and_is_not_enforced(self):
        env = docker_env(template={"kind": "image", "digest": SHA, "image": "python:3.12-slim", "built_by": "someone"})
        sandbox = self.provider.acquire(env)
        self.addCleanup(sandbox.destroy)
        self.assertEqual(SHA, self.provider.platform.created[sandbox.id]["components"][0].get("digest", SHA), "nothing checks or rewrites the declared digest")
        self.assertNotIn("built_by", json.dumps(self.provider.platform.created[sandbox.id]), "a descriptive key is ignored, not passed through")

    def test_a_probe_workdir_is_honoured_only_when_it_is_the_sandbox_s_workdir(self):
        # v0.4.1 execute has no workdir parameter. A probe that asks for the sandbox's own directory is a no-op and
        # passes; any other directory is refused by the adapter, and the gate reports it as "probe_failed". It is
        # never quietly dropped, so a probe never runs somewhere other than where it said.
        self.provider.platform.execute = lambda name, component, argv, timeout_s=60: (
            self.provider.platform.calls.append(("execute", name, component, list(argv), timeout_s))
            or {"returncode": 0, "stdout": "", "stderr": "", "timed_out": False, "truncated": False})

        def probing(workdir, timeout_s=None):
            probe = {"argv": ["true"], "stdout_sha256": digest_text("")}
            if workdir is not None:
                probe["workdir"] = workdir
            if timeout_s is not None:
                probe["timeout_s"] = timeout_s
            return docker_env(meta={"workdir": "/work"}, probe=[probe])

        passed = restore_and_probe(self.provider, probing("/work", timeout_s=7), probe_timeout_s=60)
        self.assertTrue(passed.passed)
        self.assertEqual(("/work", 7.0), (passed.checks[0]["workdir"], passed.checks[0]["timeout_s"]))
        self.assertEqual(("execute", passed.sandbox.id, "main", ["true"], 7.0), self.provider.platform.calls[-1],
                         "the probe's own timeout_s replaces the gate default")
        self.assertTrue(passed.sandbox.destroy()["cleanup_verified"])

        unset = restore_and_probe(self.provider, probing(None), probe_timeout_s=3)
        self.assertEqual((None, 3.0), (unset.checks[0]["workdir"], unset.checks[0]["timeout_s"]))
        self.assertEqual(("execute", unset.sandbox.id, "main", ["true"], 3.0), self.provider.platform.calls[-1])
        self.assertTrue(unset.sandbox.destroy()["cleanup_verified"])

        # "/" is not a guest path: refused by the contract for a validated bundle, and by the gate itself, before
        # anything is acquired, for a bundle built any other way. Another directory reaches the adapter and is refused there.
        with self.assertRaises(ContractError):
            probing("/")
        raw = raw_env(meta={"workdir": "/work"}, probe=({"argv": ["true"], "stdout_sha256": digest_text(""), "workdir": "/"},))
        acquires_before = len(self.provider.platform.calls)
        with self.assertRaises(SandboxError) as at_gate:
            restore_and_probe(self.provider, raw)
        self.assertEqual("probe_failed", at_gate.exception.reason)
        self.assertIn("workdir is not an absolute guest path", str(at_gate.exception))
        self.assertEqual(acquires_before, len(self.provider.platform.calls), "refused before anything was created")
        with self.assertRaises(SandboxError) as caught:
            restore_and_probe(self.provider, probing("/elsewhere"))
        self.assertEqual("probe_failed", caught.exception.reason)
        self.assertIn("no per-call workdir (asked for /elsewhere", str(caught.exception))
        self.assertEqual({}, self.provider._live, "each refused sandbox was destroyed before the gate raised")
        self.assertEqual(2, len([call for call in self.provider.platform.calls if call[0] == "execute"]),
                         "a refused workdir never reaches the platform")

    def test_prepare_is_the_unverified_build_pipeline(self):
        with self.assertRaisesRegex(SandboxError, "^not verified: the L4 build pipeline"):
            self.provider.prepare(docker_env())

    def test_names_follow_the_platform_rule(self):
        for bad in ("Upper", "1abc", "a_b", "a" * 64, ""):
            with self.assertRaises(SandboxError, msg=repr(bad)):
                self.provider.acquire(docker_env(), name=bad)

    def test_exec_and_double_release_after_destroy(self):
        sandbox = self.provider.acquire(docker_env())
        sandbox.destroy()
        with self.assertRaisesRegex(SandboxError, "destroyed"):
            sandbox.exec(["true"])
        self.assertTrue(sandbox.destroy()["already_destroyed"])

    def test_needs_a_platform_with_the_four_methods(self):
        with self.assertRaisesRegex(SandboxError, "no create method"):
            DockerProvider(object(), "p")
        almost = type("P", (), {"create": lambda self, *a: None, "destroy": lambda self, n: None, "inspect": lambda self, n: None})()
        with self.assertRaisesRegex(SandboxError, "no execute method"):
            DockerProvider(almost, "p")


if __name__ == "__main__":
    unittest.main()
