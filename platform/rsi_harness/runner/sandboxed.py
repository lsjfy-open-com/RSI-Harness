#!/usr/bin/env python3
"""Run a workload inside a sandbox (container or VM) instead of in-process.

Layout inside the guest: `<workspace>/harness/<files>`, `<workspace>/task.json` (the
gold-free view), `<workspace>/result.json`. `workspace` is the environment's declared
working directory (`env.meta["workdir"]`): the runner never passes a per-call working
directory, because neither real provider's guest protocol has one. The guest runner
(`runner_argv`) is deployment-specific, starts in that directory, and must write
`result.json` as `{"trace": [...], "output": {...}, "usage": {...}|null, "model": {...}|null}`.

The post-restore probe gate is not optional. Unless a caller injects its own `restore`
(and then takes over that responsibility, which is recorded as `probe_gate: "injected"`),
every sandbox comes from `sandbox.provider.restore_and_probe`: all of `env.probe` must
match, and an env with no probe is refused.

Limits, stated plainly:
- STATE = "需节点验证". The protocol is exercised in tests against the in-process fake
  provider only.
- The guest needs `sh`, `mkdir`, `dirname`, `printf`, `base64` and `cat`. Files are passed
  as base64 through positional parameters (never interpolated into the shell text), so
  they are bounded by the guest's command-line length limit; staging large files needs a
  different mechanism that does not exist yet.
- The host-side `chat` cannot cross the VM boundary. The guest reaches the model pool
  itself, so the host cannot count tokens per call: Trial.tokens is a dict of None values
  ("unmeasured", never 0). Usage the guest reports is kept in `meta.cleanup.guest_usage`.
- One SandboxedWorkload object is safe to share between threads; each `run` owns its sandbox.
"""
from __future__ import annotations

import base64
import json
import threading

from ..core.errors import ContractError, SandboxError
from ..sandbox.provider import restore_and_probe
from .workload import public_task

_WRITE_SCRIPT = 'mkdir -p "$(dirname "$1")" && printf %s "$2" | base64 -d > "$1"'


