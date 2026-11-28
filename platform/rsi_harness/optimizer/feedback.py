#!/usr/bin/env python3
"""Feedback for the proposer model: what a failing train rollout looked like.

Scope: turn train-split trials into the dict the proposer reads, and check
candidate text for sealed-split canaries.

Hard rule: `build_feedback` refuses any trial or task whose split is not in
`rsi_harness.core.PROPOSER_VISIBLE_SPLITS` (train only). Task gold answers are
never copied; only `Task.input` is, and only when the caller passes the tasks.

`trace_mode`:
  * "full" (default, decision D04): every event of the representative trial is
    passed through, redacted, with the tool name, arguments, result and error.
  * "sanitized": only the tool name and coarse flags survive, which reproduces
    the v0.4.0 whitelist and is the control arm of experiment E1.

Limitations: trace events have no schema yet, so event fields are passed
through as the runner produced them; strings longer than `max_field_chars` are
cut and counted; infra-failed trials are excluded and counted, not scored.
"""
from __future__ import annotations

import json

from rsi_harness.core import ContractError

TRACE_POLICIES = {
    "full": "complete train-split trace events: tool name, arguments, results and errors; no gold answers",
    "sanitized": "tool names and interruption flags only; no arguments, results, questions, answers or raw errors",
}


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and value not in (float("inf"), float("-inf"))


def _mean(values) -> float | None:
    measured = [float(value) for value in values if _is_number(value)]
    return sum(measured) / len(measured) if measured else None


def _redact_strings(value, redact, counter: dict, max_field_chars):
    if isinstance(value, str):
        if redact is not None:
            value = redact(value)
            if not isinstance(value, str):
                raise ContractError("redact must return a string")
        if max_field_chars and len(value) > max_field_chars:
            counter["truncated_fields"] += 1
            return value[:max_field_chars] + "...[truncated " + str(len(value) - max_field_chars) + " chars]"
        return value
    if isinstance(value, dict):
        return {str(key): _redact_strings(item, redact, counter, max_field_chars) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_strings(item, redact, counter, max_field_chars) for item in value]
    return value


def _event_view(raw, trace_mode: str, redact, counter: dict, max_field_chars):
    if not isinstance(raw, dict):
        return {"raw": _redact_strings(raw if isinstance(raw, str) else json.dumps(raw, default=str), redact, counter, max_field_chars)}
    if trace_mode == "sanitized":
        view = {}
        for key in ("tool", "name"):
            if isinstance(raw.get(key), str):
                view[key] = raw[key]
        result = raw.get("result") if isinstance(raw.get("result"), dict) else {}
        for source in (raw, result):
            for key in ("timed_out", "truncated"):
                if isinstance(source.get(key), bool):
                    view[key] = source[key]
            code = source.get("returncode", source.get("exit_code"))
            if isinstance(code, int) and not isinstance(code, bool):
                view["returncode"] = max(-255, min(255, code))
    else:
        view = dict(_redact_strings(raw, redact, counter, max_field_chars))
    name = view.get("tool", view.get("name"))
    view["tool"] = name if isinstance(name, str) and name else None
    return view


