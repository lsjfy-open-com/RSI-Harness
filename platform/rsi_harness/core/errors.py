#!/usr/bin/env python3
"""Shared error type. Messages are safe to include in reports (no secrets, no raw model output)."""
from __future__ import annotations


class HarnessError(Exception):
    """Base class for every controlled failure in this package."""


class ContractError(HarnessError):
    """A bundle, record or policy does not satisfy its contract."""


class EvidenceError(HarnessError):
    """Evidence is missing, unpaired or inconsistent; the caller must not promote on it."""


class BudgetError(HarnessError):
    """A configured budget (rollouts, tokens, sandbox time, wall clock) is exhausted."""


# Machine-readable causes a caller may branch on. Callers use `reason`, never message text.
SANDBOX_REASONS = ("unsupported_level", "probe_failed", "exec_timeout", "cleanup_unverified", "unsupported",
                   "acquire_failed", "guest_failed", "protocol")


class SandboxError(HarnessError):
    """A sandbox provider could not prepare, restore, execute or clean up.

    `reason` is one of SANDBOX_REASONS, or None when the raiser did not classify it.
    `detail` is an optional dict of machine-readable facts a caller may record (digests,
    booleans, counts; never data or secrets). The one that matters most is
    `cleanup_verified`: False means a sandbox may still be held after the failure.
    """

    def __init__(self, message: str, reason: str | None = None, detail: dict | None = None):
        super().__init__(message)
        self.reason = reason
        if detail is not None and not isinstance(detail, dict):
            raise ContractError("SandboxError detail must be an object")
        self.detail = detail


class ModelError(HarnessError):
    """The model service could not be reached or returned something unusable.

    `retryable` is set by the transport. A ModelError inside a rollout is an
    infrastructure failure: it must be reported as such, never scored as an
    agent failure.
    """

    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable
