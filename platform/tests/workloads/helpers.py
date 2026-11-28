#!/usr/bin/env python3
"""Shared helpers for the telecom workload tests: one small generated database per process,
a scripted fake model client, and a gold-submitting client factory."""
from __future__ import annotations

from pathlib import Path
import tempfile
from types import SimpleNamespace

from rsi_harness.core.errors import ContractError
from rsi_harness.workloads.telecom_nlq import build_tasks, generate, load_harness, baseline_dir
from rsi_harness.workloads.telecom_nlq.workload import gold_responses

SMALL = dict(seed=3, start="2026-10-01", days=4, cities=3, sites_per_city=2, cells_per_site=4)
_ROOT = Path(tempfile.mkdtemp(prefix="tnlq-tests-"))
_CACHE = {}


def small_db() -> str:
    """A small generated database shared by every test module in this process."""
    if "small" not in _CACHE:
        out = _ROOT / "small"
        _CACHE["small"] = generate(out, **SMALL)["db_path"]
    return _CACHE["small"]


def small_tasks():
    if "tasks" not in _CACHE:
        _CACHE["tasks"] = build_tasks(small_db(), seed=0)
    return _CACHE["tasks"]


def fresh_db(name: str, **params) -> dict:
    """Generate a tiny database under a scratch dir; returns the ``generate`` stats dict."""
    base = dict(seed=0, start="2026-10-01", days=2, cities=2, sites_per_city=2, cells_per_site=2)
    base.update(params)
    return generate(scratch_dir(name), **base)


def scratch_dir(name: str) -> Path:
    path = _ROOT / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def baseline_harness():
    return load_harness(baseline_dir())


def call(name, arguments, call_id="c1"):
    return {"id": call_id, "name": name, "arguments": arguments}


class ScriptedClient:
    """Duck-typed model client: pops one scripted response per call, records every call."""

    def __init__(self, steps):
        self.steps = list(steps)
        self.calls = []

    def chat(self, model, messages, tools=None, seed=0, temperature=None):
        self.calls.append({"model": model, "messages": [dict(m) for m in messages], "tools": tools,
                           "seed": seed, "temperature": temperature})
        if not self.steps:
            raise RuntimeError("scripted client ran out of steps")
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return SimpleNamespace(content=step.get("content"), tool_calls=step.get("tool_calls", []),
                               usage={"prompt_tokens": 10, "completion_tokens": 5},
                               model={"id": "fake"}, latency_s=0.01)


def gold_client(task) -> ScriptedClient:
    """A client that looks at the schema, runs the gold SQL and submits the gold answer
    (or asks for a clarification on clarification tasks). Same script as ``workload.ScriptedChat``."""
    return ScriptedClient(gold_responses(task))


def expect_contract_error(testcase, fn, *args, **kwargs):
    with testcase.assertRaises(ContractError):
        fn(*args, **kwargs)