def build_feedback(trials, *, max_cases: int = 20, max_events_per_case: int = 80, redact=None, tasks=None,
                   max_field_chars: int | None = 20000, trace_mode: str = "full") -> dict:
    """Build the proposer feedback from train-split trials.

    Raises EvidenceError when any trial (or any supplied task) is not on a
    proposer-visible split. Cases are ordered failing-first so that truncation
    drops the least informative ones; every limit is reported in the result
    (`truncated_cases`, `truncated_events`, `truncated_fields`).
    """
    from rsi_harness.core import PROPOSER_VISIBLE_SPLITS, EvidenceError, Task, Trial

    if trace_mode not in TRACE_POLICIES:
        raise ContractError("trace_mode must be one of " + ", ".join(TRACE_POLICIES))
    for label, limit in (("max_cases", max_cases), ("max_events_per_case", max_events_per_case)):
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ContractError(label + " must be a non-negative integer")
    if max_field_chars is not None and (isinstance(max_field_chars, bool) or not isinstance(max_field_chars, int) or max_field_chars < 1):
        raise ContractError("max_field_chars must be a positive integer or None")
    if redact is not None and not callable(redact):
        raise ContractError("redact must be callable")

    normalised = []
    for item in trials or ():
        trial = item if isinstance(item, Trial) else Trial.from_dict(item)
        if trial.split not in PROPOSER_VISIBLE_SPLITS:
            raise EvidenceError("feedback refused: trial " + trial.rollout_id + " is on split " + trial.split)
        normalised.append(trial)
    task_map = {}
    for item in tasks or ():
        task = item if isinstance(item, Task) else Task.from_dict(item)
        if task.split not in PROPOSER_VISIBLE_SPLITS:
            raise EvidenceError("feedback refused: task " + task.task_id + " is on split " + task.split)
        task_map[task.task_id] = task

    counter = {"truncated_fields": 0}
    grouped = {}
    for trial in normalised:
        if not trial.infra_failed:
            grouped.setdefault(trial.task_id, []).append(trial)

    def failing(group):
        return not any(trial.meta.get("failure_tags") for trial in group)

    def worst_score(group):
        measured = [trial.score("score") for trial in group if trial.score("score") is not None]
        return min(measured) if measured else float("inf")

    ordered = sorted(grouped, key=lambda task_id: (failing(grouped[task_id]), worst_score(grouped[task_id]), task_id))
    cases, truncated_events = [], 0
    for index, task_id in enumerate(ordered, start=1):
        group = sorted(grouped[task_id], key=lambda trial: (not bool(trial.meta.get("failure_tags")), trial.rollout_id))
        representative = min(group, key=lambda trial: (trial.score("score") if trial.score("score") is not None else float("inf"), trial.rollout_id))
        tags = sorted({str(tag) for trial in group for tag in trial.meta.get("failure_tags") or ()})
        metrics = sorted({metric for trial in group for metric in trial.scores})
        events = representative.trace[:max_events_per_case]
        truncated_events += max(0, len(representative.trace) - len(events))
        task = task_map.get(task_id)
        cases.append({
            "case": index, "task_id": task_id,
            "task_input": _redact_strings(task.input, redact, counter, max_field_chars) if task is not None else None,
            "failure_tags": tags,
            "attempts": [{"rollout_id": trial.rollout_id, "seed": trial.seed, "scores": dict(trial.scores),
                          "failure_tags": list(trial.meta.get("failure_tags") or []),
                          "output": _redact_strings(trial.output, redact, counter, max_field_chars)} for trial in group],
            "mean_scores": {metric: _mean([trial.scores.get(metric) for trial in group]) for metric in metrics},
            "final_output": _redact_strings(representative.output, redact, counter, max_field_chars),
            "trace_source": representative.rollout_id,
            "event_count": len(representative.trace),
            "trace": [_event_view(event, trace_mode, redact, counter, max_field_chars) for event in events],
        })
    kept = cases[:max_cases]
    tag_counts = {}
    for case in cases:
        for tag in case["failure_tags"]:
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
    return {
        "split": "train",
        "trace_policy": TRACE_POLICIES[trace_mode],
        "n_trials": len(normalised), "n_cases": len(cases), "infra_failed_trials": len(normalised) - sum(len(g) for g in grouped.values()),
        "cases": kept, "truncated_cases": len(cases) - len(kept), "truncated_events": truncated_events,
        "truncated_fields": counter["truncated_fields"],
        "failure_tags": sorted(tag_counts), "failure_tag_counts": tag_counts,
        "mean_scores": {metric: _mean([trial.scores.get(metric) for trial in normalised if not trial.infra_failed])
                        for metric in sorted({m for trial in normalised for m in trial.scores})},
        "limits": {"max_cases": max_cases, "max_events_per_case": max_events_per_case, "max_field_chars": max_field_chars},
    }


def canary_report(candidate_text, forbidden_canaries) -> dict:
    """`{"leaked": [...]}`: which sealed-split canary strings occur in the candidate.

    Canaries are embedded by callers in val/test tasks. A candidate that
    contains one has seen sealed data and must not be promoted.
    """
    strings = []

    def collect(value):
        if isinstance(value, str):
            strings.append(value)
        elif isinstance(value, dict):
            for item in value.values():
                collect(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                collect(item)

    collect(candidate_text)
    haystack = "\n".join(strings)
    leaked = []
    for canary in forbidden_canaries or ():
        if not isinstance(canary, str):
            raise ContractError("canaries must be strings")
        if canary and canary in haystack and canary not in leaked:
            leaked.append(canary)
    return {"leaked": leaked}
