#!/usr/bin/env python3
"""Docker provider: a thin adapter over the RSI-Infra v0.4.1 `Platform` object.

STATE = "需节点验证". This adapter was written against the v0.4.1 contract
(`CONTRACT.md`, `sandbox_platform/runtime.py`, `assets.py`) and has NEVER been run
against real Docker or a real v0.4.1 platform. Its tests use a stub that records
calls. Nothing here is evidence that containers start, that mounts work, or about
any timing.

Scope: turn an `EnvBundle` into one v0.4.1 sandbox spec (a single component
"main"), hand it to `platform.create`, map `execute` and `destroy` onto the
platform. The platform object is passed in already constructed; this module does
not import `sandbox_platform` and only needs `create`, `execute`, `destroy` and
`inspect` on the object it is given.

What this provider is NOT:
- It has no memory snapshot. Every acquire is a new workspace plus a new
  container from the image, which is L1/L2 and nothing higher.
- It is not a VM (D05 is unmet here): the guest kernel is the host kernel and
  the architecture is the Docker daemon's.
- `prepare` is the L4 build-pipeline entry and raises "not verified": the
  pipeline that builds images, proves them and publishes them does not exist yet.

How `EnvBundle` maps onto the v0.4.1 spec:
- `template["image"]`          -> a generated base manifest `{"kind": "base", "image": ...}`.
  `template["base_manifest"]`  -> a node path to an already-published base manifest.
  `template["toolkits"]`, `template["workspace"]` -> node paths to published manifests, passed through.
  `template["architecture"]`   -> the generated base manifest's `architecture` (native, amd64, arm64).
  These five are the behavioural template keys (`core.TEMPLATE_BEHAVIOURAL_KEYS`) this adapter
  honours. The sixth, `template["machine_config"]`, is refused: a container has no machine config
  to set, and it is never skipped. `template["digest"]` is a declaration by whoever built the
  template; nothing here checks it.
  `image` or `architecture` together with `base_manifest` is refused too: the manifest is a node
  path this adapter cannot read, so it cannot confirm the manifest still is that image.
- writable `data` entries      -> owned named volumes `{"name", "target": mount}`.
  "empty" (`writable: true`): created EMPTY for every rollout, nothing is restored, and the env
  keeps its own recovery level (L1/L2). "seeded": its state would have to be restored for every
  rollout, which needs a storage snapshot this adapter does not have; refused.
- read-only `data` entries     -> cannot be expressed: v0.4.1 has no read-only host bind, only a
  copied /workspace or named volumes. Refused by default. Pass
  `allow_readonly_data_unmounted=True` to record them in `data-ro.json` beside the
  spec instead; they must then be baked into the image by the build pipeline, and
  the post-restore probe is what will catch it if they were not.
- `resources`                 -> cpu_cores (required), memory_bytes (required), pids, and
  disk_reservation_bytes (spec level). Other keys are refused.
- `network`                   -> none or internal. The contract refuses "external" before an
                                  EnvBundle exists; this adapter refuses it again for a bundle
                                  built any other way.
- `meta.workdir`, `meta.user` -> component workdir and user. Any other `meta` key is refused:
                                  nothing an env declares is silently ignored.

Spec files: written to `spec_dir/<name>./{spec.json, base.json[, data-ro.json]}` when
`spec_dir` is given, and kept after destroy as evidence (the platform's manifest
cites `spec_path`). Without `spec_dir` they go to an anonymous temp dir that is
removed on destroy.

Per-call `exec(workdir=...)`: v0.4.1 `execute` has no workdir parameter. The request is accepted
only when it names the directory `meta.workdir` already set (a no-op). Anything else is refused,
including "/" when `meta.workdir` is unset: it is never quietly ignored. So a probe that sets
`workdir` passes only when it is exactly `env.meta.workdir`; any other value fails the
post-restore gate with reason "probe_failed".

Every `SandboxError` raised here carries a `reason` (`reasons.py`): a level this adapter does
not support is "unsupported_level"; an env it cannot honour is "unsupported"; a failed `create`
is "acquire_failed"; a failed `execute` is "guest_failed"; a failed `destroy` is
"cleanup_unverified", and that error also carries `detail={"cleanup_verified": False}`: the
sandbox was not reclaimed and is still tracked here.

The spec directory removed after a failed `create` is host scratch, not a sandbox: nothing was
obtained when `create` raised, so that error carries no cleanup detail.
"""
from __future__ import annotations

