"""Shared fakes for the optimizer and curriculum tests. No network, no model, no sandbox."""
from __future__ import annotations

import hashlib
import re
import statistics

from rsi_harness.core import EvidenceError, Task, Trial
from rsi_harness.core.io import digest_bytes

SHA = "a" * 64
MODEL = {"name": "fixed-model", "fingerprint": SHA}
ENV = {"id": "env", "template": SHA}
TRAIN_MARKER = "TRAIN-TRACE-MARKER"
VAL_MARKER = "VAL-TRACE-MARKER"
REG_MARKER = "REG-TRACE-MARKER"
TEST_MARKER = "TEST-TRACE-MARKER"
MARKERS = {"train": TRAIN_MARKER, "val": VAL_MARKER, "regression": REG_MARKER, "test": TEST_MARKER}


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def quality(files: dict) -> float:
    for content in files.values():
        match = re.search(r"quality=([0-9.]+)", content if isinstance(content, str) else "")
        if match:
            return float(match.group(1))
    return 0.0


def noise(task_id: str, j: int, seed: int) -> float:
    value = int(hashlib.sha256(f"{task_id}:{j}:{seed}".encode()).hexdigest()[:8], 16) % 1000
    return value / 1000 * 0.2 - 0.1


def baseline_files() -> dict:
    return {"agent/prompt.md": "baseline prompt", "agent/submit.py": "print(1)\n", "agent/skills/nlq.md": "# skill\nquality=0.5\n"}


def bundle_files() -> dict:
    return {path: sha(content) for path, content in baseline_files().items()}


def write_quality(value: float, path: str = "agent/skills/nlq.md") -> list:
    return [{"op": "write", "path": path, "content": "# skill\nquality=" + str(value) + "\n"}]


def make_tasks(prefix: str, split: str, count: int, tag_sets=()) -> list:
    """Tasks whose gold answers carry a `GOLD-` marker so tests can prove gold never leaks."""
    tasks = []
    for i in range(count):
        tags = tuple(tag_sets[i % len(tag_sets)]) if tag_sets else ()
        tasks.append(Task(f"{prefix}-{i}", split, {"question": f"q {prefix} {i}"}, {"answer": f"GOLD-{prefix}-{i}"}, tags))
    return tasks


def make_rollout(*, infra_fail_for=(), unmeasured_for=(), model_for=None, val_quality=None, reg_quality=None, cost_for=None):
    """Deterministic fake runner: a candidate's score is the `quality=` marker in its files plus paired noise."""
    val_quality, reg_quality, cost_for = val_quality or {}, reg_quality or {}, cost_for or {}

    def rollout(candidate, tasks, k, seed):
        base = quality(candidate["files"])
        split = tasks[0].split if tasks else "train"
        value = {"val": val_quality, "regression": reg_quality}.get(split, {}).get(base, base)
        trials = []
        for task in tasks:
            for j in range(k):
                score = min(1.0, max(0.0, value + noise(task.task_id, j, seed)))
                trials.append(Trial(
                    rollout_id=f"{candidate['digest'][:10]}-{task.task_id}-{j}", task_id=task.task_id, split=task.split,
                    candidate=candidate["digest"], parent=None,
                    model=(model_for or {}).get(base, MODEL), env=ENV, seed=seed,
                    trace=[{"tool": "query", "arguments": {"sql": "SELECT 1"}, "result": {"rows": [[1]]}, "error": None},
                           {"tool": "submit", "arguments": {"answer": 1}, "result": {"ok": True}, "marker": MARKERS[split]}],
                    output={"answer": round(value, 3)}, scores={"score": None if base in unmeasured_for else score, "cost": cost_for.get(base, 10.0)},
                    tokens={"prompt_tokens": 6, "completion_tokens": 4, "total_tokens": 10}, wall_s=0.5, meta={"failure_tags": ["wrong_join"] if score < 0.6 else []},
                    infra_failed=base in infra_fail_for))
        return trials

    rollout.calls = []
    inner = rollout

    def recording(candidate, tasks, k, seed):
        rollout.calls.append({"digest": candidate["digest"], "split": tasks[0].split if tasks else None, "tasks": [t.task_id for t in tasks], "k": k, "seed": seed})
        return inner(candidate, tasks, k, seed)

    recording.calls = rollout.calls
    return recording


def editing(rollout, edit):
    """Wrap a rollout_fn so every returned Trial passes through `edit(trial) -> Trial` (use `Trial.replace`)."""

    def run(candidate, tasks, k, seed):
        return [edit(trial) for trial in rollout(candidate, tasks, k, seed)]

    run.calls = rollout.calls
    return run


def fake_compare(trials_a, trials_b, metric, alpha=0.05, n_resamples=2000, seed=0, k=1):
    """Paired per-task means; 'significant' when |delta| >= 0.05. Raises EvidenceError on unpaired evidence."""
    def per_task(trials):
        out = {}
        for trial in trials:
            value = trial.score(metric)
            if value is not None:
                out.setdefault(trial.task_id, []).append(value)
        return out

    before, after = per_task(trials_a), per_task(trials_b)
    if set(before) != set(after) or not before or any(len(before[t]) != len(after[t]) for t in before):
        raise EvidenceError("unpaired evidence for " + metric)
    deltas = [statistics.fmean(after[t]) - statistics.fmean(before[t]) for t in sorted(before)]
    delta = statistics.fmean(deltas)
    p = 0.001 if abs(delta) >= 0.05 else 0.5
    return {"metric": metric, "n_tasks": len(deltas), "delta": delta, "ci_low": delta - 0.05, "ci_high": delta + 0.05,
            "p": p, "significant": p < alpha, "paired_complete": True}


class FakeResponse:
    def __init__(self, tool_calls, content=None, usage=None):
        self.tool_calls = tool_calls
        self.content = content
        self.usage = usage if usage is not None else {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
        self.model = {"name": "fixed-model", "fingerprint": SHA}
        self.latency_s = 0.1


def proposal_response(operations, rationale="diagnosis", target="wrong_join"):
    arguments = {"rationale": rationale, "target": target, "operations": operations}
    return FakeResponse([{"id": "call_1", "name": "propose_mutation", "arguments": arguments}])


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def chat(self, model, messages, tools=None, seed=0, temperature=None):
        self.calls.append({"model": model, "messages": messages, "tools": tools, "seed": seed, "temperature": temperature})
        if not self.responses:
            raise ConnectionError("no scripted response")
        return self.responses.pop(0)


def digest_of_text(text: str) -> str:
    return digest_bytes(text.encode())
