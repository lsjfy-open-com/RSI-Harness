#!/usr/bin/env python3
"""Scripted stand-ins for the end-to-end smoke run: a fake model client and a fake proposer.

STATE = "实验候选" is the wrong label for these; they are TEST FIXTURES. They contain no
model. What they prove is control flow only: bundles load, the loop proposes, gates accept
and reject, the archive keeps everything, the seal is consumed once, a report is written.
They prove NOTHING about evolution being effective, and the "improvement" they produce is
written into them on purpose.

`SmokeClient` answers with the gold script of the task it is asked about. Whether the answer
is correct depends on one marker in the harness prompt:

    marker absent   -> wrong value on every task whose id hashes even
    CORRECT marker  -> gold everywhere
    WRONG marker    -> wrong value on every task that has a gold value

Only tasks with a scalar gold value can be made wrong; table answers stay gold. On the seed-0
dataset that gives: baseline 0.63 train / 0.59 val / 0.62 test, CORRECT 1.00 on every split,
WRONG 0.32 / 0.27 / 0.22. The client
finds the task by the question text, which is the only thing it looks at besides the marker.
"""
from __future__ import annotations

import hashlib
from types import SimpleNamespace

from .workloads.telecom_nlq.workload import gold_responses

CORRECT_MARKER = "SMOKE_ANSWER=CORRECT"
WRONG_MARKER = "SMOKE_ANSWER=WRONG"


def _wrong_on_purpose(task) -> bool:
    return int(hashlib.sha256(task.task_id.encode()).hexdigest()[:8], 16) % 2 == 0


class SmokeClient:
    """Duck-typed model client; see the module docstring. Usage numbers are fixed placeholders."""

    name = "smoke-scripted"

    def __init__(self, tasks):
        self.by_question = {task.input["question"]: task for task in tasks}
        self.calls = 0
        self.correct_prompt_seen = 0

    def chat(self, model, messages, tools=None, seed=0, temperature=None):
        self.calls += 1
        system = next((m.get("content") or "" for m in messages if m.get("role") == "system"), "")
        # The agent sends "<question>\n\n<standing instruction>"; the question is the first line.
        question = next(((m.get("content") or "").split("\n")[0].strip() for m in messages if m.get("role") == "user"), "")
        task = self.by_question.get(question)
        if task is None:
            raise LookupError("SmokeClient was asked a question that is not in the dataset; it cannot script an answer")
        steps = gold_responses(task)
        # One gold step per assistant turn already taken (nudges add user turns, not steps).
        turn = sum(1 for m in messages if m.get("role") == "assistant")
        step = steps[min(turn, len(steps) - 1)]
        if CORRECT_MARKER in system:
            self.correct_prompt_seen += 1
        elif step.get("tool_calls"):
            step = {"tool_calls": [dict(call, arguments=dict(call["arguments"])) for call in step["tool_calls"]]}
            value = (task.gold or {}).get("value")
            make_wrong = _wrong_on_purpose(task) or (WRONG_MARKER in system and value is not None)
            if make_wrong and value is not None:
                for call in step["tool_calls"]:
                    if call["name"] == "submit":
                        answer = call["arguments"].get("answer_json") or {}
                        call["arguments"]["answer_json"] = {**answer, "answer": {**answer.get("answer", {}), "value": value + 1}}
        return SimpleNamespace(content=step.get("content"), tool_calls=step.get("tool_calls", []),
                               usage={"prompt_tokens": 10, "completion_tokens": 5}, model={"name": self.name}, latency_s=0.0)


def smoke_mutations(baseline_prompt: str) -> list:
    """Two scripted mutations for `optimizer.ScriptedProposer`: one that helps, one that hurts."""
    good = [{"op": "write", "path": "prompt.md", "content": baseline_prompt.rstrip() + "\n\n" + CORRECT_MARKER + "\n"}]
    bad = [{"op": "write", "path": "prompt.md", "content": baseline_prompt.rstrip() + "\n\n" + WRONG_MARKER + "\n"}]
    return [good, bad]
