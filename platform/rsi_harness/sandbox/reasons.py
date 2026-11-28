#!/usr/bin/env python3
"""The machine-readable cause a sandbox provider reports, as names.

`core.errors.SandboxError(message, reason, detail=None)` carries one of `core.SANDBOX_REASONS`.
Callers branch on `reason`, never on message text. Core publishes the vocabulary
as a tuple only; the names below are those strings, bound once so that a raise
site cannot misspell one. `tests/sandbox/test_reasons.py` checks every name
against the tuple and every raise site in this package against these names.

Scope: names and their meaning in this package. Nothing here raises.

What each reason means here:

    unsupported_level   the recovery level that was asked for or required cannot be acquired
                        from this provider: above what it supports, build-pipeline only
                        (L4/L5), or not a level at all
    probe_failed        the post-restore gate refused the environment: a probe's digest,
                        exit status, timeout or output limit did not match, a probe could
                        not run (including a per-probe workdir the provider refuses), or
                        the env declares no probe
    cleanup_unverified  cleanup was attempted and could not be confirmed; the sandbox may
                        still be held and is still tracked
    unsupported         the env asks for something this provider does not have and says so
                        before starting anything: an operation it lacks, or a behavioural
                        template key (`core.TEMPLATE_BEHAVIOURAL_KEYS`) it would skip
    acquire_failed      a sandbox, snapshot template or concurrency slot could not be
                        obtained: the platform refused or failed, an input was missing, the
                        guest never became ready, the host cannot be judged compatible
    guest_failed        a live sandbox could not run a command
    protocol            a caller or provider broke the interface: a bad argument, a wrong
                        return type, a handle used in the wrong state

`exec_timeout` (a guest command did not finish within its timeout) is in the core
vocabulary but has no name here, because nothing in this package raises it:
`Sandbox.exec` reports the timeout in `ExecResult.timed_out` and the caller decides
what it means. A probe that times out is reported as `probe_failed`.

One fact rides beside the reason rather than in it. Wherever this package destroys a
sandbox because something else failed, the error it raises carries
`detail={"cleanup_verified": bool}`: True only when the provider confirmed the
reclaim. So a drifted restore whose sandbox could not be destroyed is still
`probe_failed`, with `cleanup_verified` False in `detail`; the reason names the
cause, the detail names what became of the sandbox. An error raised before anything
was held (a refused env, a failed acquire, a probe refused before acquisition) has
no such detail, which is how a caller tells "nothing was held" from "held and
released" and "held and not confirmed".
"""
from __future__ import annotations

UNSUPPORTED_LEVEL = "unsupported_level"
PROBE_FAILED = "probe_failed"
CLEANUP_UNVERIFIED = "cleanup_unverified"
UNSUPPORTED = "unsupported"
ACQUIRE_FAILED = "acquire_failed"
GUEST_FAILED = "guest_failed"
PROTOCOL = "protocol"

# Every name this module defines, for the test that checks them against core's tuple.
NAMES = (UNSUPPORTED_LEVEL, PROBE_FAILED, CLEANUP_UNVERIFIED, UNSUPPORTED, ACQUIRE_FAILED, GUEST_FAILED, PROTOCOL)
