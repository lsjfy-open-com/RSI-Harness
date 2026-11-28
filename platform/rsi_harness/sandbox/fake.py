#!/usr/bin/env python3
"""In-process fake sandbox provider for tests. No subprocess, no socket, no container.

Scope: everything the provider interface needs so the runner, fleet and probe
gate can be unit-tested without Docker or KVM.

Limitations, stated plainly: this provider SIMULATES. `restore_s` and the
duration of `sleep` are numbers it is told to report, not measurements. It proves
control flow (level selection, probe gating, cleanup accounting) and nothing
about performance, isolation, or any real container or VM.

The guest is a dict of absolute path -> text, seeded from `env.data` entries that
`core.guest_location` places in the guest. A read-only entry is seeded with its
content and cannot be written. A writable "empty" entry places nothing: the rollout
gets a fresh writable space and no state is restored, at the env's own recovery
level. A "seeded" entry is seeded with its content and may be written; core raises
such an env to at least L3, so it needs `allow_l3=True` here. A file's default
content is the stand-in string "blob:<sha256>"; supply real text through
`contents={sha256: text}` when a probe should hash something meaningful. Exec
understands only:

    ["echo", text...]        ["cat", path]            ["true"]   ["false"]   ["fail"]
    ["write", path, text]    ["sleep", seconds]

`sleep` returns at once and reports `seconds` as its duration, or a timeout when
`seconds` exceeds the caller's `timeout_s`. Anything else raises SandboxError.

`handlers={command: fn}` teaches the fake one more command without subprocesses:
`fn(vm, argv, workdir)` returns `(returncode, stdout, stderr, timed_out, reported_s_or_None)` and may
write `vm.files` (a dict of absolute path to text). `vm` is the fake's internal
state and is not a stable interface.

The template is not modelled at all. Because a behavioural template key
(`core.TEMPLATE_BEHAVIOURAL_KEYS`) must be honoured or refused, the fake refuses any env
that carries one; descriptive keys such as `kind` and `digest` are ignored.
"""
from __future__ import annotations

import platform
import posixpath
import time

from ..core.bundles import EnvBundle, writable_mode
from ..core.errors import SandboxError
from ..core.io import digest_bytes
from . import reasons
from .levels import RecoveryLevel, coerce
from .provider import Capabilities, ExecResult, Sandbox, SandboxProvider, guest_path, require_honoured_template

DEFAULT_LEVELS = (RecoveryLevel.L0, RecoveryLevel.L1, RecoveryLevel.L2)
# The fake materialises no image, no toolkit and no machine: it honours no behavioural template key.
_HONOURED_TEMPLATE_KEYS = frozenset()


def content_for(sha256: str) -> str:
    """The stand-in file content a data entry gets when no real content is supplied."""
    return "blob:" + sha256


class _VM:
    __slots__ = ("id", "env", "files", "readonly", "level", "restore_s")

    def __init__(self, id, env, files, readonly, level, restore_s):
        self.id, self.env, self.files, self.readonly = id, env, files, readonly
        self.level, self.restore_s = level, restore_s


