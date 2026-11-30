"""Shared fixtures for the node-side tests. Nothing here starts Docker or a VM.

`LocalPlatform` stands in for RSI-Infra's `sandbox_platform.runtime.Platform`: the Docker adapter
is given it as the platform object, and it runs every command for real in a per-sandbox directory
on this machine. It reproduces the behaviours the node checks depend on: a 1 MiB output cap, a
timeout that kills the whole process group and makes the sandbox unusable, a destroy that removes
the workspace and reports whether it is gone.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import signal
import subprocess
import time
import uuid


class LocalPlatformError(RuntimeError):
    """Stands in for sandbox_platform.common.PlatformError."""


class LocalPlatform:
    def __init__(self, root, path_map: dict | None = None, cap_bytes: int = 1 << 20, timings: dict | None = None,
                 destroy_leaves_workspace: bool = False, report_truncated: bool = True, stdout_overrides=None,
                 shared_workspace: bool = False):
        self.root = Path(root)
        self.shared_workspace = shared_workspace
        self.path_map = dict(path_map or {})
        self.cap_bytes = cap_bytes
        self.timings = timings
        self.destroy_leaves_workspace = destroy_leaves_workspace
        self.report_truncated = report_truncated
        self.stdout_overrides = {tuple(key): value for key, value in (stdout_overrides or {}).items()}
        self.calls: list[tuple] = []
        self.manifests: dict[str, dict] = {}
        self.env = {**os.environ}

    def _workspace(self, name) -> Path:
        """Each sandbox its own directory; `shared_workspace=True` models a platform that does not isolate."""
        return self.root / "workspaces" / ("shared" if self.shared_workspace else name)

    def _map(self, argv: list[str], workspace) -> list[str]:
        """Translate guest paths to this machine: a key matches a whole argument or a path prefix.
        The value "@workspace" stands for this sandbox's own directory."""
        def one(part):
            for key in sorted(self.path_map, key=len, reverse=True):
                if part == key or part.startswith(key.rstrip("/") + "/"):
                    value = self.path_map[key]
                    value = str(workspace) if value == "@workspace" else value
                    return value + part[len(key):]
            return part
        return [one(part) for part in argv]

    def create(self, spec_path, name=None):
        self.calls.append(("create", name))
        workspace = self._workspace(name)
        workspace.mkdir(parents=True, exist_ok=self.shared_workspace)
        stamp = time.monotonic()
        self.manifests[name] = {"name": name, "allocation": "s" + uuid.uuid4().hex[:24], "status": "ready",
                                "timings_s": dict(self.timings or {"compose": 0.001, "images": 0.002, "workspace": 0.0,
                                                                    "containers": 0.05, "ready": 0.0, "total": 0.053}),
                                "created": stamp}
        return {**self.manifests[name], "cleanup": {"verified": True, "errors": []}}

    def execute(self, name, component, argv, timeout_s=60):
        self.calls.append(("execute", name, list(argv), timeout_s))
        manifest = self.manifests[name]
        if manifest["status"] != "ready":
            raise LocalPlatformError("sandbox is not ready for execution")
        override = self.stdout_overrides.get(tuple(argv))
        if override is not None:
            return {"returncode": 0, "stdout": override, "stderr": "", "timed_out": False, "truncated": False, "elapsed_s": 0.0}
        started = time.monotonic()
        process = subprocess.Popen(self._map(argv, self._workspace(name)), cwd=self._workspace(name), env=self.env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        timed_out = False
        try:
            out, err = process.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            os.killpg(process.pid, signal.SIGKILL)
            out, err = process.communicate()
        truncated = len(out) + len(err) > self.cap_bytes
        if truncated and self.report_truncated:
            out, err = out[:self.cap_bytes], err[:max(0, self.cap_bytes - len(out))]
        if timed_out or truncated:
            manifest["status"] = "execution_failed"
        return {"returncode": process.returncode, "stdout": out.decode(errors="replace"), "stderr": err.decode(errors="replace"),
                "timed_out": timed_out, "truncated": truncated and self.report_truncated, "elapsed_s": time.monotonic() - started}

    def destroy(self, name):
        self.calls.append(("destroy", name))
        workspace = self._workspace(name)
        if not self.destroy_leaves_workspace:
            shutil.rmtree(workspace, ignore_errors=True)
        self.manifests[name]["status"] = "released"
        gone = not workspace.exists()
        return {"name": name, "status": "released", "cleanup": {"verified": gone, "errors": [] if gone else ["workspace still present"]}}

    def inspect(self, name):
        return {**self.manifests[name], "observed_containers": []}
