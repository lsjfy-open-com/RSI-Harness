#!/usr/bin/env python3
"""Running a candidate over a task set, and the one-time seal on the test split.

Split rules enforced here:
- `run_suite` refuses any task whose split is `test`.
- `run_final_test` requires a seal that matches the candidate, the task set, the model and
  the environment, and consumes it. A seal can be used once: repeatedly querying the test
  split to pick the best of several candidates is the multiple-comparisons leak that makes
  held-out numbers meaningless.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import secrets
import time

from ..core.errors import ContractError, EvidenceError
from ..core.io import atomic_json, digest, read_json
from ..core.bundles import tasks_digest
from ..core.records import SPLITS, Task, Trial
from .rollout import Candidate, RolloutContext, run_trial


def trial_seed(seed: int, task_id: str, k_index: int) -> int:
    """Per-trial seed derived from the suite seed: deterministic, well spread, documented."""
    return int(digest([seed, task_id, k_index])[:8], 16)


def _validate(tasks, k, max_workers):
    if not tasks:
        raise ContractError("task list is empty")
    if not isinstance(k, int) or isinstance(k, bool) or k < 1:
        raise ContractError("k must be a positive integer")
    if not isinstance(max_workers, int) or isinstance(max_workers, bool) or max_workers < 1:
        raise ContractError("max_workers must be a positive integer")
    for task in tasks:
        if not isinstance(task, Task):
            raise ContractError("tasks must be Task instances")
        if task.split not in SPLITS:
            raise ContractError("task split must be one of " + ", ".join(SPLITS))


def _run(candidate: Candidate, tasks, workload, ctx: RolloutContext, k: int, seed: int, max_workers: int) -> list:
    jobs = [(task, k_index) for task in tasks for k_index in range(k)]

    def one(job):
        task, k_index = job
        return run_trial(task, candidate, workload, ctx, trial_seed(seed, task.task_id, k_index), k_index)

    if max_workers == 1:
        return [one(job) for job in jobs]
    # Thread pool: results are collected in job order, so the output does not depend on scheduling.
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        return list(pool.map(one, jobs))


def run_suite(candidate: Candidate, tasks, workload, ctx: RolloutContext, k: int = 1, seed: int = 0, max_workers: int = 1) -> list:
    """Trials for every (task, k). Refuses the test split: use `run_final_test` for it."""
    _validate(tasks, k, max_workers)
    if any(task.split == "test" for task in tasks):
        raise ContractError("the test split is sealed; use run_final_test with a frozen_token")
    return _run(candidate, tasks, workload, ctx, k, seed, max_workers)


def suite_rollout(workload, ctx: RolloutContext, max_workers: int = 1):
    """`rollout_fn(candidate_view, tasks, k, seed) -> list[Trial]` for the open splits, via `run_suite`."""
    def rollout(candidate_view, tasks, k, seed):
        return run_suite(_candidate(candidate_view), tasks, workload, ctx, k, seed, max_workers)
    return rollout


def final_test_rollout(seal: TestSeal, frozen_token: str, workload, ctx: RolloutContext, max_workers: int = 1):
    """`rollout_fn(candidate_view, tasks, k, seed) -> list[Trial]` that goes through `run_final_test`.

    The optimizer loop only knows a `rollout_fn` and has nowhere to put the token, so this
    is the sanctioned way to wire its `final_test`: the seal is verified and consumed
    before the first rollout, every time, without a hand-written closure.
    """
    def rollout(candidate_view, tasks, k, seed):
        return run_final_test(_candidate(candidate_view), tasks, workload, ctx, seal, frozen_token, k, seed, max_workers)
    return rollout


def _candidate(candidate_view) -> Candidate:
    if not isinstance(candidate_view, dict) or not isinstance(candidate_view.get("digest"), str) or len(candidate_view["digest"]) != 64 \
            or not isinstance(candidate_view.get("files"), dict):
        raise ContractError("candidate_view must be {digest: 64-hex, files: {path: text}}")
    return Candidate(candidate_view["digest"], dict(candidate_view["files"]), candidate_view.get("parent"))


class TestSeal:
    """One-time permits to evaluate a frozen candidate on the test split.

    Files: `seals/<token>.json` (the sealed identity, write-once) and `seals/<token>.used`
    (created exclusively on first use). The token is random and is the only way to name a
    seal: possessing it is the authorisation.
    """

    def __init__(self, directory):
        self.directory = Path(directory)

    def seal(self, candidate_digest: str, eval_digest: str, model: dict, env: dict) -> str:
        for label, value in (("candidate_digest", candidate_digest), ("eval_digest", eval_digest)):
            if not isinstance(value, str) or len(value) != 64:
                raise ContractError("seal " + label + " must be a 64-hex digest")
        token = secrets.token_hex(32)
        identity = {"candidate_digest": candidate_digest, "eval_digest": eval_digest, "model": dict(model), "env": dict(env)}
        record = {"token": token, "identity": identity, "identity_digest": digest(identity), "sealed_at": time.time()}
        self.directory.mkdir(parents=True, exist_ok=True)
        atomic_json(self.directory / (token + ".json"), record)
        return token

    def _record(self, token: str) -> dict:
        if not isinstance(token, str) or len(token) != 64 or any(c not in "0123456789abcdef" for c in token):
            raise ContractError("frozen_token must be a 64-hex token")
        path = self.directory / (token + ".json")
        if not path.exists():
            raise ContractError("unknown frozen_token")
        record = read_json(path)
        if not isinstance(record, dict) or record.get("token") != token:
            raise ContractError("seal record is corrupt")
        return record

    def verify(self, token: str, candidate_digest: str, eval_digest: str, model: dict, env: dict) -> dict:
        """Check the seal matches what is about to run. Does not consume it."""
        record = self._record(token)
        identity = {"candidate_digest": candidate_digest, "eval_digest": eval_digest, "model": dict(model), "env": dict(env)}
        if record.get("identity_digest") != digest(identity) or record.get("identity") != identity:
            raise EvidenceError("seal does not match this candidate / task set / model / environment")
        return record

    def consume(self, token: str) -> None:
        """Mark the seal used. Raises ContractError if it was already used."""
        self._record(token)
        self.directory.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(str(self.directory / (token + ".used")), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise ContractError("this seal has already been used; the test split cannot be queried again with it") from None
        with os.fdopen(fd, "w") as stream:
            stream.write(str(time.time()) + "\n")

    def used(self, token: str) -> bool:
        return (self.directory / (token + ".used")).exists()


def run_final_test(candidate: Candidate, tasks, workload, ctx: RolloutContext, seal: TestSeal, frozen_token: str,
                   k: int = 1, seed: int = 0, max_workers: int = 1) -> list:
    """Evaluate a sealed candidate on the test split. Consumes the seal before the first rollout."""
    _validate(tasks, k, max_workers)
    if any(task.split != "test" for task in tasks):
        raise ContractError("run_final_test only accepts tasks of the test split")
    eval_digest = tasks_digest(tasks)
    seal.verify(frozen_token, candidate.digest, eval_digest, ctx.model_identity, ctx.env)
    seal.consume(frozen_token)
    return _run(candidate, tasks, workload, ctx, k, seed, max_workers)


def seal_verifier(seal: TestSeal, model: dict, env: dict):
    """A `verify_token` callback for `optimizer.EvolutionLoop.final_test`: pre-check only.

    It never consumes the seal. The test evaluation itself must go through
    `run_final_test`, which verifies again and consumes before the first rollout; a
    callback alone would let one seal be reused.
    """
    def verify(frozen_token: str, candidate_digest: str, eval_digest: str) -> dict:
        return seal.verify(frozen_token, candidate_digest, eval_digest, model, env)
    return verify