class SandboxedWorkload:
    STATE = "需节点验证"

    def __init__(self, workload, provider, env_bundle, runner_argv, restore=None, workspace: str | None = None,
                 exec_timeout_s: float = 600.0, probe_timeout_s: float = 60.0):
        if not isinstance(runner_argv, (list, tuple)) or not runner_argv or not all(isinstance(part, str) for part in runner_argv):
            raise ContractError("runner_argv must be a non-empty list of strings")
        meta = getattr(env_bundle, "meta", None)
        declared = meta.get("workdir") if isinstance(meta, dict) else None
        if workspace is None:
            workspace = declared
        if not isinstance(workspace, str) or not workspace.startswith("/") or ".." in workspace.split("/"):
            raise ContractError("workspace must be an absolute path without '..': set env.meta.workdir or pass workspace")
        if declared is not None and workspace != declared:
            # The guest starts in the environment's directory; a different one cannot be honoured.
            raise ContractError("workspace differs from env.meta.workdir (" + str(declared) + ")")
        for name, value in (("exec_timeout_s", exec_timeout_s), ("probe_timeout_s", probe_timeout_s)):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                raise ContractError(name + " must be a positive number")
        self._inner = workload
        self._provider = provider
        self._env = env_bundle
        self._runner_argv = list(runner_argv)
        self._restore = restore or self._gated_restore
        self._probe_gate = "injected" if restore else "runner"
        self._workspace = workspace.rstrip("/")
        self._exec_timeout_s = exec_timeout_s
        self._probe_timeout_s = probe_timeout_s
        self._local = threading.local()

    def _gated_restore(self, env, level):
        result = restore_and_probe(self._provider, env, level=level, probe_timeout_s=self._probe_timeout_s)
        self._local.probe = result.to_dict()
        return result.sandbox

    @property
    def name(self) -> str:
        return "sandboxed:" + getattr(self._inner, "name", type(self._inner).__name__)

    def env_identity(self) -> dict:
        """Stable identity only (digests, provider). Never timings or sandbox ids."""
        return {**self._inner.env_identity(), "sandbox": self._env.identity}

    def evaluate_task(self, task, output: dict) -> dict:
        return self._inner.evaluate_task(task, output)

    def failure_tags(self, task, output: dict, trace: list) -> list:
        return self._inner.failure_tags(task, output, trace)

    def _write(self, sandbox, path: str, content: bytes):
        result = sandbox.exec(["sh", "-c", _WRITE_SCRIPT, "sh", path, base64.b64encode(content).decode("ascii")], timeout_s=60)
        if result.returncode != 0:
            raise SandboxError("could not write " + path + " in the sandbox", "guest_failed")

    def run(self, task, harness_files: dict, chat, model: str, seed: int) -> tuple[list, dict]:
        self._local.probe = None
        self._local.cleanup = None
        # Refuses (and destroys the sandbox) when any probe mismatches or the env declares none.
        try:
            sandbox = self._restore(self._env, None)
        except SandboxError as exc:
            # Nothing is held by us, but the gate's own cleanup may have failed: keep that on record.
            detail = exc.detail if isinstance(exc.detail, dict) else {}
            self._local.cleanup = {"provider": self._provider.name, "restore_failed": True, "reason": exc.reason,
                                   "probe_gate": self._probe_gate, "probe": getattr(self._local, "probe", None),
                                   "cleanup_verified": detail.get("cleanup_verified")}
            raise
        root = self._workspace
        level = getattr(sandbox, "level", None)
        info = {"sandbox_id": getattr(sandbox, "id", None), "provider": getattr(sandbox, "provider", self._provider).name,
                "level": getattr(level, "code", level), "restore_s": getattr(sandbox, "restore_s", None),
                "probe_gate": self._probe_gate, "probe": getattr(self._local, "probe", None), "cleanup_verified": None}
        self._local.cleanup = info
        try:
            for path, content in sorted(harness_files.items()):
                if not isinstance(content, (str, bytes)):
                    raise ContractError("harness file content must be str or bytes: " + path)
                self._write(sandbox, root + "/harness/" + path, content.encode("utf-8") if isinstance(content, str) else content)
            # Only what a rollout may see; not even the key names gold / tags / meta cross the boundary.
            view = public_task(task)
            self._write(sandbox, root + "/task.json",
                        json.dumps({"task_id": view.task_id, "split": view.split, "input": view.input}, ensure_ascii=False).encode("utf-8"))
            result = sandbox.exec(self._runner_argv, timeout_s=self._exec_timeout_s)
            if result.timed_out:
                raise SandboxError("guest runner timed out", "exec_timeout")
            if result.returncode != 0:
                raise SandboxError("guest runner exited with status " + str(result.returncode), "guest_failed")
            fetched = sandbox.exec(["cat", root + "/result.json"], timeout_s=60)
            if fetched.returncode != 0:
                raise SandboxError("guest runner wrote no result", "protocol")
            payload = json.loads(fetched.stdout)
            if not isinstance(payload, dict) or not isinstance(payload.get("trace"), list) or not isinstance(payload.get("output"), dict):
                raise SandboxError("guest result must be {trace: list, output: dict}", "protocol")
            if payload.get("usage") is not None:
                info["guest_usage"] = payload["usage"]
            if payload.get("model") is not None:
                info["guest_model"] = payload["model"]
            return payload["trace"], payload["output"]
        except (ValueError, TypeError) as exc:
            raise SandboxError("guest result is not valid JSON", "protocol") from exc
        finally:
            self._release(sandbox, info)

    def _release(self, sandbox, info: dict) -> None:
        """Destroy through the handle (it sets `destroyed` and re-reports); never mask the rollout's own outcome."""
        try:
            destroy = getattr(sandbox, "destroy", None)
            released = destroy() if callable(destroy) else self._provider.release(sandbox)
        except SandboxError as exc:
            # None = the provider did not say whether cleanup was checked; False = checked and not clean.
            info["cleanup_verified"] = False
            info["cleanup_error"] = {"reason": exc.reason, "message": str(exc)}
            info["sandbox_may_be_held"] = True
            return
        # None = the provider did not say whether cleanup was checked; False = checked and not clean.
        info["cleanup_verified"] = released.get("cleanup_verified") if isinstance(released, dict) else None

    def pop_cleanup(self):
        info = getattr(self._local, "cleanup", None)
        self._local.cleanup = None
        return info
