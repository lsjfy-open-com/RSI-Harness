#!/usr/bin/env python3
"""Sandbox layer: recovery levels, the provider interface, providers, host inventory and concurrency.

Providers: fake (in-process, tested here), docker (adapter over RSI-Infra v0.4.1,
需节点验证), firecracker (snapshot/restore over the API socket, 需节点验证).
Only `fake` has been run for real. See `research/notes/sandbox-provider-design.md`.

Every `SandboxError` raised by this package carries a `reason` from `core.SANDBOX_REASONS`
(`reasons.py` names them); callers branch on the reason, never on the message.
"""
from __future__ import annotations

from .levels import ROLLOUT_LEVELS, RecoveryLevel, at_least, coerce, select_level
from .provider import (Capabilities, ExecResult, ProbeResult, Sandbox, SandboxProvider, gated_restore, guest_path,
                       restore_and_probe)

__all__ = ["RecoveryLevel", "ROLLOUT_LEVELS", "at_least", "coerce", "select_level", "Capabilities", "ExecResult",
           "ProbeResult", "Sandbox", "SandboxProvider", "restore_and_probe", "gated_restore", "guest_path"]


def __getattr__(name):
    # Providers are imported on first use so that importing the interface never pulls in provider modules.
    lazy = {"FakeProvider": "fake", "DockerProvider": "docker", "FirecrackerProvider": "firecracker",
            "Fleet": "fleet", "SlotTimeout": "fleet", "VsockExecTransport": "firecracker", "ExecTransport": "firecracker",
            "VMSupervisor": "firecracker", "UnixHTTPConnection": "firecracker", "probe_host": "inventory",
            "host_identity": "inventory"}
    if name in lazy:
        import importlib
        return getattr(importlib.import_module("." + lazy[name], __name__), name)
    raise AttributeError("module 'rsi_harness.sandbox' has no attribute " + repr(name))
