#!/usr/bin/env python3
"""Workloads: regression suites the evolution platform runs candidate harnesses on.

Scope: a registry of workload entry points (import path strings, imported lazily by the
runner) and the shared output contract for data-query agents. The first workload is the
synthetic telecom O&M NLQ environment in ``telecom_nlq/``.

Limitations: no runner lives here; ``BIRD`` is owned by a separate module.
"""
from __future__ import annotations

# name -> "module:ClassName"; the class takes (db_path) and implements name / evaluate_task /
# failure_tags / run(task, harness_files, chat, model, seed) / env_identity.
WORKLOADS = {
    "telecom_nlq": "rsi_harness.workloads.telecom_nlq.workload:TelecomNlqWorkload",
}

# Keys every data-query agent output must carry (see telecom_nlq.agent.make_output).
OUTPUT_KEYS = ("sql", "columns", "rows", "answer", "abstained", "clarification", "error", "query")
ANSWER_KINDS = ("count", "rate", "topn", "series", "table")


def load_workload(name: str, db_path):
    """Instantiate a registered workload. Raises KeyError for an unknown name."""
    module_path, _, class_name = WORKLOADS[name].partition(":")
    module = __import__(module_path, fromlist=[class_name])
    return getattr(module, class_name)(db_path)


__all__ = ["WORKLOADS", "OUTPUT_KEYS", "ANSWER_KINDS", "load_workload"]
