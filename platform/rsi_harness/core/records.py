#!/usr/bin/env python3
"""Shared record types: tasks and rollout records.

These are the contract between the runner, the evaluator, the optimizer and the
sandbox layer. Everything is plain JSON-serialisable so it can be stored,
hashed and reviewed offline.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import time

from .errors import ContractError
from .io import digest

SPLITS = ("train", "val", "test", "regression")
# Which splits may ever be shown to a proposer model. `test` is never shown,
# not even aggregated, unless a run is explicitly frozen.
PROPOSER_VISIBLE_SPLITS = ("train",)


@dataclass(frozen=True)
class Task:
    """One evaluation or training instance.

    `input` is what the agent sees (mounted or passed into the sandbox).
    `gold` is private: the runner must never mount it or place it in the sandbox.
    `tags` name failure patterns or categories; the curriculum uses them as arms.
    `meta.canary` (string) or `meta.canaries` (list of strings) is the leak detector of the
    sealed splits: a candidate whose files contain one is refused promotion.
    """

    task_id: str
    split: str
    input: dict
    gold: dict | None = None
    tags: tuple[str, ...] = ()
    meta: dict = field(default_factory=dict)

    def __post_init__(self):
        if not isinstance(self.task_id, str) or not self.task_id:
            raise ContractError("task_id must be a non-empty string")
        if self.split not in SPLITS:
            raise ContractError("task split must be one of " + ", ".join(SPLITS))
        if not isinstance(self.input, dict):
            raise ContractError("task input must be an object")
        if self.gold is not None and not isinstance(self.gold, dict):
            raise ContractError("task gold must be an object or null")

    def to_dict(self) -> dict:
        return {"task_id": self.task_id, "split": self.split, "input": self.input, "gold": self.gold,
                "tags": list(self.tags), "meta": self.meta}

    @classmethod
    def from_dict(cls, value) -> "Task":
        if not isinstance(value, dict):
            raise ContractError("task must be an object")
        tags = value.get("tags", [])
        if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
            raise ContractError("task tags must be a list of strings")
        meta = value.get("meta", {})
        if not isinstance(meta, dict):
            raise ContractError("task meta must be an object")
        canary, canaries = meta.get("canary"), meta.get("canaries")
        if canary is not None and (not isinstance(canary, str) or not canary):
            raise ContractError("task meta.canary must be a non-empty string")
        if canaries is not None and (not isinstance(canaries, list) or not canaries
                                     or not all(isinstance(item, str) and item for item in canaries)):
            raise ContractError("task meta.canaries must be a non-empty list of non-empty strings")
        return cls(value.get("task_id"), value.get("split"), value.get("input"), value.get("gold"), tuple(tags), meta)

    @property
    def identity(self) -> str:
        return digest(self.to_dict())


@dataclass(frozen=True)
class Trial:
    """One rollout of one candidate on one task.

    `scores` maps a metric name to a number or None. None means "not measured"
    and is never silently treated as zero. `trace` is the ordered list of
    tool/model events; its visibility to proposers is governed by `split`.
    """

    rollout_id: str
    task_id: str
    split: str
    candidate: str
    parent: str | None
    model: dict
    env: dict
    seed: int
    trace: list
    output: dict
    scores: dict
    tokens: dict
    wall_s: float | None
    infra_failed: bool = False
    cleanup_verified: bool = False
    started_at: float | None = None
    meta: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.split not in SPLITS:
            raise ContractError("trial split must be one of " + ", ".join(SPLITS))
        for name in ("rollout_id", "task_id", "candidate"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name):
                raise ContractError("trial " + name + " must be a non-empty string")
        for name in ("model", "env", "output", "scores", "tokens", "meta"):
            if not isinstance(getattr(self, name), dict):
                raise ContractError("trial " + name + " must be an object")
        if not isinstance(self.trace, list):
            raise ContractError("trial trace must be a list")
        if not isinstance(self.seed, int) or isinstance(self.seed, bool):
            raise ContractError("trial seed must be an integer")

    def to_dict(self) -> dict:
        return {"rollout_id": self.rollout_id, "task_id": self.task_id, "split": self.split, "candidate": self.candidate,
                "parent": self.parent, "model": self.model, "env": self.env, "seed": self.seed, "trace": self.trace,
                "output": self.output, "scores": self.scores, "tokens": self.tokens, "wall_s": self.wall_s,
                "infra_failed": self.infra_failed, "cleanup_verified": self.cleanup_verified,
                "started_at": self.started_at, "meta": self.meta}

    @classmethod
    def from_dict(cls, value) -> "Trial":
        if not isinstance(value, dict):
            raise ContractError("trial must be an object")
        try:
            return cls(value["rollout_id"], value["task_id"], value["split"], value["candidate"], value.get("parent"),
                       value["model"], value["env"], value["seed"], value["trace"], value["output"], value["scores"],
                       value["tokens"], value.get("wall_s"), bool(value.get("infra_failed", False)),
                       bool(value.get("cleanup_verified", False)), value.get("started_at"), value.get("meta", {}))
        except KeyError as exc:
            raise ContractError("trial is missing field " + str(exc)) from exc

    @property
    def proposer_visible(self) -> bool:
        return self.split in PROPOSER_VISIBLE_SPLITS

    def score(self, metric: str):
        value = self.scores.get(metric)
        if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value)

    def replace(self, **changes) -> "Trial":
        data = self.to_dict()
        data.update(changes)
        return Trial.from_dict(data)


def now() -> float:
    return time.time()


def identity_hash(*parts) -> str:
    """Digest over several identity components (model, env, dataset, policy)."""
    return digest(list(parts))
