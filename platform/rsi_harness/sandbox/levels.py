#!/usr/bin/env python3
"""Recovery levels L0-L5 and the level-selection rule.

Scope: the vocabulary every sandbox provider speaks. Nothing here touches a
container or a VM. The levels follow D06 and `docs/telecom-nlq-and-vm-sandbox.md`
§2.3: a task declares the minimum it needs and the provider picks the cheapest
level that is both at least that high and actually supported.

Limitations: the "typical" costs quoted in the design doc are other people's
numbers and are deliberately not encoded here. `FakeProvider` simulates timing
and must never be read as a measurement.
"""
from __future__ import annotations

from enum import IntEnum
import re

from ..core.errors import SandboxError
from .reasons import UNSUPPORTED_LEVEL


class RecoveryLevel(IntEnum):
    """How a sandbox is brought back to a known state, cheapest first.

    On Python 3.12 an enum member's `__doc__` is the class docstring, so the
    per-level text is repeated in `_DESCRIPTIONS` and exposed as `description`.
    """

    L0 = 0
    """Stateless reset: a new process or connection over read-only data."""
    L1 = 1
    """Workspace reset: drop the copy-on-write layer, re-materialise the workspace."""
    L2 = 2
    """Template restore: resume a snapshot of a booted machine, or boot the golden image. Default."""
    L3 = 3
    """Data-state restore: storage or database branch, for tasks that modify the data directory."""
    L4 = 4
    """Rebuild: compile dependencies, reinstall. Build pipeline only, never on the rollout path."""
    L5 = 5
    """Replay: re-run the environment setup recipe, to turn one successful setup into a recipe."""

    @property
    def code(self) -> str:
        """The string core uses in `EnvBundle.recovery_level` ("L2")."""
        return self.name

    @property
    def description(self) -> str:
        """What this level does and where it is allowed."""
        return _DESCRIPTIONS[self]


#: Levels that may be requested on the rollout path. L4/L5 belong to the build pipeline.
ROLLOUT_LEVELS = (RecoveryLevel.L0, RecoveryLevel.L1, RecoveryLevel.L2, RecoveryLevel.L3)

_DESCRIPTIONS = {
    RecoveryLevel.L0: "Stateless reset: a new process or connection over read-only data.",
    RecoveryLevel.L1: "Workspace reset: drop the copy-on-write layer, re-materialise the workspace.",
    RecoveryLevel.L2: "Template restore: resume a snapshot of a booted machine, or boot the golden image. Default.",
    RecoveryLevel.L3: "Data-state restore: storage or database branch, for tasks that modify the data directory.",
    RecoveryLevel.L4: "Rebuild: compile dependencies, reinstall. Build pipeline only, never on the rollout path.",
    RecoveryLevel.L5: "Replay: re-run the environment setup recipe, to turn one successful setup into a recipe.",
}

_LEVEL_TEXT = re.compile(r"L([0-5])", re.IGNORECASE)


def coerce(level) -> RecoveryLevel:
    """Accept a RecoveryLevel, "L2"/"l2"/" L2 " or the integer 0-5. Anything else is a SandboxError."""
    if isinstance(level, RecoveryLevel):
        return level
    if isinstance(level, bool):
        raise SandboxError("not a recovery level: " + repr(level), UNSUPPORTED_LEVEL)
    if isinstance(level, int):
        try:
            return RecoveryLevel(level)
        except ValueError as exc:
            raise SandboxError("not a recovery level: " + repr(level), UNSUPPORTED_LEVEL) from exc
    if isinstance(level, str):
        match = _LEVEL_TEXT.fullmatch(level.strip())
        if match:
            return RecoveryLevel(int(match.group(1)))
    raise SandboxError("not a recovery level: " + repr(level), UNSUPPORTED_LEVEL)


def at_least(a, b) -> bool:
    """True when level `a` is `b` or higher."""
    return coerce(a) >= coerce(b)


def select_level(required, supported) -> RecoveryLevel:
    """The lowest supported level that is at least `required`.

    This is the whole of D06: never pay for more recovery than the task needs,
    and never hand out less. Refuses when `required` is a build-pipeline level
    (L4/L5), or when nothing supported is high enough.
    """
    required = coerce(required)
    if not supported:
        raise SandboxError("provider supports no recovery level", UNSUPPORTED_LEVEL)
    levels = sorted(coerce(item) for item in supported)
    if required not in ROLLOUT_LEVELS:
        raise SandboxError("recovery level " + required.code + " is build-pipeline only and cannot be acquired for a rollout",
                           UNSUPPORTED_LEVEL)
    for level in levels:
        if level >= required:
            if level not in ROLLOUT_LEVELS:
                break
            return level
    highest = levels[-1]
    raise SandboxError("unsupported recovery level " + required.code + " (provider supports up to " + highest.code + ")",
                       UNSUPPORTED_LEVEL)