class FakeProvider(SandboxProvider):
    """Simulated provider. See the module docstring for what it does and does not prove."""

    name = "fake"

    def __init__(self, restore_s: dict | None = None, allow_l3: bool = False, restore_drift: dict | None = None,
                 drift_on_acquires=None, fail_exec_names=(), max_output_bytes: int | None = None,
                 contents: dict | None = None, acquire_error: str | None = None, fail_release: bool = False,
                 handlers: dict | None = None):
        self.restore_s = {level: 0.0 for level in RecoveryLevel}
        for key, value in (restore_s or {}).items():
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                raise ValueError("restore_s must map a level to a non-negative number")
            self.restore_s[coerce(key)] = float(value)
        # Extra commands other modules need for an in-process closed loop: {command: (vm, argv, workdir) -> 5-tuple}.
        self.handlers = dict(handlers or {})
        for command, handler in self.handlers.items():
            if not isinstance(command, str) or not command or not callable(handler):
                raise ValueError("handlers must map a command name to a callable")
        self.allow_l3 = bool(allow_l3)
        self.restore_drift = dict(restore_drift or {})
        # Acquire ordinals (1-based) on which drift is applied; None means on every acquire.
        self.drift_on_acquires = None if drift_on_acquires is None else {int(item) for item in drift_on_acquires}
        self.fail_exec_names = tuple(fail_exec_names)
        self.max_output_bytes = max_output_bytes
        self.acquire_error = acquire_error
        self.fail_release = bool(fail_release)
        self.contents = {}
        for sha, text in (contents or {}).items():
            if not isinstance(text, str) or digest_bytes(text.encode("utf-8")) != sha:
                raise ValueError("contents must map a sha256 to text with exactly that digest")
            self.contents[sha] = text
        self.live: dict[str, _VM] = {}
        self.acquires = 0
        self.releases = 0
        self.destroyed = 0
        self.forks = 0
        self.execs: list[dict] = []

    def capabilities(self) -> Capabilities:
        levels = DEFAULT_LEVELS + ((RecoveryLevel.L3,) if self.allow_l3 else ())
        return Capabilities(
            provider=self.name, levels=levels, snapshot=False, fork=self.allow_l3, arch=platform.machine(),
            notes=("simulates restore time and command duration; these are configured numbers, not measurements",
                   "proves nothing about performance, isolation, or any real container or VM",
                   "exec supports only echo, cat, true, false, fail, write and sleep",
                   "materialises nothing from the template: refuses any behavioural template key"))

    def prepare(self, env: EnvBundle) -> dict:
        return {"env_digest": env.digest, "prepared": True, "note": "fake has nothing to build"}

    def acquire(self, env: EnvBundle, level=None, name=None) -> Sandbox:
        if self.acquire_error is not None:
            raise SandboxError(self.acquire_error, reasons.ACQUIRE_FAILED)
        require_honoured_template(env, _HONOURED_TEMPLATE_KEYS, self.name)
        level = self.choose_level(env, level)
        if name is None:
            name = "fake-" + env.id + "-" + str(self.acquires + 1)
        if name in self.live:
            raise SandboxError("sandbox name is already in use: " + name, reasons.ACQUIRE_FAILED)
        files, readonly = self._seed(env)
        ordinal = self.acquires + 1
        if self.drift_on_acquires is None or ordinal in self.drift_on_acquires:
            for path, content in self.restore_drift.items():
                files[path] = content
        self.acquires += 1
        self.live[name] = _VM(name, env, files, readonly, level, self.restore_s[level])
        return Sandbox(name, self, env.digest, level, self.restore_s[level])

    def fork(self, sandbox: Sandbox) -> Sandbox:
        source = self._live(sandbox)
        self.forks += 1
        self.acquires += 1
        name = source.id + "-fork-" + str(self.forks)
        self.live[name] = _VM(name, source.env, dict(source.files), set(source.readonly), RecoveryLevel.L3, self.restore_s[RecoveryLevel.L3])
        return Sandbox(name, self, sandbox.env_digest, RecoveryLevel.L3, self.restore_s[RecoveryLevel.L3])

    def release(self, sandbox: Sandbox) -> dict:
        if sandbox.id not in self.live:
            return {"cleanup_verified": True, "already_released": True}
        self.releases += 1
        if self.fail_release:
            return {"cleanup_verified": False, "error": "simulated cleanup failure; sandbox still held"}
        del self.live[sandbox.id]
        self.destroyed += 1
        # Verified means checked: the registry must no longer hold this sandbox.
        return {"cleanup_verified": sandbox.id not in self.live}

    def exec_in(self, sandbox: Sandbox, argv: list[str], timeout_s: float, workdir) -> ExecResult:
        vm = self._live(sandbox)
        started = time.monotonic()
        returncode, out, err, timed_out, reported_s = self._run(vm, argv, timeout_s, workdir)
        truncated = False
        if self.max_output_bytes is not None:
            data, errors = out.encode("utf-8"), err.encode("utf-8")
            if len(data) + len(errors) > self.max_output_bytes:
                truncated = True
                data = data[:self.max_output_bytes]
                errors = errors[:max(0, self.max_output_bytes - len(data))]
            out, err = data.decode("utf-8", errors="ignore"), errors.decode("utf-8", errors="ignore")
        duration = reported_s if reported_s is not None else time.monotonic() - started
        self.execs.append({"sandbox": vm.id, "argv": list(argv), "timeout_s": timeout_s, "workdir": workdir, "returncode": returncode,
                          "timed_out": timed_out, "truncated": truncated})
        return ExecResult(returncode, out, err, timed_out, truncated, duration)

    def live_ids(self) -> list[str]:
        return sorted(self.live)

    def counters(self) -> dict:
        return {"acquires": self.acquires, "releases": self.releases, "destroyed": self.destroyed,
                "forks": self.forks, "execs": len(self.execs), "live": len(self.live)}

    def _live(self, sandbox: Sandbox) -> _VM:
        vm = self.live.get(sandbox.id)
        if vm is None:
            raise SandboxError("sandbox is not live: " + sandbox.id, reasons.PROTOCOL)
        return vm

    def _seed(self, env: EnvBundle):
        """The guest's files and its read-only paths, from `env.data`.

        The mode of an entry is core's (`writable_mode`): False, "empty" or "seeded".
        "empty" restores nothing, so nothing is placed; the space is writable because
        nothing marks it read-only.
        """
        files, readonly = {}, set()
        for entry in env.data:
            path = guest_path(entry)
            if path is None:
                continue
            mode = writable_mode(entry)
            if mode == "empty":
                continue
            sha = entry.get("sha256")
            files[path] = self.contents.get(sha, content_for(str(sha)))
            if mode is False:
                readonly.add(path)
        return files, readonly

    def _run(self, vm: _VM, argv: list[str], timeout_s: float, workdir):
        command = argv[0]
        if command in self.fail_exec_names:
            return 1, "", "simulated failure: " + command, False, None
        handler = self.handlers.get(command)
        if handler is not None:
            outcome = handler(vm, list(argv), workdir)
            if not isinstance(outcome, tuple) or len(outcome) != 5:
                raise SandboxError("fake handler for " + repr(command) + " must return (returncode, stdout, stderr, timed_out, reported_s)",
                                   reasons.PROTOCOL)
            return outcome

        def resolve(path: str) -> str:
            return posixpath.normpath(path if path.startswith("/") else posixpath.join(workdir or "/", path))

        if command == "echo":
            return 0, " ".join(argv[1:]) + "\n", "", False, None
        if command == "cat":
            path = resolve(argv[1])
            if path not in vm.files:
                return 1, "", "cat: " + path + ": no such file", False, None
            return 0, vm.files[path], "", False, None
        if command == "true":
            return 0, "", "", False, None
        if command == "false":
            return 1, "", "", False, None
        if command == "fail":
            return 1, "", "simulated failure", False, None
        if command == "write":
            path = resolve(argv[1])
            if path in vm.readonly:
                return 1, "", "write: " + path + ": read-only data mount", False, None
            vm.files[path] = argv[2]
            return 0, "", "", False, None
        if command == "sleep":
            try:
                seconds = float(argv[1])
            except (IndexError, ValueError):
                return 2, "", "sleep: missing or invalid seconds", False, None
            if seconds < 0:
                return 2, "", "sleep: negative seconds", False, None
            # Simulated: returns immediately and reports the configured duration.
            if seconds > timeout_s:
                return 124, "", "sleep: timed out", True, float(timeout_s)
            return 0, "", "", False, seconds
        raise SandboxError("unsupported: fake cannot run command " + repr(command), reasons.UNSUPPORTED)
