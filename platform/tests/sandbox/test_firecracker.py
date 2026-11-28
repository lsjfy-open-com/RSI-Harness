"""FirecrackerProvider against an in-memory fake of the API socket.

The fake is NOT Firecracker. These tests check the request sequence, the
snapshot/host compatibility refusal and the cleanup accounting. They say nothing
about whether a microVM boots or how long a restore takes. No test opens a socket:
`socket.socket` is patched to raise for the whole module. STATE = 需节点验证.
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlparse

from rsi_harness.core.errors import SandboxError
from rsi_harness.sandbox import firecracker
from rsi_harness.sandbox.docker import STATE as DOCKER_STATE
from rsi_harness.sandbox.firecracker import STATE, ExecTransport, FirecrackerProvider, VsockExecTransport
from rsi_harness.sandbox.levels import RecoveryLevel
from rsi_harness.sandbox.provider import restore_and_probe
from tests.sandbox.common import SHA, digest_text, env_bundle

MEM = 2147483648  # 2048 MiB


class FakeResponse:
    def __init__(self, status, body=b""):
        self.status, self._body = status, body

    def read(self):
        return self._body


def _json(status, value):
    return FakeResponse(status, json.dumps(value).encode())


class FakeConnection:
    """Has exactly the surface `http.client.HTTPConnection` exposes to the provider."""

    def __init__(self, api, socket_path):
        self.api, self.socket_path, self.closed = api, socket_path, False

    def request(self, method, path, body=None, headers=None):
        self._pending = (method, path, body, dict(headers or {}))

    def getresponse(self):
        method, path, body, headers = self._pending
        if isinstance(body, (bytes, bytearray)):
            self.received_json_header = headers.get("Content-Type") == "application/json"
            body = json.loads(body)
        return self.api.handle(self.socket_path, method, path, body, headers)

    def close(self):
        self.closed = True


class FakeFirecrackerAPI:
    """A state machine for the few routes the provider uses. Stands in for the VMM process."""

    def __init__(self, fail=None):
        self.vms: dict[str, dict] = {}
        self.calls: list[tuple] = []
        self.fail = dict(fail or {})

    def connect(self, socket_path):
        self.vms.setdefault(socket_path, {"state": "Not started", "boot": False})
        Path(socket_path).parent.mkdir(parents=True, exist_ok=True)
        Path(socket_path).touch()  # the socket file existing stands in for "the VMM process is up"
        return FakeConnection(self, socket_path)

    def handle(self, socket_path, method, path, body, headers):
        vm = self.vms[socket_path]
        route = (method, path.split("?")[0])
        self.calls.append((socket_path, method, path, body))
        if route in self.fail:
            return _json(self.fail[route], {"error": "simulated failure"})
        if route == ("GET", "/"):
            return _json(200, [{"id": socket_path, "state": vm["state"]}])
        if route == ("PUT", "/boot-source"):
            vm["boot"] = True
        elif route == ("PUT", "/actions/start"):
            if vm["state"] != "Not started" or not vm["boot"]:
                return _json(400, {"error": "not configured"})
            vm["state"] = "Running"
        elif route == ("PATCH", "/vm"):
            vm["state"] = body["state"]
        elif route in (("PUT", "/snapshot/create"), ("GET", "/snapshot/create")):
            if vm["state"] != "Paused":
                return _json(400, {"error": "VM must be paused"})
            fields = body if route[0] == "PUT" else {key: value[0] for key, value in parse_qs(urlparse(path).query).items()}
            for key in ("snapshot_path", "mem_file_path"):
                Path(fields[key]).parent.mkdir(parents=True, exist_ok=True)
                Path(fields[key]).write_bytes(b"\0" * 16)
        elif route == ("PUT", "/snapshot/load"):
            if vm["state"] != "Not started":
                return _json(400, {"error": "already configured"})
            if not Path(body["snapshot_path"]).is_file() or not Path(body["mem_backend"]["backend_path"]).is_file():
                return _json(400, {"error": "file not found"})
            vm["state"] = "Paused"
        elif route == ("PUT", "/actions/resume"):
            if vm["state"] != "Paused":
                return _json(400, {"error": "not paused"})
            vm["state"] = "Running"
        elif method in ("PUT", "PATCH") and Path(path).parts[1] in ("drives", "machine-config", "vsock", "network-interfaces"):
            pass
        else:
            return _json(404, {"error": "unknown route " + method + " " + path})
        return FakeResponse(204)


class FakeSupervisor:
    def __init__(self, terminate_result=True, remove_socket=True):
        self.rootfs, self.terminated = [], []
        self.terminate_result, self.remove_socket = terminate_result, remove_socket

    def rootfs_for(self, name, template):
        self.rootfs.append(name)
        return "/vm/" + name + ".rootfs"

    def terminate(self, name, socket_path, rootfs_path):
        self.terminated.append((name, socket_path, rootfs_path))
        if self.terminate_result and self.remove_socket:
            Path(socket_path).unlink(missing_ok=True)
        return self.terminate_result


class FakeTransport:
    def __init__(self, ready=True):
        self.ready_result, self.ready_calls, self.execs = ready, [], []

    def ready(self, name, timeout_s):
        self.ready_calls.append(name)
        return self.ready_result

    def exec(self, name, argv, timeout_s):
        self.execs.append((name, list(argv), timeout_s))
        return 7, "out\n", "err", False, False


def host_runner(cpu_model="Intel(R) Xeon(R) Platinum 8375C", arch="x86_64", kernel="6.8.0-40-generic"):
    """Answers like a Linux node for the commands inventory.host_identity issues. cpu_model=None: unreadable."""
    cpuinfo = (0, "processor\t: 0\nmodel name\t: " + cpu_model + "\n", "") if cpu_model else (1, "", "Permission denied")
    table = {("uname", "-m"): (0, arch + "\n", ""), ("uname", "-r"): (0, kernel + "\n", ""),
             ("cat", "--", "/proc/cpuinfo"): cpuinfo}

    def run(argv):
        return table.get(tuple(argv), (127, "", "not found"))

    return run


class NoSocketsMixin:
    def setUp(self):
        super().setUp()
        patcher = mock.patch("socket.socket", side_effect=AssertionError("tests must not open a socket"))
        patcher.start()
        self.addCleanup(patcher.stop)


class FirecrackerTests(NoSocketsMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.dir = Path(tempfile.mkdtemp(prefix="rsi-fc-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.api = FakeFirecrackerAPI()
        self.supervisor = FakeSupervisor()
        self.transport = FakeTransport()
        self.runner = host_runner()
        self.kernel = self.dir / "vmlinux"
        self.kernel.write_bytes(b"kernel")
        self.rootfs = self.dir / "rootfs.ext4"
        self.rootfs.write_bytes(b"rootfs")
        self.env = env_bundle(provider="firecracker", resources={"cpu_cores": 2, "memory_bytes": MEM},
                              probe=[{"argv": ["true"], "stdout_sha256": digest_text("")}])

    def provider(self, **changes):
        options = {"exec_transport": self.transport, "connection_factory": self.api.connect, "supervisor": self.supervisor,
                   "runner": self.runner, "firecracker_version": "1.7.0"}
        options.update(changes)
        return FirecrackerProvider(str(self.dir / "{name}.sock"), self.kernel, self.rootfs, template_dir=self.dir / "templates", **options)

    def routes(self):
        return [(method, path.split("?")[0]) for _, method, path, _ in self.api.calls]

    def test_state_is_marked_and_both_providers_agree(self):
        self.assertEqual("需节点验证", STATE)
        self.assertEqual(DOCKER_STATE, STATE)
        self.assertIn("NEVER run against a", " ".join(firecracker.__doc__.split()))
        self.assertIn("real Firecracker, KVM or Linux host", " ".join(firecracker.__doc__.split()))

    def test_capabilities(self):
        caps = self.provider().capabilities()
        self.assertEqual((RecoveryLevel.L2,), caps.levels)
        self.assertFalse(caps.snapshot)
        self.assertFalse(caps.fork)
        self.assertEqual("x86_64", caps.arch)
        self.assertIn(STATE, " ".join(caps.notes))

    def test_prepare_boots_waits_for_the_guest_and_snapshots_once(self):
        provider = self.provider(vsock_uds_template=str(self.dir / "vsock-{name}.sock"), tap_device="tap0")
        template = provider.prepare(self.env)
        self.assertEqual([("PUT", "/boot-source"), ("PUT", "/drives/rootfs"), ("PUT", "/machine-config"), ("PUT", "/vsock"),
                          ("PUT", "/network-interfaces/eth0"), ("PUT", "/actions/start"), ("GET", "/"),
                          ("PATCH", "/vm"), ("PUT", "/snapshot/create")], self.routes())
        template_socket = str(self.dir / ("template-" + self.env.digest[:12] + ".sock"))
        self.assertEqual({template_socket}, {socket for socket, _, _, _ in self.api.calls}, "every call goes to the template's own socket")
        by_route = {(method, path.split("?")[0]): body for _, method, path, body in self.api.calls}
        self.assertEqual({"vcpu_count": 2, "mem_size_mib": 2048, "smt": False}, by_route[("PUT", "/machine-config")])
        self.assertEqual({"drive_id": "rootfs", "path_on_host": str(self.rootfs), "is_root_device": True, "is_read_only": False},
                         by_route[("PUT", "/drives/rootfs")])
        self.assertEqual({"kernel_image_path": str(self.kernel)}, by_route[("PUT", "/boot-source")])
        self.assertEqual({"state": "Paused"}, by_route[("PATCH", "/vm")])
        self.assertEqual({"snapshot_type": "Full", "snapshot_path": template["snapshot_path"],
                          "mem_file_path": template["mem_file_path"]}, by_route[("PUT", "/snapshot/create")])
        self.assertEqual(["template-" + self.env.digest[:12]], self.transport.ready_calls,
                         "the guest agent must answer before the snapshot is taken")
        self.assertEqual({"arch": "x86_64", "kernel": "6.8.0-40-generic", "cpu_model": "Intel(R) Xeon(R) Platinum 8375C"},
                         {key: template["host_identity"][key] for key in ("arch", "kernel", "cpu_model")})
        self.assertFalse(template["restore_verified"], "restore-twice proof belongs to the build pipeline and is not implemented")
        self.assertTrue(Path(template["snapshot_path"]).is_file())
        self.assertEqual(1, len(self.supervisor.terminated), "the template VM is handed back after the snapshot")

    def test_prepare_is_idempotent_per_env_digest(self):
        provider = self.provider()
        first = provider.prepare(self.env)
        calls = len(self.api.calls)
        self.assertEqual(first, provider.prepare(self.env))
        self.assertEqual(calls, len(self.api.calls))

    def test_prepare_needs_an_exec_transport(self):
        with self.assertRaisesRegex(SandboxError, "unsupported: prepare needs an exec transport"):
            self.provider(exec_transport=None).prepare(self.env)
        self.assertEqual([], self.api.calls)

    def test_prepare_refuses_when_the_guest_agent_never_answers(self):
        transport = FakeTransport(ready=False)
        with self.assertRaisesRegex(SandboxError, "guest agent did not become ready") as caught:
            self.provider(exec_transport=transport).prepare(self.env)
        self.assertNotIn(("PATCH", "/vm"), self.routes(), "no snapshot of an unbooted guest")
        self.assertEqual(1, len(self.supervisor.terminated))
        self.assertEqual(("acquire_failed", {"cleanup_verified": True}), (caught.exception.reason, caught.exception.detail),
                         "the template VM was handed back and the supervisor confirmed it")

    def test_a_template_vm_that_cannot_be_handed_back_is_reported_as_not_verified(self):
        # No supervisor: nothing can stop the VM the template booted, and the error must not suggest otherwise.
        provider = self.provider(exec_transport=FakeTransport(ready=False), supervisor=None)
        with self.assertRaises(SandboxError) as caught:
            provider.prepare(self.env)
        self.assertEqual({"cleanup_verified": False}, caught.exception.detail)

    def test_prepare_refuses_when_host_identity_is_unknown(self):
        self.runner = host_runner(cpu_model=None)
        with self.assertRaisesRegex(SandboxError, "snapshot host identity unknown \\(cpu_model\\)"):
            self.provider().prepare(self.env)
        self.assertEqual([], self.api.calls, "a snapshot that could never be judged compatible is not worth taking")

    def test_prepare_refuses_missing_inputs_and_a_failed_api_call(self):
        with self.assertRaisesRegex(SandboxError, "template input missing"):
            FirecrackerProvider(str(self.dir / "{name}.sock"), self.dir / "no-vmlinux", self.rootfs, template_dir=self.dir / "t",
                                exec_transport=self.transport, connection_factory=self.api.connect, runner=self.runner).prepare(self.env)
        self.api.fail[("PUT", "/actions/start")] = 400
        with self.assertRaisesRegex(SandboxError, "PUT /actions/start returned 400"):
            self.provider().prepare(self.env)

    def test_legacy_get_snapshot_form(self):
        template = self.provider(legacy_get_snapshot=True).prepare(self.env)
        query = [path for _, _, path, body in self.api.calls if path.startswith("/snapshot/create?")][0]
        fields = {key: value[0] for key, value in parse_qs(urlparse(query).query).items()}
        self.assertEqual({"mem_file_path": template["mem_file_path"], "snapshot_path": template["snapshot_path"], "vm_state": "Paused"}, fields)

    def test_acquire_loads_the_snapshot_with_a_per_sandbox_rootfs_and_resumes(self):
        provider = self.provider(vsock_uds_template=str(self.dir / "vsock-{name}.sock"))
        provider.prepare(self.env)
        self.api.calls.clear()
        sandbox = provider.acquire(self.env, name="vm-a")
        self.assertEqual("vm-a", sandbox.id)
        self.assertIs(RecoveryLevel.L2, sandbox.level)
        self.assertIsInstance(sandbox.restore_s, float)
        self.assertEqual([("PUT", "/snapshot/load"), ("PUT", "/actions/resume")], self.routes())
        self.assertTrue(all(socket == str(self.dir / "vm-a.sock") for socket, _, _, _ in self.api.calls), "restore uses its own socket")
        load = self.api.calls[0][3]
        self.assertEqual({"snapshot_path": str(self.dir / "templates" / ("snap-" + self.env.digest[:16] + ".fcvm")),
                          "mem_backend": {"backend_path": str(self.dir / "templates" / ("mem-" + self.env.digest[:16] + ".mem")),
                                          "backend_type": "File"},
                          "resume_vm": False, "drive_overrides": [{"drive_id": "rootfs", "path_on_host": "/vm/vm-a.rootfs"}],
                          "vsock_override": str(self.dir / "vsock-vm-a.sock")}, load)

    def test_acquire_refuses_an_env_that_was_never_prepared(self):
        with self.assertRaisesRegex(SandboxError, "not prepared.*build pipeline must run prepare"):
            self.provider().acquire(self.env)
        self.assertEqual([], self.api.calls)

    def test_acquire_refuses_without_a_rootfs_supervisor(self):
        provider = self.provider(supervisor=None)
        provider.prepare(self.env)
        with self.assertRaisesRegex(SandboxError, "needs a VMSupervisor"):
            provider.acquire(self.env)
        self.assertEqual([], [route for route in self.routes() if route[1] == "/snapshot/load"])

    def test_restore_is_refused_when_the_host_differs_from_the_snapshot_host(self):
        # The provider reads the host through `provider.runner` at acquire time. Point it at a different host.
        provider = self.provider()
        provider.prepare(self.env)
        self.api.calls.clear()
        provider.runner = host_runner(cpu_model="AMD EPYC 7R32")
        with self.assertRaisesRegex(SandboxError, "refusing to restore snapshot: snapshot host mismatch on cpu_model"):
            provider.acquire(self.env)
        self.assertEqual([], self.api.calls, "no load is attempted on a mismatched host")
        self.assertEqual([], self.supervisor.rootfs)
        provider.runner = host_runner()
        self.assertEqual("vm-same-host", provider.acquire(self.env, name="vm-same-host").id, "the same host may still restore")

    def test_restore_is_refused_for_any_identity_part_and_for_a_version_change(self):
        for change in ({"kernel": "6.1.0-25-generic"}, {"arch": "aarch64"}):
            provider = self.provider()
            provider.prepare(self.env)
            self.api.calls.clear()
            provider.runner = host_runner(**change)
            with self.assertRaisesRegex(SandboxError, "snapshot host mismatch on " + next(iter(change))):
                provider.acquire(self.env)
            self.assertEqual([], self.api.calls)
        provider = self.provider()
        provider.prepare(self.env)
        self.api.calls.clear()
        provider.runner = host_runner(cpu_model=None)
        with self.assertRaisesRegex(SandboxError, "host identity unknown"):
            provider.acquire(self.env)
        self.assertEqual([], self.api.calls)
        upgraded = self.provider(firecracker_version="1.9.0-dev")
        upgraded._templates = provider._templates  # same snapshots, different VMM binary
        with self.assertRaisesRegex(SandboxError, "firecracker version differs"):
            upgraded.acquire(self.env)

    def test_restore_is_refused_when_the_snapshot_files_have_gone_missing(self):
        provider = self.provider()
        template = provider.prepare(self.env)
        Path(template["mem_file_path"]).unlink()
        with self.assertRaisesRegex(SandboxError, "template file is missing"):
            provider.acquire(self.env)

    def test_a_failed_load_is_an_error_and_hands_the_vm_back(self):
        self.api.fail[("PUT", "/snapshot/load")] = 400
        provider = self.provider()
        provider.prepare(self.env)
        with self.assertRaisesRegex(SandboxError, "PUT /snapshot/load returned 400") as caught:
            provider.acquire(self.env, name="vm-bad")
        self.assertIn(("vm-bad", str(self.dir / "vm-bad.sock"), "/vm/vm-bad.rootfs"), self.supervisor.terminated)
        self.assertEqual({}, provider._live)
        self.assertEqual(("acquire_failed", {"cleanup_verified": True}), (caught.exception.reason, caught.exception.detail),
                         "the failure keeps its own reason; the detail says the half-restored VM was confirmed gone")

    def test_a_half_restored_vm_the_supervisor_cannot_confirm_is_reported_as_not_verified(self):
        self.api.fail[("PUT", "/snapshot/load")] = 400

        class Unconfirmed(FakeSupervisor):
            def __init__(self, raises):
                super().__init__()
                self.raises = raises

            def terminate(self, name, socket_path, rootfs_path):
                super().terminate(name, socket_path, rootfs_path)
                if self.raises:
                    raise OSError("supervisor vanished")
                return False

        for raises in (False, True):
            provider = self.provider(supervisor=Unconfirmed(raises))
            provider.prepare(self.env)
            with self.assertRaises(SandboxError, msg="terminate raises" if raises else "terminate says no") as caught:
                provider.acquire(self.env, name="vm-bad")
            self.assertIn("PUT /snapshot/load returned 400", str(caught.exception),
                          "the load failure is what surfaces, not the cleanup behind it")
            self.assertEqual("acquire_failed", caught.exception.reason)
            self.assertEqual({"cleanup_verified": False}, caught.exception.detail, "handed back, but not confirmed gone")
            self.assertEqual(("vm-bad", str(self.dir / "vm-bad.sock"), "/vm/vm-bad.rootfs"), provider.supervisor.terminated[-1],
                             "the VM was handed back either way")

    def test_a_failed_probe_on_a_vm_that_cannot_be_handed_back_is_probe_failed_with_an_unverified_cleanup(self):
        # transport.exec answers 7 with "out", so the probe ["true"] expecting empty output fails the gate.
        class Vanishing(FakeSupervisor):
            def terminate(self, name, socket_path, rootfs_path):
                raise OSError("supervisor vanished")

        provider = self.provider(supervisor=Vanishing())
        provider.prepare(self.env)
        with self.assertRaises(SandboxError) as caught:
            restore_and_probe(provider, self.env)
        self.assertEqual(("probe_failed", {"cleanup_verified": False}), (caught.exception.reason, caught.exception.detail))
        self.assertIn("cleanup raised", str(caught.exception))
        self.assertEqual(1, len(provider._live), "the sandbox could not be reclaimed and stays tracked")

    def test_exec_goes_through_the_transport_only(self):
        provider = self.provider()
        provider.prepare(self.env)
        sandbox = provider.acquire(self.env, name="vm-exec")
        result = sandbox.exec(["python", "-V"], timeout_s=9)
        self.assertEqual([("vm-exec", ["python", "-V"], 9.0)], self.transport.execs)
        self.assertEqual((7, "out\n", "err", False, False, None),
                         (result.returncode, result.stdout, result.stderr, result.timed_out, result.truncated, result.duration_s))
        with self.assertRaisesRegex(SandboxError, "no per-call workdir"):
            sandbox.exec(["true"], workdir="/workspace")
        provider.transport = None  # the sandbox is live, but there is now no way into the guest
        with self.assertRaisesRegex(SandboxError, "no exec transport"):
            provider.exec_in(sandbox, ["true"], 1.0, None)

    def test_destroy_is_verified_only_when_process_and_socket_are_confirmed_gone(self):
        provider = self.provider()
        provider.prepare(self.env)
        sandbox = provider.acquire(self.env, name="vm-ok")
        result = sandbox.destroy()
        self.assertTrue(result["cleanup_verified"])
        self.assertTrue(result["process_terminated"] and result["socket_removed"])
        self.assertEqual({}, provider._live)

    def test_destroy_is_not_verified_when_the_supervisor_cannot_confirm(self):
        provider = self.provider(supervisor=FakeSupervisor(terminate_result=False))
        provider.prepare(self.env)
        sandbox = provider.acquire(self.env, name="vm-stuck")
        provider.terminate_timeout_s = 0.05
        result = sandbox.destroy()
        self.assertFalse(result["cleanup_verified"])
        self.assertFalse(result["process_terminated"])
        self.assertIn("vm-stuck", provider._live, "an unreclaimable sandbox stays tracked")

    def test_destroy_is_not_verified_when_the_socket_is_still_there_even_if_the_supervisor_says_yes(self):
        provider = self.provider(supervisor=FakeSupervisor(terminate_result=True, remove_socket=False))
        provider.prepare(self.env)
        sandbox = provider.acquire(self.env, name="vm-lying")
        provider.terminate_timeout_s = 0.05
        result = sandbox.destroy()
        self.assertFalse(result["cleanup_verified"], "the provider checks the socket itself; it does not take the word of the hook")
        self.assertTrue(result["process_terminated"])

    def test_a_connection_object_without_the_http_surface_is_refused(self):
        provider = self.provider()
        provider.prepare(self.env)

        def broken(**changes):
            other = self.provider(**changes)
            other._templates = provider._templates
            return other

        with self.assertRaisesRegex(SandboxError, "HTTPConnection-like"):
            broken(connection_factory=lambda path: object()).acquire(self.env)
        with self.assertRaisesRegex(SandboxError, "cannot connect"):
            broken(connection_factory=lambda path: (_ for _ in ()).throw(OSError("refused"))).acquire(self.env)

    def test_machine_config_comes_from_template_then_resources_and_is_validated(self):
        provider = self.provider(machine_config={"smt": True, "vcpu_count": 4})
        provider.prepare(env_bundle(provider="firecracker", resources={"memory_bytes": 1 << 20}))
        body = [body for _, method, path, body in self.api.calls if path == "/machine-config"][0]
        self.assertEqual({"vcpu_count": 4, "mem_size_mib": 1, "smt": True}, body)
        for resources in ({"memory_bytes": 1}, {"memory_bytes": 3 << 19}, {"memory_bytes": True}, {"cpu_cores": 0}, {"cpu_cores": True},
                          {"cpu_cores": 1.5}, {"gpus": 1}):
            with self.assertRaises(SandboxError, msg=repr(resources)):
                self.provider().prepare(env_bundle(provider="firecracker", resources=resources))
        with self.assertRaisesRegex(SandboxError, "unsupported env template machine_config keys"):
            self.provider().prepare(env_bundle(provider="firecracker", template={"digest": SHA, "machine_config": {"hugepages": True}}))
        # Present but not an object: nothing can be honoured, so it is refused rather than skipped.
        with self.assertRaises(SandboxError) as caught:
            self.provider().prepare(env_bundle(provider="firecracker", template={"digest": SHA, "machine_config": "2 vcpu"}))
        self.assertEqual("unsupported", caught.exception.reason)

    def test_machine_config_in_the_template_is_honoured_and_resources_win(self):
        provider = self.provider(machine_config={"vcpu_count": 4, "smt": True})
        provider.prepare(env_bundle(provider="firecracker", template={"digest": SHA, "kind": "snapshot", "machine_config": {"vcpu_count": 2, "smt": False}},
                                    resources={"memory_bytes": 2 << 20}))
        body = [body for _, method, path, body in self.api.calls if path == "/machine-config"][0]
        self.assertEqual({"vcpu_count": 2, "mem_size_mib": 2, "smt": False}, body, "the template's machine_config overrides the provider default")

    def test_template_keys_the_provider_cannot_honour_are_refused_in_prepare_and_acquire(self):
        # The guest comes from the rootfs this provider is constructed with, not from the template.
        for key in ("image", "base_manifest", "toolkits", "workspace"):
            env = env_bundle(provider="firecracker", template={"digest": SHA, key: "something"})
            provider = self.provider()
            with self.assertRaises(SandboxError, msg=key) as caught:
                provider.prepare(env)
            self.assertEqual("unsupported", caught.exception.reason, key)
            self.assertIn("firecracker cannot honour env template key(s): " + key, str(caught.exception))
            self.assertEqual({}, provider._templates, "refused before anything is booted: " + key)
            with self.assertRaises(SandboxError, msg="acquire " + key) as at_acquire:
                provider.acquire(env)
            self.assertEqual("unsupported", at_acquire.exception.reason, "acquire checks too, for a caller that skipped prepare")
        self.assertEqual([], self.api.calls)
        # Descriptive keys are ignored, and the declared digest is not checked by anything here.
        provider = self.provider()
        self.assertTrue(provider.prepare(env_bundle(provider="firecracker", template={"digest": SHA, "built_by": "pipeline"}))["snapshot_path"])

    def test_architecture_is_native_or_must_equal_the_host_s(self):
        def refusing(expected, runner, architecture):
            with self.assertRaisesRegex(SandboxError, expected) as caught:
                self.provider(runner=runner).prepare(env_bundle(provider="firecracker", template={"digest": SHA, "architecture": architecture}))
            self.assertEqual("unsupported", caught.exception.reason)

        def blind_runner(argv):
            return (127, "", "not found") if argv == ["uname", "-m"] else host_runner()(argv)

        # "native" and the host's own name are honoured, on either host.
        for runner, architecture in ((host_runner(), "native"), (host_runner(), "amd64"), (host_runner(arch="aarch64"), "arm64")):
            self.provider(runner=runner).prepare(env_bundle(provider="firecracker", template={"digest": SHA, "architecture": architecture}))
        self.assertEqual("x86_64", self.provider().capabilities().arch)
        refusing("declares architecture arm64 but this host is x86_64", host_runner(), "arm64")
        refusing("declares architecture amd64 but this host is aarch64", host_runner(arch="aarch64"), "amd64")
        # A host whose architecture could not be read cannot honour a specific one.
        refusing("architecture amd64 but the host architecture is unknown", blind_runner, "amd64")
        self.assertIsNone(self.provider(runner=blind_runner)._arch)
        refusing("architecture must be native, amd64 or arm64", host_runner(), "riscv")

    def test_a_probe_workdir_fails_the_gate_instead_of_being_dropped(self):
        # The vsock transport has no per-call workdir. The provider refuses one, so the gate fails: the probe
        # never runs in a directory other than the one it named.
        provider = self.provider()
        env = env_bundle(provider="firecracker", probe=[{"argv": ["true"], "stdout_sha256": digest_text(""), "workdir": "/workspace"}])
        provider.prepare(env)
        template_vms_handed_back = len(self.supervisor.terminated)
        with self.assertRaises(SandboxError) as caught:
            restore_and_probe(provider, env)
        self.assertEqual("probe_failed", caught.exception.reason)
        self.assertIn("no per-call workdir (asked for /workspace)", str(caught.exception))
        self.assertEqual([], self.transport.execs, "the probe command never ran")
        self.assertEqual({}, provider._live, "the sandbox was destroyed before the gate raised")
        self.assertEqual(template_vms_handed_back + 1, len(self.supervisor.terminated), "the refused sandbox was handed back")

    def test_failures_carry_the_reason_of_what_they_mean(self):
        with self.assertRaises(SandboxError) as unprepared:
            self.provider().acquire(self.env)
        self.assertEqual("acquire_failed", unprepared.exception.reason, "no snapshot template could be obtained")
        rootless = self.provider(supervisor=None)
        rootless.prepare(self.env)
        with self.assertRaises(SandboxError) as no_supervisor:
            rootless.acquire(self.env)
        self.assertEqual("unsupported", no_supervisor.exception.reason, "a prepared snapshot that cannot be restored here")
        with self.assertRaises(SandboxError) as blind:
            self.provider(runner=host_runner(cpu_model=None)).prepare(self.env)
        self.assertEqual("acquire_failed", blind.exception.reason, "a snapshot that could never be judged compatible")
        self.api.fail[("PUT", "/actions/start")] = 400
        with self.assertRaises(SandboxError) as api:
            # Another env: prepare adopts a manifest an earlier step wrote for this one, and then nothing is booted.
            self.provider().prepare(env_bundle(provider="firecracker", template={"digest": SHA[:-1] + "b"}))
        self.assertEqual("acquire_failed", api.exception.reason)
        self.api.fail.clear()

        prepared = self.provider()
        prepared.prepare(self.env)
        # A connection factory that does not return an HTTPConnection-like object broke the interface.
        with self.assertRaises(SandboxError) as not_http:
            prepared_with = self.provider(connection_factory=lambda path: object())
            prepared_with._templates = prepared._templates
            prepared_with.acquire(self.env)
        self.assertEqual("protocol", not_http.exception.reason)

        class Vanishing(FakeSupervisor):
            def terminate(self, name, socket_path, rootfs_path):
                raise OSError("supervisor vanished")

        provider = self.provider(supervisor=Vanishing())
        provider.prepare(self.env)
        sandbox = provider.acquire(self.env, name="vm-cleanup")
        with self.assertRaises(SandboxError) as cleanup:
            sandbox.destroy()
        self.assertEqual("cleanup_unverified", cleanup.exception.reason)
        self.assertEqual({"cleanup_verified": False}, cleanup.exception.detail, "the reason and the detail agree")
        self.assertIn("vm-cleanup", provider._live, "cleanup was attempted and not confirmed, so it is still tracked")

    def test_template_manifest_is_adopted_by_a_new_provider_when_host_and_files_match(self):
        template = self.provider().prepare(self.env)
        calls = len(self.api.calls)
        fresh = FirecrackerProvider(str(self.dir / "{name}.sock"), self.kernel, self.rootfs, template_dir=self.dir / "templates",
                                    exec_transport=self.transport, connection_factory=self.api.connect, supervisor=self.supervisor,
                                    runner=host_runner(), firecracker_version="1.7.0")
        self.assertEqual(template, fresh.prepare(self.env))
        self.assertEqual(calls, len(self.api.calls), "adopting an existing template must not boot anything")
        self.assertTrue(fresh.acquire(self.env, name="vm-adopted").id == "vm-adopted")


class TransportTests(NoSocketsMixin, unittest.TestCase):
    def test_vsock_transport_substitutes_placeholders_without_a_shell(self):
        transport = VsockExecTransport(["/opt/agent/exec", "--vm", "{name}", "--port", "{port}", "--socket", "{socket}",
                                        "--timeout", "{timeout_s}", "--"], port=52, socket_template="/run/{name}.vsock")
        self.assertEqual(["/opt/agent/exec", "--vm", "vm-1", "--port", "52", "--socket", "/run/vm-1.vsock", "--timeout", "2.5", "--",
                          "echo", "a; rm -rf /"], transport.command_for("vm-1", ["echo", "a; rm -rf /"], 2.5))
        self.assertIn("/opt/agent/exec", transport.describe())

    def test_vsock_transport_reports_a_missing_agent_binary(self):
        transport = VsockExecTransport(["/nonexistent/rsi-no-such-agent"])
        self.assertEqual((127, "", "vsock exec could not start: FileNotFoundError", False, False), transport.exec("vm", ["true"], 1.0))
        self.assertFalse(transport.ready("vm", 0.3))

    def test_vsock_transport_rejects_a_bad_template(self):
        for bad in ([], ["ok", 1], "cmd"):
            with self.assertRaises(ValueError):
                VsockExecTransport(bad)

    def test_exec_transport_is_an_interface(self):
        with self.assertRaises(TypeError):
            ExecTransport()

    def test_api_socket_template_must_name_the_vm(self):
        with self.assertRaises(ValueError):
            FirecrackerProvider("/run/fc.sock", "kernel", "rootfs", template_dir=tempfile.mkdtemp())


class ProviderInterfaceTests(unittest.TestCase):
    def test_exposed_interfaces(self):
        self.assertTrue(issubclass(FirecrackerProvider, firecracker.SandboxProvider))
        self.assertTrue(issubclass(VsockExecTransport, ExecTransport))
        self.assertEqual("firecracker", FirecrackerProvider.name)


if __name__ == "__main__":
    unittest.main()