from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
import uuid

from ..core.bundles import EnvBundle, writable_mode
from ..core.errors import SandboxError
from ..core.io import atomic_json
from . import reasons
from .levels import RecoveryLevel
from .provider import (TEMPLATE_ARCHITECTURES, Capabilities, ExecResult, Sandbox, SandboxProvider,
                       require_honoured_template)

STATE = "需节点验证"

COMPONENT = "main"
PLATFORM_METHODS = ("create", "execute", "destroy", "inspect")
# Mirrors sandbox_platform.runtime.NAME; the platform enforces it on the node.
_NAME = re.compile(r"[a-z][a-z0-9-]{0,62}\Z")
_RESOURCE_KEYS = ("cpu_cores", "memory_bytes", "pids", "disk_reservation_bytes")
# Same pattern as sandbox_platform.assets.compose for `user`.
_USER = re.compile(r"[A-Za-z0-9_.-]+(?::[A-Za-z0-9_.-]+)?")
# The behavioural template keys this adapter implements. The others are refused, never skipped.
_HONOURED_TEMPLATE_KEYS = frozenset({"image", "base_manifest", "toolkits", "workspace", "architecture"})


def _slug(text, fallback: str) -> str:
    """A v0.4.1 sandbox name: lowercase, starts with a letter."""
    slug = re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9-]+", "-", str(text).lower())).strip("-")
    if not slug:
        return fallback
    return slug if slug[0].isalpha() else fallback + "-" + slug


def _asset_id(text, fallback: str) -> str:
    """A v0.4.1 asset identifier: [A-Za-z0-9][A-Za-z0-9_.-]{0,127}. Digits and dots are kept."""
    value = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(text)).strip("-")[:128]
    return value if value and re.match(r"[A-Za-z0-9]", value) else fallback


