#!/usr/bin/env python3
"""Synthetic telecom O&M NLQ workload: generator, question templates, baseline harness,
agent loop, evaluator and the runner adapter.

Scope: everything under this package is self-contained (stdlib + SQLite) and deterministic
per seed. Start at ``synthesize.generate`` -> ``questions.build_tasks`` -> ``workload.TelecomNlqWorkload``.

Limitations: synthetic data models *difficulty structure* (vendor namespaces, hierarchy,
time semantics, data-quality defects, injected incidents), not real traffic; results on it
say nothing about customer gains. See ``research/notes/telecom-nlq-workload.md``.
"""
from __future__ import annotations

from .agent import infer_query, make_output, run_agent
from .evaluator import compare_result, evaluate, failure_tags
from .harness import BASELINE_ID, Harness, HarnessConfig, baseline_dir, bundle_manifest, harness_digest, load_harness
from .questions import TEMPLATES, build_tasks, split_summary
from .sqlite_ro import QueryError, ReadOnlyDB, execute_gold
from .synthesize import ALARM_CATALOG, generate, public_tables, schema_ddl
from .workload import TelecomNlqWorkload

__all__ = ["ALARM_CATALOG", "BASELINE_ID", "Harness", "HarnessConfig", "QueryError", "ReadOnlyDB", "TEMPLATES",
           "TelecomNlqWorkload", "baseline_dir", "build_tasks", "bundle_manifest", "compare_result", "evaluate",
           "execute_gold", "failure_tags", "generate", "harness_digest", "infer_query", "load_harness", "make_output",
           "public_tables", "run_agent", "schema_ddl", "split_summary"]
