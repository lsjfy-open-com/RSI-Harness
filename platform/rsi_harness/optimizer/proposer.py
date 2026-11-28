#!/usr/bin/env python3
"""Proposers: turn a parent candidate and train feedback into one mutation.

Scope: the `Proposer` protocol, the `CandidateView` the proposer is allowed to
see, an LLM-backed `ReflectiveProposer` and a `ScriptedProposer` for tests.

Hard rules encoded here:
  * The view contains only evolvable files, their digests and lineage lessons.
    Val/regression evidence never reaches the model; lessons carry only the
    accept/reject outcome of ancestors, never val numbers or traces.
  * A malformed response is refused with `ContractError`. Nothing is repaired,
    defaulted or retried inside the proposer.
  * The system prompt asks for one attributable change against a named failure
    tag and forbids claiming a measured gain.

Limitations: the model client is injected and duck-typed; this module has never
been run against a real model service (needs node verification). Whether the
prompt produces useful mutations is unverified (experiment E1).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from typing import Protocol, runtime_checkable

from rsi_harness.core import ContractError

TOOL_NAME = "propose_mutation"
MAX_OPERATIONS = 16
PROPOSE_TOOL = {
    "type": "function",
    "function": {
        "name": TOOL_NAME,
        "description": "Propose exactly one small, attributable mutation of the parent candidate's evolvable files.",
        "parameters": {
            "type": "object",
            "properties": {
                "rationale": {"type": "string", "description": "Diagnosis of the failure pattern, grounded in the trace evidence."},
                "target": {"type": "string", "description": "The failure tag this change targets."},
                "operations": {
                    "type": "array", "minItems": 1, "maxItems": MAX_OPERATIONS,
                    "items": {"type": "object",
                              "properties": {"op": {"type": "string", "enum": ["write", "delete"]},
                                             "path": {"type": "string", "description": "Relative to the agent bundle root."},
                                             "content": {"type": ["string", "null"]}},
                              "required": ["op", "path"], "additionalProperties": False},
                },
            },
            "required": ["rationale", "target", "operations"], "additionalProperties": False,
        },
    },
}

DEFAULT_INSTRUCTIONS = """You improve the software layer of an agent: its instructions, tools, control flow, knowledge and skills. The model itself is fixed.
You will receive the parent candidate's evolvable files, lessons from its ancestors and feedback from train-split rollouts.
Work like a reflective practitioner:
1. Diagnose. Read the full traces. Find a recurring failure pattern (wrong tool arguments, missing knowledge, a control-flow mistake, an unclear instruction). Quote the evidence you rely on.
2. Propose ONE attributable change that targets the named failure tag. One change per proposal, so that an improvement or regression can be credited to it.
3. Only touch paths under the evolvable surface. Never write, delete or reference a frozen path.
4. Do not claim a measured gain. You have no validation or test results; describe what you expect and why, not what you achieved.
Return exactly one propose_mutation tool call. Paths are relative to the agent bundle root."""


@dataclass(frozen=True)
class CandidateView:
    """What a proposer may see of a candidate: evolvable files, digests, lessons."""
    digest: str
    files: dict = field(default_factory=dict)
    artifacts: dict = field(default_factory=dict)
    lineage_lessons: tuple = ()

    def to_dict(self) -> dict:
        return {"digest": self.digest, "files": dict(self.files), "artifacts": dict(self.artifacts),
                "lineage_lessons": list(self.lineage_lessons)}

    @classmethod
    def coerce(cls, value) -> "CandidateView":
        if isinstance(value, cls):
            return value
        if isinstance(value, dict) and isinstance(value.get("digest"), str):
            return cls(value["digest"], dict(value.get("files") or {}), dict(value.get("artifacts") or {}),
                       tuple(value.get("lineage_lessons") or ()))
        raise ContractError("parent must be a CandidateView or a dict with a digest")


@runtime_checkable
class Proposer(Protocol):
    def propose(self, parent: CandidateView, feedback: dict, round_index: int) -> list: ...

    @property
    def last_usage(self) -> dict | None: ...


def _int_or_none(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def parse_proposal(response, failure_tags=()) -> dict:
    """Validate a model response; returns `{rationale, target, operations}` or raises ContractError."""
    calls = getattr(response, "tool_calls", None)
    if not isinstance(calls, list) or len(calls) != 1:
        raise ContractError("proposer must return exactly one " + TOOL_NAME + " tool call")
    call = calls[0]
    if not isinstance(call, dict) or call.get("name") != TOOL_NAME:
        raise ContractError("proposer tool call must be " + TOOL_NAME)
    arguments = call.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError as exc:
            raise ContractError("proposer arguments are not JSON") from exc
    if not isinstance(arguments, dict):
        raise ContractError("proposer arguments must be an object")
    unknown = set(arguments) - {"rationale", "target", "operations"}
    if unknown or not {"rationale", "target", "operations"} <= set(arguments):
        raise ContractError("proposer arguments must have exactly rationale, target and operations")
    for key in ("rationale", "target"):
        if not isinstance(arguments[key], str) or not arguments[key].strip():
            raise ContractError("proposer " + key + " must be a non-empty string")
    tags = sorted(set(failure_tags or ()))
    if tags and arguments["target"] not in tags:
        raise ContractError("proposer target is not one of the failure tags seen in the feedback")
    operations = arguments["operations"]
    if not isinstance(operations, list) or not operations or len(operations) > MAX_OPERATIONS:
        raise ContractError("proposer must return between 1 and " + str(MAX_OPERATIONS) + " operations")
    ops = []
    for item in operations:
        if not isinstance(item, dict) or not {"op", "path"} <= set(item) or set(item) - {"op", "path", "content"}:
            raise ContractError("proposer operation must have op, path and optional content only")
        if item["op"] not in ("write", "delete") or not isinstance(item["path"], str) or not item["path"]:
            raise ContractError("proposer operation has an invalid op or path")
        content = item.get("content")
        if item["op"] == "write" and not isinstance(content, str):
            raise ContractError("proposer write operation needs string content")
        if item["op"] == "delete" and content is not None:
            raise ContractError("proposer delete operation must not carry content")
        ops.append({"op": item["op"], "path": item["path"], "content": content if item["op"] == "write" else None})
    return {"rationale": arguments["rationale"], "target": arguments["target"], "operations": ops}


class ReflectiveProposer:
    """LLM-backed proposer. The client is injected; the model is named, never loaded."""

    def __init__(self, client, model: str, instructions: str | None = None, *, evolvable=(), frozen=(), seed: int = 0,
                 temperature: float | None = None, max_lessons: int = 20):
        if not callable(getattr(client, "chat", None)):
            raise ContractError("proposer client must expose chat()")
        if not isinstance(model, str) or not model:
            raise ContractError("proposer model must be a non-empty name")
        if instructions is not None and (not isinstance(instructions, str) or not instructions.strip()):
            raise ContractError("proposer instructions must be a non-empty string")
        self.client, self.model = client, model
        self.instructions = instructions or DEFAULT_INSTRUCTIONS
        self.evolvable, self.frozen = tuple(evolvable), tuple(frozen)
        self.seed, self.temperature, self.max_lessons = seed, temperature, max_lessons
        self._usage = None
        self.last_rationale = None
        self.last_target = None

    @property
    def last_usage(self) -> dict | None:
        return dict(self._usage) if self._usage else None

    def build_messages(self, parent: CandidateView, feedback: dict, round_index: int) -> list[dict]:
        if feedback.get("split") != "train":
            raise ContractError("proposer feedback must come from the train split")
        lessons = list(parent.lineage_lessons or ())[-self.max_lessons:]
        payload = {"round": round_index, "evolvable": list(self.evolvable), "frozen": list(self.frozen),
                   "parent": {"digest": parent.digest, "files": parent.files, "artifacts": parent.artifacts},
                   "failure_tags": list(feedback.get("failure_tags") or ()),
                   "lineage_lessons": lessons, "train_feedback": feedback}
        return [{"role": "system", "content": self.instructions},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]

    def propose(self, parent: CandidateView, feedback: dict, round_index: int) -> list:
        parent = CandidateView.coerce(parent)
        response = self.client.chat(model=self.model, messages=self.build_messages(parent, feedback, round_index),
                                    tools=[PROPOSE_TOOL], seed=self.seed + int(round_index), temperature=self.temperature)
        usage = getattr(response, "usage", None)
        self._usage = ({"prompt_tokens": _int_or_none(usage.get("prompt_tokens")),
                        "completion_tokens": _int_or_none(usage.get("completion_tokens")),
                        "total_tokens": _int_or_none(usage.get("total_tokens"))} if isinstance(usage, dict) else
                       {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None})
        proposal = parse_proposal(response, feedback.get("failure_tags"))
        self.last_rationale, self.last_target = proposal["rationale"], proposal["target"]
        return proposal["operations"]


class ScriptedProposer:
    """Returns queued mutations in order; for tests. Never calls a model."""

    def __init__(self, script: list, *, repeat_last: bool = False):
        self._script = list(script)
        self._repeat = repeat_last
        self.last_usage = None
        self.calls = []

    @property
    def script(self) -> list:
        return list(self._script)

    def propose(self, parent: CandidateView, feedback: dict, round_index: int) -> list:
        self.calls.append({"parent": CandidateView.coerce(parent).digest, "round": round_index, "feedback": feedback})
        if not self._script:
            raise ContractError("scripted proposer has no mutations left")
        mutation = self._script[0]
        if len(self._script) > 1 or not self._repeat:
            self._script.pop(0)
        return mutation
