#!/usr/bin/env python3
"""The program that runs INSIDE the guest: one telecom rollout, then `result.json`.

STATE = "已在节点上验证 (Docker only, 2026-11-30)": `node.docker_check` ran it inside a real container
on a GitHub-hosted x86 runner and its output and trace equalled the in-process result. It has not
run in a Firecracker guest. It is the first concrete `runner_argv` for `runner.SandboxedWorkload`, whose contract
is: start in the workspace directory, read `task.json` and `harness/`, write `result.json` as
`{"trace": [...], "output": {...}, "usage": {...}|null, "model": {...}|null}`.

The model client is `BlindClient`, a TEST FIXTURE with no model in it. It needs no gold answers,
so this runner keeps the isolation `SandboxedWorkload` is built for: only the gold-free task view
crosses into the guest, and the image does not have to carry the task set. The fixture calls
`schema`, runs `SELECT 1`, and submits a fixed answer. What a rollout with it proves: the
harness files arrived intact, the read-only database opens, the three tools work, the result
comes back. It proves nothing about model quality. A real model client inside the guest is not
implemented here.

Usage inside the guest (the host passes it as `runner_argv`):
    python3 -m rsi_harness.node.guest_runner --workspace /work --db /opt/rsi/data/telecom.sqlite
`--self-test` runs one rollout in a temporary workspace and prints `ok`: the guest image recipe
calls it at build time, so an image that cannot run the workload is not built.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace

from ..workloads.telecom_nlq.agent import run_agent
from ..workloads.telecom_nlq.harness import load_harness

CLIENT_NAME = "blind-scripted"
FIXED_ANSWER = {"sql": "SELECT 1 AS n", "answer": {"value": 1, "unit": "条", "kind": "count"}}


def _call(name, arguments, call_id):
    return {"id": call_id, "name": name, "arguments": arguments}


class BlindClient:
    """Three fixed turns: schema, a constant query, a fixed submission. Usage is a placeholder."""

    name = CLIENT_NAME
    steps = [{"tool_calls": [_call("schema", {}, "b1")]},
             {"tool_calls": [_call("query", {"sql": "SELECT 1 AS n"}, "b2")]},
             {"tool_calls": [_call("submit", {"answer_json": FIXED_ANSWER}, "b3")]}]

    def __init__(self):
        self.calls = 0

    def chat(self, model, messages, tools=None, seed=0, temperature=None):
        started = time.monotonic()
        self.calls += 1
        turn = sum(1 for message in messages if message.get("role") == "assistant")
        step = self.steps[min(turn, len(self.steps) - 1)]
        return SimpleNamespace(content=None, tool_calls=[dict(call) for call in step["tool_calls"]],
                               usage={"prompt_tokens": 0, "completion_tokens": 0}, model={"name": self.name},
                               latency_s=time.monotonic() - started)


def run(workspace: str, db_path: str) -> dict:
    """Run one rollout in `workspace` and write `result.json` there. Returns the payload."""
    root = Path(workspace)
    view = json.loads((root / "task.json").read_text(encoding="utf-8"))
    if not isinstance(view, dict) or not isinstance(view.get("input"), dict) or not isinstance(view.get("task_id"), str):
        raise ValueError("task.json must be {task_id: str, split: str, input: dict}")
    client = BlindClient()
    started = time.monotonic()
    trace, output = run_agent(view["input"], db_path, load_harness(root / "harness"), client, model=CLIENT_NAME)
    payload = {"trace": trace, "output": output, "usage": None, "model": {"name": CLIENT_NAME, "kind": "fixture"},
               "runner": {"wall_s": round(time.monotonic() - started, 6), "model_calls": client.calls}}
    (root / "result.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return payload


def self_test(db_path: str) -> int:
    """One rollout in a temporary workspace against the bundled database."""
    from ..workloads.telecom_nlq.workload import TelecomNlqWorkload

    task = TelecomNlqWorkload(db_path).tasks()[0]
    with tempfile.TemporaryDirectory(prefix="guest-runner-selftest-") as tmp:
        root = Path(tmp)
        (root / "harness").mkdir()
        for rel, content in TelecomNlqWorkload.baseline_files().items():
            target = root / "harness" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
        (root / "task.json").write_text(json.dumps({"task_id": task.task_id, "split": task.split,
                                                    "input": task.input}, ensure_ascii=False), encoding="utf-8")
        payload = run(tmp, db_path)
    tools = [event["tool"] for event in payload["trace"] if event["kind"] == "tool"]
    healthy = tools == ["schema", "query", "submit"] and payload["output"].get("error") is None
    print("ok" if healthy else "unexpected trace: " + " ".join(map(str, tools)))
    return 0 if healthy else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="rsi_harness.node.guest_runner")
    parser.add_argument("--workspace", help="directory holding task.json and harness/; result.json is written here")
    parser.add_argument("--db", help="read-only SQLite database the rollout queries")
    parser.add_argument("--self-test", action="store_true", help="run one rollout in a temporary workspace and exit")
    args = parser.parse_args(argv)
    if args.self_test:
        if not args.db:
            parser.error("--self-test needs --db")
        return self_test(args.db)
    if not args.workspace or not args.db:
        parser.error("--workspace and --db are required")
    try:
        run(args.workspace, args.db)
    except Exception as exc:  # reported through the exit status and stderr; the host reads neither as a result
        print("guest runner failed: " + type(exc).__name__ + ": " + str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
