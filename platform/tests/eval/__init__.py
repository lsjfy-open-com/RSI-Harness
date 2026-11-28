"""Shared builders for eval tests. Synthetic records only; no real data."""
from __future__ import annotations

from rsi_harness.core import Task, Trial

MODEL = {"name": "fixed-model", "fingerprint": "f" * 64}
ENV = {"id": "nlq-env", "version": "1", "provider": "fake", "template": "a" * 64}
# What the runner writes when no usage was measured: the OpenAI usage names, each None.
UNMEASURED_TOKENS = {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}


def trial(task_id="t1", candidate="c1", score=1.0, split="val", rollout_id=None, seed=1, **changes) -> Trial:
    value = {"rollout_id": rollout_id or (candidate + "-" + task_id + "-" + str(seed)), "task_id": task_id, "split": split,
             "candidate": candidate, "parent": None, "model": dict(MODEL), "env": dict(ENV), "seed": seed, "trace": [],
             "output": {}, "scores": {"score": score}, "tokens": dict(UNMEASURED_TOKENS), "wall_s": 1.0,
             "cleanup_verified": True}
    value.update(changes)
    return Trial.from_dict(value)


def checked(trial_, **counts) -> Trial:
    """Attach `meta["checks"]` the way the runner does: `counts` maps check name -> status, or name -> [statuses].

    Also sets `scores["check_violations"]` and `meta["checks_unknown"]` like the runner, so tests exercise the
    recorded shape rather than a look-alike.
    """
    checks = []
    for name, statuses in counts.items():
        for status in (statuses if isinstance(statuses, (list, tuple)) else [statuses]):
            checks.append({"name": name, "status": status, "detail": {}})
    meta = dict(trial_.meta, checks=checks, checks_unknown=sum(1 for item in checks if item["status"] == "unknown"))
    scores = dict(trial_.scores, check_violations=float(sum(1 for item in checks if item["status"] == "failed")))
    return trial_.replace(meta=meta, scores=scores)


def task(task_id="t1", expected=None, gold=None, split="val", question="q") -> Task:
    meta = {"expected": expected} if expected is not None else {}
    return Task(task_id, split, {"question": question}, gold, (), meta)