class DockerProvider(SandboxProvider):
    """Adapter over a constructed v0.4.1 `Platform`. STATE = 需节点验证; see the module docstring."""

    name = "docker"

    def __init__(self, platform, project: str, spec_dir=None, allow_readonly_data_unmounted: bool = False,
                 ready_argv=None):
        for method in PLATFORM_METHODS:
            if not callable(getattr(platform, method, None)):
                raise SandboxError("docker platform object has no " + method + " method", reasons.PROTOCOL)
        self.platform = platform
        self.project = _slug(project, "rsi")[:40]
        self.spec_root = Path(spec_dir) if spec_dir else None
        self.keep_specs = spec_dir is not None
        self.allow_readonly_data_unmounted = bool(allow_readonly_data_unmounted)
        self.ready_argv = [str(item) for item in ready_argv] if ready_argv else None
        self._live: dict[str, dict] = {}

    def capabilities(self) -> Capabilities:
        return Capabilities(
            provider=self.name, levels=(RecoveryLevel.L1, RecoveryLevel.L2), snapshot=False, fork=False, arch=None,
            notes=("written against the v0.4.1 contract; never run against real Docker (" + STATE + ")",
                   "containers, not VMs: no memory snapshot, host kernel, daemon architecture",
                   "arch is None because only the Docker daemon knows it; ask platform.inventory() on the node",
                   "read-only data cannot be bind-mounted through the v0.4.1 spec",
                   "refuses template.machine_config and seeded data entries: a container can honour neither"))

    def prepare(self, env: EnvBundle) -> dict:
        raise SandboxError("not verified: the L4 build pipeline (build image, smoke test, publish with proof) is not implemented",
                           reasons.UNSUPPORTED)

    def _call(self, method: str, *args, reason: str, detail: dict | None = None, **kwargs):
        """Call `platform.<method>`. `reason` is what a failure of that call means for the caller.

        `detail` is the machine-readable fact that goes with that reason; it is given where the
        call is made, and `tests/sandbox/test_reasons.py` checks it there, as it does the reason.
        """
        target = getattr(self.platform, method, None)
        if not callable(target):
            raise SandboxError("docker platform object has no " + method + " method", reasons.PROTOCOL)
        try:
            return target(*args, **kwargs)
        except SandboxError:
            raise
        except Exception as exc:  # the platform raises its own error type, which must not be imported here
            raise SandboxError("docker platform " + method + " failed: " + type(exc).__name__ + ": " + str(exc),
                               reason, detail) from exc

    def build_spec(self, env: EnvBundle, name: str) -> tuple[dict, dict | None, list[dict]]:
        """Pure: the v0.4.1 spec, the base manifest to generate (or None), and read-only entries left unmounted.

        Refuses, with reason "unsupported", an env this adapter cannot honour: a behavioural template
        key it does not implement, a seeded data entry, a network the spec cannot express, or a
        `resources` / `meta` key it would otherwise have to drop.
        """
        template, resources = env.template, env.resources
        require_honoured_template(env, _HONOURED_TEMPLATE_KEYS, self.name)
        unknown = sorted(set(resources) - set(_RESOURCE_KEYS))
        if unknown:
            raise SandboxError("unsupported env resources for docker: " + ", ".join(unknown), reasons.UNSUPPORTED)
        cpu, memory = resources.get("cpu_cores"), resources.get("memory_bytes")
        if isinstance(cpu, bool) or not isinstance(cpu, (int, float)) or cpu <= 0:
            raise SandboxError("env resources must declare a positive cpu_cores for docker", reasons.UNSUPPORTED)
        if isinstance(memory, bool) or not isinstance(memory, int) or memory < 1:
            raise SandboxError("env resources must declare an integer memory_bytes >= 1 for docker", reasons.UNSUPPORTED)
        if env.network not in ("none", "internal"):
            raise SandboxError("unsupported env network for docker: v0.4.1 accepts none or internal, got " + str(env.network),
                               reasons.UNSUPPORTED)

        # base_manifest is a node path this adapter cannot read, so it cannot confirm that the
        # published manifest still is `image` / `architecture`. Both declared is refused, not resolved.
        if "base_manifest" in template and "image" in template:
            raise SandboxError("unsupported: env template declares both image (" + str(template["image"])
                               + ") and base_manifest; docker would run the base manifest's image and cannot honour image",
                               reasons.UNSUPPORTED)
        if "base_manifest" in template and "architecture" in template:
            raise SandboxError("unsupported: env template declares both architecture (" + str(template["architecture"])
                               + ") and base_manifest, which carries its own architecture; docker cannot honour architecture here",
                               reasons.UNSUPPORTED)
        published, base = template.get("base_manifest"), None
        if "base_manifest" in template:
            if not isinstance(published, str) or not published:
                raise SandboxError("env template base_manifest must be a node path to a published base manifest", reasons.UNSUPPORTED)
            base_path = published
        else:
            image = template.get("image")
            if not isinstance(image, str) or not image or image.startswith("-") or any(c.isspace() for c in image):
                raise SandboxError("env template needs an image reference (or a node base_manifest path) for docker", reasons.UNSUPPORTED)
            architecture = template.get("architecture", "native")
            if architecture not in TEMPLATE_ARCHITECTURES:
                raise SandboxError("env template architecture must be native, amd64 or arm64", reasons.UNSUPPORTED)
            base = {"schema_version": 1, "kind": "base", "id": _asset_id(self.project + "-" + env.id, "base"),
                    "version": _asset_id(env.version, "1"), "image": image, "architecture": architecture}
            base_path = "base.json"

        volumes, unmounted, targets = [], [], set()
        for index, entry in enumerate(env.data):
            mode = writable_mode(entry)
            target = entry.get("mount")
            if mode == "seeded":
                raise SandboxError("unsupported: docker cannot honour a seeded env data entry (mount " + str(target)
                                   + "): restoring a data directory needs a storage snapshot this provider does not have",
                                   reasons.UNSUPPORTED)
            if mode == "empty":
                if not isinstance(target, str) or not target.startswith("/") or ".." in target.split("/"):
                    raise SandboxError("writable env data entry needs an absolute mount path without '..'", reasons.UNSUPPORTED)
                normalized = str(PurePosixPath(target))
                # Same rules as sandbox_platform.assets.compose, refused here with a plain reason.
                if normalized == "/" or normalized == "/workspace" or normalized.startswith("/workspace/"):
                    raise SandboxError("unsupported: a v0.4.1 volume cannot replace the root or /workspace (mount " + target + ")",
                                       reasons.UNSUPPORTED)
                if any(normalized in PurePosixPath(other).parents or PurePosixPath(other) in PurePosixPath(normalized).parents
                       for other in targets):
                    raise SandboxError("unsupported: v0.4.1 volume targets cannot overlap (" + target + ")", reasons.UNSUPPORTED)
                targets.add(normalized)
                # Created empty by the platform. Nothing is written into it before the rollout starts.
                volumes.append({"name": "data-" + str(index), "target": target})
            else:
                unmounted.append(dict(entry))
        if unmounted and not self.allow_readonly_data_unmounted:
            raise SandboxError("unsupported: " + str(len(unmounted)) + " read-only env data entry "
                               + "cannot be mounted through the v0.4.1 spec; bake it into the template image, "
                               + "or pass allow_readonly_data_unmounted=True", reasons.UNSUPPORTED)

        # Everything env.meta declares is either honoured exactly or refused; nothing is silently ignored.
        unknown_meta = sorted(set(env.meta) - {"workdir", "user"})
        if unknown_meta:
            raise SandboxError("unsupported env meta keys for docker: " + ", ".join(unknown_meta), reasons.UNSUPPORTED)
        workdir, user = env.meta.get("workdir"), env.meta.get("user")
        if "workdir" in env.meta and (not isinstance(workdir, str) or not workdir.startswith("/") or ".." in workdir.split("/")):
            raise SandboxError("env meta workdir must be an absolute container path without '..'", reasons.UNSUPPORTED)
        if "user" in env.meta and (not isinstance(user, str) or not _USER.fullmatch(user)):
            raise SandboxError("env meta user must be a uid or name with an optional gid or group, as v0.4.1 requires",
                               reasons.UNSUPPORTED)

        component: dict = {"name": COMPONENT, "base": base_path, "command": ["sleep", "infinity"], "environment": {},
                           "resources": {"cpu_cores": cpu, "memory_bytes": memory}}
        for key in ("toolkits", "workspace"):
            if key not in template:
                continue
            value = template[key]
            if value is None or value == "" or value == [] or value == {}:
                continue  # declared empty: there is nothing to attach
            component[key] = value
        if "pids" in resources:
            component["resources"]["pids"] = resources["pids"]
        if workdir:
            component["workdir"] = workdir
        if user:
            component["user"] = user
        if self.ready_argv:
            component["ready"] = {"argv": self.ready_argv, "timeout_s": 30}
        if volumes:
            component["volumes"] = volumes
        spec: dict = {"schema_version": 1, "name": name, "components": [component], "network": env.network,
                      "ttl_s": env.ttl_s}
        if "disk_reservation_bytes" in resources:
            spec["disk_reservation_bytes"] = resources["disk_reservation_bytes"]
        return spec, base, unmounted

    def _write_spec(self, env: EnvBundle, name: str) -> Path:
        spec, base, unmounted = self.build_spec(env, name)
        if self.spec_root:
            self.spec_root.mkdir(parents=True, exist_ok=True)
            folder = Path(tempfile.mkdtemp(prefix=name + ".", dir=self.spec_root))
        else:
            folder = Path(tempfile.mkdtemp(prefix="rsi-sandbox-spec-"))
        try:
            if base is not None:
                atomic_json(folder / "base.json", base)
            if unmounted:
                atomic_json(folder / "data-ro.json",
                            {"note": "not mounted by v0.4.1; must be inside the image", "entries": unmounted})
            atomic_json(folder / "spec.json", spec)
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return folder / "spec.json"

    def acquire(self, env: EnvBundle, level=None, name=None) -> Sandbox:
        """Restore a sandbox at the lowest supported level that is at least `env.recovery_level`.

        Refuses with "unsupported_level" when that level is above L2, with "unsupported" when the
        env carries something `build_spec` cannot honour, and with "acquire_failed" when the
        platform's `create` does. Nothing is created before the env has passed every check.
        """
        level = self.choose_level(env, level)
        if name is None:
            name = "rsi-" + _slug(env.id, "env")[:40] + uuid.uuid4().hex[:8]
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise SandboxError("sandbox name must be 1-63 lowercase letters, digits or hyphens starting with a letter",
                               reasons.PROTOCOL)
        if name in self._live:
            raise SandboxError("sandbox name is already in use: " + name, reasons.ACQUIRE_FAILED)
        spec_path = self._write_spec(env, name)
        try:
            created = self._call("create", spec_path, name, reason=reasons.ACQUIRE_FAILED)
        except BaseException:
            shutil.rmtree(spec_path.parent, ignore_errors=True)
            raise
        if not isinstance(created, dict) or created.get("name", name) != name:
            shutil.rmtree(spec_path.parent, ignore_errors=True)
            raise SandboxError("docker create did not return a manifest for " + name, reasons.ACQUIRE_FAILED)
        timings = created.get("timings_s")
        total = timings.get("total") if isinstance(timings, dict) else None
        # Not reported by the platform stays None (unmeasured). It is never turned into zero.
        restore_s = float(total) if isinstance(total, (int, float)) and not isinstance(total, bool) else None
        configured = env.meta.get("workdir")
        self._live[name] = {"env_digest": env.digest, "spec_dir": str(spec_path.parent),
                            "allocation": created.get("allocation"),
                            "workdir": None if configured is None else str(PurePosixPath(configured))}
        return Sandbox(name, self, env.digest, level, restore_s)

    def exec_in(self, sandbox: Sandbox, argv: list[str], timeout_s: float, workdir) -> ExecResult:
        """Run one command. A guest timeout comes back as `ExecResult.timed_out`; it is not raised."""
        if sandbox.id not in self._live:
            raise SandboxError("sandbox is not live: " + sandbox.id, reasons.PROTOCOL)
        # v0.4.1 execute has no per-call workdir. A request is honoured only when it asks for the
        # directory this sandbox already runs in; anything else is refused, never quietly ignored.
        configured = self._live[sandbox.id]["workdir"]
        if workdir not in (None, "") and (configured is None or str(PurePosixPath(workdir)) != configured):
            raise SandboxError("unsupported: v0.4.1 execute has no per-call workdir (asked for " + str(workdir)
                               + ", this sandbox runs in " + str(configured) + "); set env.meta.workdir", reasons.UNSUPPORTED)
        raw = self._call("execute", sandbox.id, COMPONENT, argv, timeout_s, reason=reasons.GUEST_FAILED)
        if not isinstance(raw, dict) or "returncode" not in raw:
            raise SandboxError("docker execute returned no result", reasons.PROTOCOL)
        elapsed = raw.get("elapsed_s")
        duration = float(elapsed) if isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool) else None
        return ExecResult(raw.get("returncode"), str(raw.get("stdout", "")), str(raw.get("stderr", "")),
                          bool(raw.get("timed_out")), bool(raw.get("truncated")), duration)

    def release(self, sandbox: Sandbox) -> dict:
        """Reclaim the sandbox. A `destroy` that fails raises "cleanup_unverified"; the sandbox stays tracked.

        A `destroy` that answers but cannot confirm the reclaim returns `cleanup_verified: False`
        instead of raising: the platform said something, and the caller reads the verdict.
        """
        entry = self._live.get(sandbox.id)
        if entry is None:
            return {"cleanup_verified": True, "already_released": True}
        # Destroy first. If it raises, the sandbox stays tracked here and on the handle, so it can be retried.
        result = self._call("destroy", sandbox.id, reason=reasons.CLEANUP_UNVERIFIED, detail={"cleanup_verified": False})
        self._live.pop(sandbox.id, None)
        # An explicitly chosen spec_dir is where specs are kept as evidence: the platform's manifest cites
        # spec_path and the base provenance. The anonymous temp dir of a provider without one is removed.
        if not self.keep_specs:
            shutil.rmtree(entry["spec_dir"], ignore_errors=True)
        cleanup = result.get("cleanup") if isinstance(result, dict) else None
        # Honest by construction: verified only when the platform itself verified the reclaim.
        if isinstance(cleanup, dict):
            return {"cleanup_verified": cleanup.get("verified") is True, "errors": list(cleanup.get("errors", [])),
                    "allocation": entry.get("allocation"), "spec_dir": entry["spec_dir"]}
        return {"cleanup_verified": False, "errors": ["destroy returned no cleanup record"],
                "allocation": entry.get("allocation")}

    def inspect(self, sandbox: Sandbox) -> dict:
        """Pass-through to the platform's inspect; raises SandboxError ("guest_failed") if the platform does."""
        return self._call("inspect", sandbox.id, reason=reasons.GUEST_FAILED)
