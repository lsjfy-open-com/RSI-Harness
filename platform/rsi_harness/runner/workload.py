#!/usr/bin/env python3
"""The workload protocol and the gold-free task view.

A Workload is one agent + environment + scorer combination (e.g. the synthetic telecom
data-query agent, or a BIRD port). The runner only ever hands a workload the gold-free view
of a task; scoring happens outside the rollout, on the full task.
"""
from __future__ import annotations

import copy
from typing import Protocol

from ..core.records import Task


def public_task(task: Task) -> Task:
    """What a rollout may see: id, split and input. No gold, no tags, no meta.

    Tags name the failure pattern and `meta` may carry expected answers or helper ids;
    both would leak the solution into the sandbox or the proposer's prompt.
    """
    return Task(task.task_id, task.split, copy.deepcopy(task.input), None, (), {})


class Workload(Protocol):
    name: str

    def run(self, task: Task, harness_files: dict, chat, model: str, seed: int) -> tuple[list, dict]:
        """One rollout. `task` is the gold-free view. Returns (trace events, output dict).

        Trace event schema (minimal, D29): every event is an object with `tool` (or
        `name`, a string) naming the step, and optionally `arguments`, `result`, `error`,
        `timed_out`, `truncated`, `returncode` (or `exit_code`). Other keys pass through
        unchanged. The runner records events as written and validates nothing beyond
        "a list"; `optimizer.feedback.build_feedback` reads exactly these keys, so a
        workload that writes fewer of them gives the proposer less to reason about.
        """

    def evaluate_task(self, task: Task, output: dict) -> dict:
        """Scores on the FULL task (gold available): metric name -> number | None."""

    def failure_tags(self, task: Task, output: dict, trace: list) -> list:
        """Failure-pattern tags used by the curriculum."""

    def env_identity(self) -> dict:
        """Stable identity of the environment (digests, versions), for Trial.env."""


def pop_cleanup(workload) -> dict | None:
    """Workloads that own a sandbox expose `pop_cleanup() -> dict` with `cleanup_verified`."""
    method = getattr(workload, "pop_cleanup", None)
    return method() if callable(method) else None
