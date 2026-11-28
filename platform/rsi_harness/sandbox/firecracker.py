#!/usr/bin/env python3
"""Firecracker provider: build a snapshot template once, restore one microVM per rollout.

STATE = "需节点验证". Written against the Firecracker API as documented upstream
(`docs/snapshotting/snapshot-support.md`, read 2026-11-28) and NEVER run against a
real Firecracker, KVM or Linux host. Tests inject an in-memory fake for the HTTP
layer and never open a socket. Nothing here is evidence that a microVM boots, that
a snapshot restores, or about restore time. The ~28 ms restore figure is a
practitioner-blog number (`research/lit/firecracker-28ms-practitioner-blogs.md`;
未复现), not from the NSDI'20 paper and not ours.

Scope: `prepare(env)` boots a template VM, waits until an in-guest agent answers,
pauses and snapshots it, and records the host identity the snapshot is tied to.
`acquire(env)` is restore only: new API socket, `PUT /snapshot/load`, resume. L2
is the only level. Build and restore are separate pipelines (design doc §2.4), so
`acquire` refuses an env that was never prepared.

API flow (current upstream; the legacy GET form of snapshot/create is selected by
`legacy_get_snapshot=True` for older binaries):
    prepare: PUT /boot-source, /drives/rootfs, /machine-config, [/vsock, /network-interfaces/eth0],
             PUT /actions/start, wait, PATCH /vm {"state": "Paused"},
             PUT /snapshot/create {"snapshot_type": "Full", "snapshot_path", "mem_file_path"}
    acquire: PUT /snapshot/load {"snapshot_path", "mem_backend", "drive_overrides", ...},
             PUT /actions/resume
Note there is no "PATCH /vm-config with snapshot paths" operation: /vm-config only
sets vcpu count, memory size and SMT.

Two host-resource facts drive the design:
- The memory file is mapped MAP_PRIVATE, so all restored VMs share the template's
  memory file and the page cache behind it. It must be treated as immutable.
- The rootfs backing file is written by the guest. Sharing it between rollouts
  would leak state from one into the next, which would silently break L0/L1. So
  `acquire` requires a `VMSupervisor.rootfs_for(name, template)` that provides a
  per-sandbox copy (reflink, LVM thin, ...) and refuses without one.

Exec inside the guest goes through an `ExecTransport`; `VsockExecTransport` shells
out to a configured command and REQUIRES an in-guest agent listening on vsock
before the snapshot is taken. vsock connections open at snapshot time are closed
by the restore; only listening sockets survive, so connect after resume.
The transport has no per-call workdir. `exec_in` refuses one with reason
"unsupported" and never drops it, so a probe that sets `workdir` fails the
post-restore gate instead of running in another directory.

Known gaps, deliberately not hidden: per-VM rootfs creation, process supervision,
networking for clones, guest clock resync after resume, and the build pipeline's
"restore twice and compare" proof (`restore_verified` is always False here).

Template keys. Of the behavioural keys (`core.TEMPLATE_BEHAVIOURAL_KEYS`) this
provider honours `machine_config` (the template VM's vCPU count, memory and SMT)
and `architecture` (a microVM runs on the host's architecture, so the declared
one must be native or equal the host's). `image`, `base_manifest`, `toolkits`
and `workspace` are refused: the guest comes from the `rootfs_path` this provider
is constructed with, not from the template. A refused key is never skipped.
`template["digest"]` is a declaration; nothing here checks it.

Data entries are NOT placed. Nothing in this provider mounts `env.data`: whatever
the guest holds is in the rootfs image. A writable "empty" entry needs nothing,
because every sandbox already gets its own rootfs copy. A "seeded" entry is
refused by the level rule (core raises it to L3; this provider is L2 only).

Every `SandboxError` raised here carries a `reason` (`reasons.py`): a level other
than L2 is "unsupported_level"; an env it cannot honour is "unsupported"; a
failed or refused prepare/acquire is "acquire_failed"; a failed terminate is
"cleanup_unverified"; a refused per-call workdir is "unsupported".

An error raised after a VM was handed back on a failure path (a half-restored VM
in `acquire`, a template VM whose guest agent never answered in `prepare`) also
carries `detail={"cleanup_verified": bool}`: True only when the supervisor
confirmed the VM is gone. The VM is handed back either way.

Deployment limits: this provider must run ON the node. It checks snapshot files
and API sockets with local `os.path` calls; only the host-identity probe goes
through the injectable `runner`, and that injection exists for tests. Each
`acquire` re-reads the host identity (three short commands) so that a snapshot is
never restored on a host that changed under a long-lived process; that cost is
outside the measured `restore_s` and has not been measured.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
import http.client
import json
import os
from pathlib import Path
import shlex
import socket
import subprocess
import time
from urllib.parse import urlencode
import uuid

from ..core.bundles import EnvBundle
from ..core.errors import SandboxError
from ..core.io import atomic_json, read_json
from . import inventory, reasons
from .levels import RecoveryLevel
from .provider import (TEMPLATE_ARCHITECTURES, Capabilities, ExecResult, Sandbox, SandboxProvider,
                       attach_cleanup, require_honoured_template)

STATE = "需节点验证"
DRIVE_ID = "rootfs"
MEM_BACKEND_TYPES = ("File", "Uffd")
_COMPAT_KEYS = ("arch", "kernel", "cpu_model")
# The behavioural template keys this provider implements. The others are refused, never skipped.
_HONOURED_TEMPLATE_KEYS = frozenset({"machine_config", "architecture"})
# Firecracker runs on the host's CPU architecture, and only on these two (the names inventory reports).
_GUEST_ARCH = {"amd64": "x86_64", "arm64": "aarch64"}


class UnixSocket(socket.socket):
    """AF_UNIX client socket. `path` is where connect() goes; no TCP, no DNS."""

    def __init__(self, path: str):
        super().__init__(socket.AF_UNIX, socket.SOCK_STREAM)
        self.path = path

    def connect(self):
        super().connect(self.path)


class UnixHTTPConnection(http.client.HTTPConnection):
    """`http.client` over a unix socket. The host name is a placeholder; Firecracker ignores it."""

    def __init__(self, path: str, timeout: float = 10.0):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        # Deliberately not HTTPConnection.connect(): it sets TCP_NODELAY, which is
        # meaningless on a unix socket and may be refused.
        self.sock = UnixSocket(self.path)
        self.sock.settimeout(self.timeout)
        self.sock.connect()


class ExecTransport(ABC):
    """How commands reach the guest. Deployment-specific: Firecracker has no exec API."""

    @abstractmethod
    def exec(self, name: str, argv: list[str], timeout_s: float) -> tuple[int | None, str, str, bool, bool]:
        """Returns (returncode, stdout, stderr, timed_out, truncated)."""

    def ready(self, name: str, timeout_s: float) -> bool:
        """True once the guest agent accepts a trivial command. Default: run ["true"]."""
        deadline = time.monotonic() + timeout_s
        while True:
            returncode, _, _, timed_out, truncated = self.exec(name, ["true"], max(0.1, deadline - time.monotonic()))
            if returncode == 0 and not timed_out and not truncated:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.2)


class VsockExecTransport(ExecTransport):
    """Runs a configured command per exec. Requires an in-guest agent; the agent is not part of this repo.

    `command_template` is an argv prefix, run without a shell, with the guest argv
    appended. Tokens may contain {name}, {socket}, {port}, {env_digest} and
    {timeout_s}. Example shape (the CLI is whatever the in-guest agent ships):

        VsockExecTransport(["/opt/fc-agent/exec", "--vm", "{name}", "--port", "{port}",
                            "--timeout", "{timeout_s}"])
    """

    def __init__(self, command_template, port: int = 52, socket_template: str | None = None, grace_s: float = 5.0):
        if isinstance(command_template, (str, bytes)) or not command_template or not all(isinstance(item, str) for item in command_template):
            raise ValueError("command_template must be a non-empty list of strings")
        self.command_template = [str(item) for item in command_template]
        self.port = int(port)
        self.socket_template = socket_template
        self.grace_s = float(grace_s)

    def command_for(self, name: str, argv: list[str], timeout_s: float, env_digest: str = "") -> list[str]:
        values = {"name": name, "socket": (self.socket_template or "").format(name=name), "port": str(self.port),
                  "timeout_s": str(timeout_s), "env_digest": env_digest}
        return [token.format(**values) for token in self.command_template] + list(argv)

    def exec(self, name: str, argv: list[str], timeout_s: float) -> tuple[int | None, str, str, bool, bool]:
        command = self.command_for(name, argv, timeout_s)
        try:
            done = subprocess.run(command, capture_output=True, timeout=timeout_s + self.grace_s, check=False)
        except subprocess.TimeoutExpired:
            return 124, "", "vsock exec timed out after " + str(timeout_s) + "s", True, False
        except OSError as exc:
            return 127, "", "vsock exec could not start: " + type(exc).__name__, False, False
        return done.returncode, done.stdout.decode("utf-8", errors="replace"), done.stderr.decode("utf-8", errors="replace"), False, False

    def describe(self) -> str:
        return "VsockExecTransport(" + " ".join(shlex.quote(item) for item in self.command_template) + ")"


class VMSupervisor(ABC):
    """What a deployment must provide around the VMM process. Not implemented here."""

    @abstractmethod
    def rootfs_for(self, name: str, template: dict) -> str:
        """A per-sandbox rootfs backing file with the template's contents. Must not modify the template's."""

    @abstractmethod
    def terminate(self, name: str, socket_path: str, rootfs_path: str | None) -> bool:
        """Stop the VMM and remove the per-sandbox rootfs. True ONLY when both are confirmed gone."""


def _closed(connection) -> None:
    close = getattr(connection, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


class FirecrackerProvider(SandboxProvider):
    """Snapshot/restore of Firecracker microVMs. STATE = 需节点验证; see the module docstring."""

    name = "firecracker"

    def __init__(self, api_socket_template: str, kernel_path: str, rootfs_path: str, *, template_dir,
                 exec_transport: ExecTransport | None = None, connection_factory=None, supervisor: VMSupervisor | None = None,
                 runner=None, machine_config: dict | None = None, boot_args: str | None = None,
                 vsock_uds_template: str | None = None, guest_cid: int = 3, tap_device: str | None = None,
                 legacy_get_snapshot: bool = False, boot_timeout_s: float = 120.0, terminate_timeout_s: float = 10.0,
                 firecracker_version: str | None = None):
        if "{name}" not in api_socket_template:
            raise ValueError("api_socket_template must contain {name}")
        self.api_socket_template = api_socket_template
        self.kernel_path = str(kernel_path)
        self.rootfs_path = str(rootfs_path)
        self.template_dir = Path(template_dir)
        self.template_dir.mkdir(parents=True, exist_ok=True)
        self.transport = exec_transport
        # Signature: (socket_path) -> HTTPConnection-like object with request()/getresponse().
        self.connection_factory = connection_factory or (lambda path: UnixHTTPConnection(path, timeout=30.0))
        self.supervisor = supervisor
        self.runner = runner
        self.machine_config = {"vcpu_count": 1, "mem_size_mib": 1024, "smt": False, **(machine_config or {})}
        self.boot_args = boot_args
        self.vsock_uds_template = vsock_uds_template
        self.guest_cid = int(guest_cid)
        self.tap_device = tap_device
        self.legacy_get_snapshot = bool(legacy_get_snapshot)
        self.boot_timeout_s = float(boot_timeout_s)
        self.terminate_timeout_s = float(terminate_timeout_s)
        self.firecracker_version = firecracker_version
        self._templates: dict[str, dict] = {}
        self._live: dict[str, dict] = {}
        self._arch = inventory.host_identity(self.runner).get("arch")

    def capabilities(self) -> Capabilities:
        return Capabilities(
            provider=self.name, levels=(RecoveryLevel.L2,), snapshot=False, fork=False, arch=self._arch,
            notes=("written against the documented Firecracker API; never run against real Firecracker or KVM (" + STATE + ")",
                   "exec requires an in-guest agent over vsock; the agent is deployment-specific and not included",
                   "restore is refused unless the host arch, kernel and CPU model match the snapshot's",
                   "honours template machine_config and architecture; refuses template image, base_manifest, toolkits and workspace",
                   "no memory snapshot of a running sandbox and no fork; only the build pipeline's template exists"))

    # ---- HTTP over the injected connection -------------------------------------------------

    def _request(self, conn, method: str, path: str, body=None) -> object:
        headers = {"Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            conn.request(method, path, body=data, headers=headers)
            response = conn.getresponse()
            status = getattr(response, "status", None)
            payload = response.read()
        except SandboxError:
            raise
        except Exception as exc:
            raise SandboxError("firecracker " + method + " " + path + " failed: " + type(exc).__name__,
                               reasons.ACQUIRE_FAILED) from exc
        text = payload.decode("utf-8", errors="replace") if isinstance(payload, (bytes, bytearray)) else ""
        if status not in (200, 204):
            raise SandboxError("firecracker " + method + " " + path.split("?")[0] + " returned " + str(status)
                               + ((": " + text[:200]) if text else ""), reasons.ACQUIRE_FAILED)
        return json.loads(text) if text.strip() else None

    def _connect(self, socket_path: str):
        try:
            conn = self.connection_factory(socket_path)
        except SandboxError:
            raise
        except Exception as exc:
            raise SandboxError("firecracker cannot connect to " + socket_path + ": " + type(exc).__name__,
                               reasons.ACQUIRE_FAILED) from exc
        if not callable(getattr(conn, "request", None)) or not callable(getattr(conn, "getresponse", None)):
            raise SandboxError("connection factory must return an HTTPConnection-like object", reasons.PROTOCOL)
        return conn

    @staticmethod
    def _state(info) -> str | None:
        # Older Firecracker returns one object from GET /, newer returns a list with one element.
        if isinstance(info, list) and len(info) == 1:
            info = info[0]
        return info.get("state") if isinstance(info, dict) else None

    def _wait_running(self, conn, timeout_s: float) -> None:
        deadline = time.monotonic() + timeout_s
        while True:
            state = self._state(self._request(conn, "GET", "/"))
            if state == "Running":
                return
            if time.monotonic() >= deadline:
                raise SandboxError("firecracker VM did not reach state Running (last state: " + str(state) + ")",
                                   reasons.ACQUIRE_FAILED)
            time.sleep(0.05)

    # ---- build pipeline entry --------------------------------------------------------------

    def _check_template(self, env: EnvBundle) -> None:
        """Honour or refuse every behavioural template key (reason "unsupported").

        `machine_config` is honoured by `_machine_config_for`. `architecture` is honoured here:
        "native" is whatever the host is; anything else must equal the host's architecture, which
        the guest necessarily has. A host whose architecture is unknown cannot honour a specific one.
        """
        require_honoured_template(env, _HONOURED_TEMPLATE_KEYS, self.name)
        if "architecture" not in env.template:
            return
        architecture = env.template["architecture"]
        if architecture not in TEMPLATE_ARCHITECTURES:
            raise SandboxError("env template architecture must be native, amd64 or arm64", reasons.UNSUPPORTED)
        if architecture == "native":
            return
        if self._arch is None:
            raise SandboxError("unsupported: env template declares architecture " + architecture
                               + " but the host architecture is unknown; a microVM runs on the host's architecture",
                               reasons.UNSUPPORTED)
        if self._arch != _GUEST_ARCH[architecture]:
            raise SandboxError("unsupported: env template declares architecture " + architecture
                               + " but this host is " + self._arch + "; a microVM runs on the host's architecture",
                               reasons.UNSUPPORTED)

    def _machine_config_for(self, env: EnvBundle) -> dict:
        config = dict(self.machine_config)
        overrides = env.template.get("machine_config")
        if isinstance(overrides, dict):
            unknown = sorted(set(overrides) - {"vcpu_count", "mem_size_mib", "smt", "cpu_template"})
            if unknown:
                raise SandboxError("unsupported env template machine_config keys: " + ", ".join(unknown), reasons.UNSUPPORTED)
            config.update(overrides)
        elif "machine_config" in env.template:
            # Present but not an object: nothing can be honoured, so it is not skipped either.
            raise SandboxError("unsupported env template machine_config for firecracker: must be an object with "
                               "vcpu_count, mem_size_mib, smt and cpu_template", reasons.UNSUPPORTED)
        resources = env.resources
        # A declared resource is either honoured exactly or refused. It is never dropped in favour of a default.
        if "memory_bytes" in resources:
            memory = resources["memory_bytes"]
            if isinstance(memory, bool) or not isinstance(memory, int) or memory < (1 << 20) or memory % (1 << 20):
                raise SandboxError("env resources memory_bytes must be a whole number of MiB (integer) for firecracker",
                                   reasons.UNSUPPORTED)
            config["mem_size_mib"] = memory // (1 << 20)
        if "cpu_cores" in resources:
            cores = resources["cpu_cores"]
            if isinstance(cores, bool) or not isinstance(cores, int) or cores < 1:
                raise SandboxError("env resources cpu_cores must be a positive integer for firecracker", reasons.UNSUPPORTED)
            config["vcpu_count"] = cores
        unknown = sorted(set(resources) - {"cpu_cores", "memory_bytes"})
        if unknown:
            raise SandboxError("unsupported env resources for firecracker: " + ", ".join(unknown), reasons.UNSUPPORTED)
        vcpus, mib = config.get("vcpu_count"), config.get("mem_size_mib")
        if isinstance(vcpus, bool) or not isinstance(vcpus, int) or vcpus < 1:
            raise SandboxError("machine_config vcpu_count must be a positive integer", reasons.UNSUPPORTED)
        if isinstance(mib, bool) or not isinstance(mib, int) or mib < 1:
            raise SandboxError("machine_config mem_size_mib must be a positive integer", reasons.UNSUPPORTED)
        return config

    def _paths(self, env: EnvBundle) -> dict:
        short = env.digest[:16]
        return {"snapshot_path": str(self.template_dir / ("snap-" + short + ".fcvm")),
                "mem_file_path": str(self.template_dir / ("mem-" + short + ".mem"))}

    def prepare(self, env: EnvBundle) -> dict:
        """Build-pipeline entry: boot the template once and snapshot it. Idempotent per env digest."""
        self._check_template(env)
        if env.digest in self._templates:
            return dict(self._templates[env.digest])
        manifest_path = self.template_dir / ("template-" + env.digest[:16] + ".json")
        if manifest_path.is_file():
            adopted = self._adopt(env, manifest_path)
            if adopted is not None:
                return adopted
        if self.transport is None:
            raise SandboxError("unsupported: prepare needs an exec transport to confirm the guest booted before snapshotting",
                               reasons.UNSUPPORTED)
        identity = inventory.require_host_identity(inventory.host_identity(self.runner), "snapshot host")
        name = "template-" + env.digest[:12]
        socket_path = self.api_socket_template.format(name=name)
        machine = self._machine_config_for(env)
        paths = self._paths(env)
        for path in (self.kernel_path, self.rootfs_path):
            if not os.path.exists(path):
                raise SandboxError("firecracker template input missing on host: " + path, reasons.ACQUIRE_FAILED)
        vsock_path = self.vsock_uds_template.format(name=name) if self.vsock_uds_template else None

        conn = self._connect(socket_path)
        try:
            boot = {"kernel_image_path": self.kernel_path}
            if self.boot_args:
                boot["boot_args"] = self.boot_args
            self._request(conn, "PUT", "/boot-source", boot)
            self._request(conn, "PUT", "/drives/" + DRIVE_ID,
                          {"drive_id": DRIVE_ID, "path_on_host": self.rootfs_path, "is_root_device": True, "is_read_only": False})
            self._request(conn, "PUT", "/machine-config", machine)
            if vsock_path:
                self._request(conn, "PUT", "/vsock", {"guest_cid": self.guest_cid, "uds_path": vsock_path})
            if self.tap_device:
                self._request(conn, "PUT", "/network-interfaces/eth0", {"iface_id": "eth0", "host_dev_name": self.tap_device})
            self._request(conn, "PUT", "/actions/start", {})
            self._wait_running(conn, 10.0)
        finally:
            _closed(conn)
        # "Running" only means the VMM is up. The guest is only known to be booted
        # when the in-guest agent answers; snapshotting earlier can crash the guest on resume.
        if not self.transport.ready(name, self.boot_timeout_s):
            raise SandboxError("firecracker guest agent did not become ready within " + str(self.boot_timeout_s) + "s",
                               reasons.ACQUIRE_FAILED, detail={"cleanup_verified": self._discard(socket_path, name, None)})
        conn = self._connect(socket_path)
        try:
            self._request(conn, "PATCH", "/vm", {"state": "Paused"})
            if self.legacy_get_snapshot:
                query = urlencode({"mem_file_path": paths["mem_file_path"], "snapshot_path": paths["snapshot_path"],
                                   "vm_state": "Paused"})
                self._request(conn, "GET", "/snapshot/create?" + query)
            else:
                self._request(conn, "PUT", "/snapshot/create",
                              {"snapshot_type": "Full", **paths})
        finally:
            _closed(conn)
        for path in paths.values():
            if not os.path.isfile(path):
                raise SandboxError("firecracker reported success but the snapshot file is missing: " + path,
                                   reasons.ACQUIRE_FAILED)
        template = {"env_digest": env.digest, "name": name, "socket_path": socket_path, "machine_config": machine,
                    "rootfs_path": self.rootfs_path, "host_identity": identity,
                    "firecracker_version": self.firecracker_version, "created_at": time.time(),
                    "restore_verified": False, **paths}
        atomic_json(manifest_path, template)
        self._templates[env.digest] = template
        # The template VM has served its purpose. Best effort: it is not a rollout and holds no per-VM disk.
        self._discard(socket_path, name, None)
        return dict(template)

    def _adopt(self, env: EnvBundle, manifest_path: Path) -> dict | None:
        """Take back a template written by an earlier process, if its files and host still match."""
        try:
            template = read_json(manifest_path)
        except (OSError, ValueError):
            return None
        if not isinstance(template, dict) or template.get("env_digest") != env.digest:
            return None
        if not all(os.path.isfile(str(template.get(key))) for key in ("snapshot_path", "mem_file_path")):
            return None
        if self._compatibility(template) is not None:
            return None
        self._templates[env.digest] = template
        return dict(template)

    def _discard(self, socket_path: str, name: str, rootfs_path) -> bool:
        """Hand a VM back to the supervisor. True only when the supervisor confirmed it is gone.

        Best effort: a supervisor that raises does not get to replace the failure being handled.
        But the answer is returned, not dropped, so that the error raised afterwards can say
        whether the VM was reclaimed (`attach_cleanup`).
        """
        if self.supervisor is None:
            return False
        try:
            return self.supervisor.terminate(name, socket_path, rootfs_path) is True
        except Exception:
            return False

    # ---- rollout path ----------------------------------------------------------------------

    def _compatibility(self, template: dict) -> str | None:
        """None when the current host may restore this template, else the reason it may not."""
        expected = template.get("host_identity") if isinstance(template.get("host_identity"), dict) else {}
        current = inventory.host_identity(self.runner)
        for key in _COMPAT_KEYS:
            if not expected.get(key) or not current.get(key):
                return "snapshot host identity unknown (" + key + ")"
            if expected[key] != current[key]:
                return "snapshot host mismatch on " + key
        version = template.get("firecracker_version")
        if version and self.firecracker_version and version != self.firecracker_version:
            return "firecracker version differs from the snapshot's"
        return None

    def acquire(self, env: EnvBundle, level=None, name=None) -> Sandbox:
        """Restore a snapshot of a prepared env. L2 is the only level; anything else is "unsupported_level"."""
        level = self.choose_level(env, level)
        self._check_template(env)
        template = self._templates.get(env.digest)
        if template is None:
            raise SandboxError("not prepared: env " + env.id + " has no snapshot template; the build pipeline must run prepare() first",
                               reasons.ACQUIRE_FAILED)
        if self.supervisor is None:
            raise SandboxError("unsupported: firecracker restore needs a VMSupervisor that provides a per-sandbox rootfs",
                               reasons.UNSUPPORTED)
        reason = self._compatibility(template)
        if reason is not None:
            raise SandboxError("refusing to restore snapshot: " + reason, reasons.ACQUIRE_FAILED)
        for key in ("snapshot_path", "mem_file_path"):
            if not os.path.isfile(str(template[key])):
                raise SandboxError("snapshot template file is missing: " + str(template[key]), reasons.ACQUIRE_FAILED)
        if name is None:
            name = "vm-" + env.digest[:12] + "-" + uuid.uuid4().hex[:8]
        if name in self._live:
            raise SandboxError("sandbox name is already in use: " + name, reasons.ACQUIRE_FAILED)
        socket_path = self.api_socket_template.format(name=name)
        rootfs = self.supervisor.rootfs_for(name, template)
        load = {"snapshot_path": template["snapshot_path"],
                "mem_backend": {"backend_path": template["mem_file_path"], "backend_type": "File"},
                "resume_vm": False,
                "drive_overrides": [{"drive_id": DRIVE_ID, "path_on_host": rootfs}]}
        if self.vsock_uds_template:
            load["vsock_override"] = self.vsock_uds_template.format(name=name)
        conn = self._connect(socket_path)
        started = time.monotonic()
        try:
            self._request(conn, "PUT", "/snapshot/load", load)
            self._request(conn, "PUT", "/actions/resume", {})
        except BaseException as exc:
            # A half-restored VM is not a sandbox; hand it back before the failure surfaces.
            attach_cleanup(exc, self._discard(socket_path, name, rootfs))
            raise
        finally:
            _closed(conn)
        restore_s = time.monotonic() - started
        self._live[name] = {"env_digest": env.digest, "socket_path": socket_path, "rootfs_path": rootfs}
        return Sandbox(name, self, env.digest, level, restore_s)

    def exec_in(self, sandbox: Sandbox, argv: list[str], timeout_s: float, workdir) -> ExecResult:
        """Run one command through the transport. A guest timeout comes back as `ExecResult.timed_out`; not raised."""
        if sandbox.id not in self._live:
            raise SandboxError("sandbox is not live: " + sandbox.id, reasons.PROTOCOL)
        if self.transport is None:
            raise SandboxError("unsupported: no exec transport configured", reasons.UNSUPPORTED)
        if workdir not in (None, "", "/"):
            # Refused, never ignored: the caller asked for a directory and this transport cannot provide one.
            raise SandboxError("unsupported: the vsock transport has no per-call workdir (asked for " + str(workdir) + ")",
                               reasons.UNSUPPORTED)
        returncode, out, err, timed_out, truncated = self.transport.exec(sandbox.id, argv, timeout_s)
        return ExecResult(returncode, out, err, bool(timed_out), bool(truncated), None)

    def release(self, sandbox: Sandbox) -> dict:
        """Reclaim the sandbox. A terminate that raises is "cleanup_unverified"; the sandbox stays tracked.

        One that answers without confirming raises nothing and returns `cleanup_verified: False`.
        """
        entry = self._live.get(sandbox.id)
        if entry is None:
            return {"cleanup_verified": True, "already_released": True}
        try:
            terminated = bool(self.supervisor.terminate(sandbox.id, entry["socket_path"], entry["rootfs_path"])) if self.supervisor else None
        except Exception as exc:  # the supervisor is deployment code with its own error types
            # The error says in `detail` what its reason already says: the reclaim was attempted and not confirmed.
            raise SandboxError("firecracker terminate failed for " + sandbox.id + ": " + type(exc).__name__ + ": " + str(exc)
                               + "; the sandbox is still tracked", reasons.CLEANUP_UNVERIFIED,
                               detail={"cleanup_verified": False}) from exc
        socket_removed = not os.path.exists(entry["socket_path"])
        deadline = time.monotonic() + self.terminate_timeout_s
        while not socket_removed and time.monotonic() < deadline:
            time.sleep(0.05)
            socket_removed = not os.path.exists(entry["socket_path"])
        # Verified only when the supervisor confirmed the process and disk are gone AND the socket is gone.
        verified = terminated is True and socket_removed
        if verified:
            self._live.pop(sandbox.id, None)
        return {"cleanup_verified": verified, "process_terminated": terminated, "socket_removed": socket_removed}
