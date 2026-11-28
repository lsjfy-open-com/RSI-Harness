#!/usr/bin/env python3
"""The sandbox provider interface and the post-restore probe gate.

Scope: what the runner may call. A provider turns an `EnvBundle` into a `Sandbox`;
`restore_and_probe` is the only sanctioned way to get one, because a restore whose
result was not checked is not a known state (design doc §2.3).

Two rules from the contract (`core.bundles`) are applied here, once, for every provider:
- where a data entry appears in the guest is `core.guest_location`; `guest_path` below
  only delegates to it;
- a behavioural template key (`core.TEMPLATE_BEHAVIOURAL_KEYS`) is honoured or the env is
  refused: `require_honoured_template`. `template["digest"]` is a declaration by whoever
  built the template and is not checked by anything here.

Every `SandboxError` raised in this package carries a `reason` from `core.SANDBOX_REASONS`
(see `reasons.py`). Messages are for people; callers branch on `reason`.

Wherever this package destroys a sandbox because something else failed, and that cleanup
could itself have failed, the `SandboxError` that reports the failure also carries
`detail={"cleanup_verified": bool}`: True only when the provider confirmed the reclaim.
An error raised before anything was held carries no such detail, so a caller can tell
"nothing to clean up" (absent) from "cleaned up and not confirmed" (False).
`tests/sandbox/test_reasons.py` checks this statically, over the same ground as the reasons.

Limitations: this module never starts anything itself. `fake.py`, `docker.py` and
`firecracker.py` implement the interface; only `fake.py` is exercised for real on
this machine.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import math

from ..core.bundles import TEMPLATE_BEHAVIOURAL_KEYS, EnvBundle, guest_location
from ..core.errors import SandboxError
from ..core.io import digest_bytes
from . import reasons
from .levels import RecoveryLevel, coerce, select_level

#: Values a provider may accept for `template.architecture`. "native" defers to the host.
TEMPLATE_ARCHITECTURES = ("native", "amd64", "arm64")


@dataclass(frozen=True)
class Capabilities:
    """What a provider can honestly deliver. `None` means "not determined"."""

    provider: str
    levels: tuple[RecoveryLevel, ...]
    snapshot: bool
    fork: bool
    arch: str | None
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExecResult:
    """One command run inside a sandbox. `duration_s` of None means "not measured"."""

    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool
    truncated: bool
    duration_s: float | None


@dataclass(frozen=True)
class ProbeResult:
    """Outcome of the post-restore probe. Digests are over the stdout bytes.

    `sandbox` is the environment that passed and is now the caller's to destroy.
    It is None only when nothing was acquired, which this function never returns
    on the success path.
    """

    passed: bool
    checks: list[dict] = field(default_factory=list)
    restore_s: float | None = None
    level_used: RecoveryLevel | None = None
    sandbox: "Sandbox | None" = None

    def to_dict(self) -> dict:
        return {"passed": self.passed, "checks": list(self.checks), "restore_s": self.restore_s,
                "level_used": None if self.level_used is None else self.level_used.code,
                "sandbox_id": None if self.sandbox is None else self.sandbox.id}


class _ProbeFailed(SandboxError):
    """Internal: one probe did not match. Never reaches a caller; the gate re-raises with its own message."""

    def __init__(self, message: str):
        super().__init__(message, reasons.PROBE_FAILED)


def guest_path(entry: dict) -> str | None:
    """Where an `env.data` entry appears inside the guest; None when it is not placed there.

    The contract owns this rule (`core.bundles.guest_location`): `guest_path` wins, else
    `mount` plus the basename of the asset `path`. This function is that one under the
    name the sandbox package has always used. It holds no rule of its own.
    """
    return guest_location(entry)


def require_honoured_template(env: EnvBundle, honoured, provider: str) -> None:
    """Refuse an env whose template carries a behavioural key the provider cannot honour.

    `core.TEMPLATE_BEHAVIOURAL_KEYS` are the keys that change how an environment is
    materialised. A provider either honours each one it finds or refuses the env here;
    it never skips one. Every other template key is descriptive and may be ignored.
    `honoured` is the set of keys the calling provider implements.
    """
    skipped = [key for key in TEMPLATE_BEHAVIOURAL_KEYS if key in env.template and key not in honoured]
    if skipped:
        raise SandboxError("unsupported: " + provider + " cannot honour env template key(s): " + ", ".join(skipped)
                           + "; remove them or use a provider that honours them", reasons.UNSUPPORTED)


class Sandbox:
    """A handle on one restored environment. One sandbox belongs to one rollout."""

    def __init__(self, id: str, provider: "SandboxProvider", env_digest: str, level, restore_s: float | None = None):
        if not isinstance(id, str) or not id:
            raise SandboxError("sandbox id must be a non-empty string", reasons.PROTOCOL)
        self.id = id
        self.provider = provider
        self.env_digest = env_digest
        self.level = coerce(level)
        self.restore_s = restore_s
        self.destroyed = False
        self._last_cleanup: dict | None = None

    @property
    def capabilities(self) -> Capabilities:
        return self.provider.capabilities()

    def exec(self, argv, timeout_s: float = 60, workdir=None) -> ExecResult:
        """Run one command. A guest timeout is reported as `ExecResult.timed_out`, never raised here."""
        if self.destroyed:
            raise SandboxError("sandbox is destroyed: " + self.id, reasons.PROTOCOL)
        if not isinstance(argv, (list, tuple)) or not argv or any(not isinstance(item, str) or "\x00" in item for item in argv):
            raise SandboxError("exec argv must be a non-empty list of strings without NUL", reasons.PROTOCOL)
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or not math.isfinite(timeout_s) or timeout_s <= 0:
            raise SandboxError("exec timeout must be a finite number > 0", reasons.PROTOCOL)
        result = self.provider.exec_in(self, list(argv), float(timeout_s), workdir)
        if not isinstance(result, ExecResult):
            raise SandboxError("provider " + self.provider.name + " did not return an ExecResult", reasons.PROTOCOL)
        return result

    def destroy(self) -> dict:
        """Release the environment. Safe to call twice; the first result is kept and re-reported."""
        if self.destroyed:
            return {**(self._last_cleanup or {"cleanup_verified": False}), "already_destroyed": True}
        result = self.provider.release(self)
        if not isinstance(result, dict):
            # The provider was asked to release and answered with nothing usable: nothing confirms the reclaim.
            raise SandboxError("provider " + self.provider.name + " release did not return a dict", reasons.PROTOCOL,
                               detail={"cleanup_verified": False})
        self.destroyed = True
        self._last_cleanup = {**result, "cleanup_verified": result.get("cleanup_verified") is True}
        return dict(self._last_cleanup)

    def snapshot(self) -> "Sandbox":
        if not self.capabilities.snapshot:
            raise SandboxError("unsupported: provider " + self.provider.name + " cannot snapshot", reasons.UNSUPPORTED)
        return self.provider.snapshot(self)

    def fork(self) -> "Sandbox":
        if not self.capabilities.fork:
            raise SandboxError("unsupported: provider " + self.provider.name + " cannot fork", reasons.UNSUPPORTED)
        return self.provider.fork(self)

    def to_dict(self) -> dict:
        return {"id": self.id, "provider": self.provider.name, "env_digest": self.env_digest,
                "level": self.level.code, "restore_s": self.restore_s, "destroyed": self.destroyed,
                "cleanup_verified": None if self._last_cleanup is None else self._last_cleanup["cleanup_verified"]}


class SandboxProvider(ABC):
    """Turns an EnvBundle into a sandbox. Build and restore are separate operations.

    A provider honours every behavioural template key it finds or refuses the env
    (`require_honoured_template`), and sets a `reason` on every `SandboxError` it raises.
    """

    name: str = "abstract"

    @abstractmethod
    def capabilities(self) -> Capabilities:
        """Declared honestly; `None` where the provider cannot tell."""

    def prepare(self, env: EnvBundle) -> dict:
        """Build-pipeline entry point, idempotent per env digest. Never called on the rollout path."""
        raise SandboxError("not verified: " + self.name + " has no build pipeline", reasons.UNSUPPORTED)

    @abstractmethod
    def acquire(self, env: EnvBundle, level=None, name=None) -> Sandbox:
        """Restore a sandbox at the lowest supported level that is at least `env.recovery_level`."""

    @abstractmethod
    def release(self, sandbox: Sandbox) -> dict:
        """Reclaim the sandbox. Returns at least {"cleanup_verified": bool}, true only if checked."""

    @abstractmethod
    def exec_in(self, sandbox: Sandbox, argv: list[str], timeout_s: float, workdir) -> ExecResult:
        """Run one command inside a live sandbox."""

    def snapshot(self, sandbox: Sandbox) -> Sandbox:
        raise SandboxError("unsupported: provider " + self.name + " cannot snapshot", reasons.UNSUPPORTED)

    def fork(self, sandbox: Sandbox) -> Sandbox:
        raise SandboxError("unsupported: provider " + self.name + " cannot fork", reasons.UNSUPPORTED)

    def choose_level(self, env: EnvBundle, level=None) -> RecoveryLevel:
        """Apply the level rule against this provider's declared levels.

        `level` can only raise the bar: the requirement is the higher of the env's
        declared minimum and the caller's request, never lower.
        """
        required = coerce(env.recovery_level)
        if level is not None:
            required = max(required, coerce(level))
        return select_level(required, self.capabilities().levels)


def restore_and_probe(provider: SandboxProvider, env: EnvBundle, level=None, probe_timeout_s: float = 60.0,
                      require_probe: bool = True) -> ProbeResult:
    """Acquire a sandbox and refuse it unless every declared probe matches.

    Each probe command's stdout is hashed and compared with `stdout_sha256`; the
    command must also exit 0 without timing out or truncating. A probe may set
    `timeout_s`, which replaces `probe_timeout_s` for that command, and `workdir`,
    which is passed to the exec as the per-call working directory. A provider that
    cannot honour a per-call workdir refuses it, and the gate fails: a `workdir` is
    never dropped. `workdir` is passed only when the probe sets one.

    On any failure the sandbox is destroyed before `SandboxError(..., "probe_failed")`
    is raised, so recovery drift never reaches a rollout. An env with no probe is
    refused by default: nothing checked is not "passed".

    On success the result carries the live sandbox in `ProbeResult.sandbox`; the
    caller owns it from then on and must destroy it.

    Raises `SandboxError` with reason "probe_failed" for everything the gate catches,
    and "protocol" when it is called with something that is not an EnvBundle or an
    unusable `probe_timeout_s`. A failure inside `provider.acquire` is re-raised as it
    was, with its own reason: nothing was held, so it is not a probe failure.

    Once a sandbox was held, the error also carries `detail={"cleanup_verified": bool}`:
    whether the destroy that followed the failure was confirmed. The reason stays
    "probe_failed" either way; the cleanup outcome is a fact about the failure, not a
    second cause. The one exception is an interrupt (KeyboardInterrupt, SystemExit):
    it keeps its type, the sandbox is still released, and that release's outcome cannot
    be attached to it.
    """
    if not isinstance(env, EnvBundle):
        raise SandboxError("restore_and_probe needs an EnvBundle", reasons.PROTOCOL)
    if require_probe and not env.probe:
        raise SandboxError("post-restore probe failed: env " + env.id + " declares no probe", reasons.PROBE_FAILED)
    for item in env.probe:
        if not isinstance(item, dict) or not isinstance(item.get("stdout_sha256"), str):
            raise SandboxError("post-restore probe failed: env " + env.id + " has a probe without stdout_sha256",
                               reasons.PROBE_FAILED)
        # core validates both for bundles built with EnvBundle.from_dict. Checked again here so that
        # a bundle built any other way is refused before a sandbox is acquired, not while one is held.
        workdir, timeout_s = item.get("workdir"), item.get("timeout_s")
        if workdir is not None and (not isinstance(workdir, str) or not workdir.startswith("/") or workdir == "/"
                                    or ".." in workdir.split("/") or "\x00" in workdir):
            raise SandboxError("post-restore probe failed: env " + env.id + " has a probe whose workdir is not an absolute guest path without '..'",
                               reasons.PROBE_FAILED)
        if timeout_s is not None and (isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float))
                                      or not math.isfinite(timeout_s) or timeout_s <= 0):
            raise SandboxError("post-restore probe failed: env " + env.id + " has a probe whose timeout_s is not a finite number > 0",
                               reasons.PROBE_FAILED)
    if isinstance(probe_timeout_s, bool) or not isinstance(probe_timeout_s, (int, float)) or not math.isfinite(probe_timeout_s) or probe_timeout_s <= 0:
        raise SandboxError("probe timeout must be a finite number > 0", reasons.PROTOCOL)

    sandbox = None
    checks: list[dict] = []
    cause: BaseException | None = None
    try:
        sandbox = provider.acquire(env, level=level)
        for item in env.probe:
            argv = [str(part) for part in item["argv"]]
            workdir = item.get("workdir")
            timeout_s = float(item["timeout_s"]) if item.get("timeout_s") is not None else float(probe_timeout_s)
            result = sandbox.exec(argv, timeout_s=timeout_s, workdir=workdir)
            actual = digest_bytes(result.stdout.encode("utf-8"))
            passed = (actual == item["stdout_sha256"] and result.returncode == 0
                      and not result.timed_out and not result.truncated)
            checks.append({"argv": argv, "expected_sha256": item["stdout_sha256"], "actual_sha256": actual,
                           "passed": passed, "returncode": result.returncode, "timed_out": result.timed_out,
                           "truncated": result.truncated, "timeout_s": timeout_s, "workdir": workdir})
            if not passed:
                # Digests only: stdout itself may be data and does not belong in an error message.
                raise _ProbeFailed("probe " + " ".join(argv) + " (env " + env.id + ") digest or exit status mismatch")
        return ProbeResult(True, checks, sandbox.restore_s, sandbox.level, sandbox)
    except _ProbeFailed as exc:
        detail = str(exc)
    except SandboxError as exc:
        if sandbox is None:
            raise  # acquisition itself failed; nothing was ever held
        detail = str(exc)
    except BaseException as exc:
        # Nothing held: the original failure stands as-is.
        if sandbox is None:
            raise
        # An interrupt is the operator's decision; clean up but do not disguise it as a probe failure.
        # Its type is not ours, so the cleanup outcome cannot be put on it.
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            _cleanup_after_failure(sandbox)
            raise
        # A bug inside the gate must not leak the sandbox; its traceback is kept as the cause.
        detail = type(exc).__name__ + " during probe"
        cause = exc
    # The probe failure is the cause and keeps the reason. Whether the cleanup that followed could be
    # verified is a fact about it: in the message for people, in `detail` for the caller.
    cleanup = _cleanup_after_failure(sandbox)
    raise SandboxError("post-restore probe failed: " + detail + cleanup["message"], reasons.PROBE_FAILED,
                       detail={"cleanup_verified": cleanup["cleanup_verified"]}) from cause


def gated_restore(provider: SandboxProvider, **gate_options):
    """`(env, level) -> Sandbox`: the probe gate shaped for a `restore(env, level)` injection point.

    Callers that accept a `restore` callable can be handed this to get a sandbox that
    passed `restore_and_probe`. On failure nothing is returned; the SandboxError
    propagates, and its `detail["cleanup_verified"]` says whether the failed sandbox
    was destroyed and confirmed (the gate destroys it either way).
    `runner.SandboxedWorkload` now calls `restore_and_probe` itself; this remains for
    other call sites with the same shape.
    """
    def restore(env: EnvBundle, level=None) -> Sandbox:
        return restore_and_probe(provider, env, level=level, **gate_options).sandbox

    return restore


def _cleanup_after_failure(sandbox: Sandbox) -> dict:
    """Destroy a sandbox that failed its probe; report honestly whether cleanup was verified.

    Returns `{"cleanup_verified": bool, "message": str}`. The bool is True only when the provider
    confirmed the reclaim (`Sandbox.destroy`), so it is False when destroy raised, and the
    message is the sentence the gate appends for people. A provider bug during cleanup must
    not hide the probe failure, so nothing is raised here.
    """
    try:
        cleanup = sandbox.destroy()
    except SandboxError as exc:
        return {"cleanup_verified": False, "message": "; cleanup raised " + str(exc) + "; cleanup_verified=false"}
    except Exception as exc:  # a provider bug during cleanup must not hide the probe failure
        return {"cleanup_verified": False, "message": "; cleanup raised " + type(exc).__name__ + ": " + str(exc)
                + "; cleanup_verified=false"}
    verified = cleanup.get("cleanup_verified") is True
    return {"cleanup_verified": verified, "message": "; cleanup_verified=" + str(verified).lower()}


def attach_cleanup(exc: BaseException, verified: bool) -> None:
    """Put the outcome of a cleanup-after-failure on the error that will report the failure.

    Sets `exc.detail["cleanup_verified"]`, keeping any facts already there. Only a `SandboxError`
    is ours to annotate: any other exception (an interrupt, a provider bug) is left untouched,
    because its type is the caller's to see. Call it with the result of a cleanup helper
    (`_cleanup_after_failure`, `firecracker._discard`) and then re-raise `exc`;
    `tests/sandbox/test_reasons.py` checks that every such helper's result reaches this or a `detail`.
    """
    if isinstance(exc, SandboxError):
        exc.detail = {**(exc.detail or {}), "cleanup_verified": verified is True}
