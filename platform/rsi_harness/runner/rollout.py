#!/usr/bin/env python3
"""One rollout = one Trial.

Failure classes and how they are recorded (these must not be confused):
- ModelError / SandboxError: infrastructure failure. `infra_failed=True`, every score None.
  Never counted as an agent failure, never counted as an attempt.
- RolloutDeadline: the agent used up its wall budget. Not an infrastructure failure: the
  empty output is scored like any other wrong answer and `meta.timed_out` is set.
- ContractError and everything else: a bug in the workload or the runner. It propagates.

Gold isolation: the workload receives `public_task(task)`; the scorer receives the full task.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import time

from ..core.errors import ContractError, HarnessError, ModelError, SandboxError
from ..core.io import digest
from ..core.records import Trial, now
from .workload import pop_cleanup, public_task


class RolloutDeadline(HarnessError):
    """The rollout exceeded its wall budget; raised before the next model call."""


@dataclass(frozen=True)
class Candidate:
    digest: str
    files: dict
    parent: str | None = None


@dataclass
class RolloutContext:
    """Everything a rollout needs besides the task."""

    chat: object                      # chat(model, messages, tools=None, seed=0, temperature=None) -> response
    model: str                        # catalog name
    model_identity: dict              # {name, fingerprint} recorded on every Trial
    env: dict                         # stable environment identity recorded on every Trial
    max_wall_s: float | None = None
    # split -> digest of the task set of that split (EvalBundle.public_view()["splits"][split]["digest"]).
    # Written to Trial.meta["dataset_digest"]; eval.stats.compare refuses to pair trials whose digests differ.
    dataset_digests: dict = field(default_factory=dict)
    # Names of eval.checks to run on every scored trial (results go to Trial.meta["checks"]).
    checks: tuple = ()
    # Optional price per million tokens: {"prompt": float, "completion": float}. When given, the
    # runner derives Trial.scores["cost"]. "latency" (= wall seconds) is always derived.
    price_per_mtok: dict | None = None
    clock: object = time.monotonic
    meta: dict = field(default_factory=dict)

    def __post_init__(self):
        unknown = [name for name in self.checks if not isinstance(name, str)]
        if unknown or isinstance(self.checks, str):
            raise ContractError("ctx.checks must be a tuple of check names")
        price = self.price_per_mtok
        if price is not None and (not isinstance(price, dict) or set(price) - {"prompt", "completion"}
                                  or any(isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0 for v in price.values())):
            raise ContractError("ctx.price_per_mtok must map prompt / completion to non-negative numbers")


def _count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


class _CountingChat:
    """Wraps `chat` to account usage and to check that one model served the whole rollout."""

    def __init__(self, chat, deadline, clock):
        # `chat` is either a callable chat(model, messages, ...) or a client object with a `.chat` method.
        self._chat = chat if callable(chat) else chat.chat
        self._deadline = deadline
        self._clock = clock
        self.calls = 0
        self.prompt = 0
        self.completion = 0
        self.total = 0
        self.unmeasured = 0
        self.identity = None

    def chat(self, model, messages, tools=None, seed=0, temperature=None):
        if self._deadline is not None and self._clock() > self._deadline:
            raise RolloutDeadline("rollout exceeded its wall budget")
        response = self._chat(model, messages, tools=tools, seed=seed, temperature=temperature)
        self.calls += 1
        usage = getattr(response, "usage", None) or {}
        prompt, completion, total = (_count(usage.get("prompt_tokens")), _count(usage.get("completion_tokens")),
                                     _count(usage.get("total_tokens")))
        if total is None and prompt is not None and completion is not None:
            total = prompt + completion
        if prompt is None and completion is None and total is None:
            self.unmeasured += 1
        else:
            self.prompt += prompt or 0
            self.completion += completion or 0
            self.total += total or 0
        identity = getattr(response, "model", None)
        if isinstance(identity, dict):
            identity = {key: identity.get(key) for key in ("name", "fingerprint", "served")}
            if self.identity is None:
                self.identity = identity
            elif self.identity != identity:
                raise ModelError("model identity changed during the rollout: " + str(self.identity) + " -> " + str(identity))
        return response

    def tokens(self) -> dict:
        """OpenAI usage names, the same names the model gateway and the optimizer use."""
        if self.calls == self.unmeasured:
            return {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}
        return {"prompt_tokens": self.prompt, "completion_tokens": self.completion, "total_tokens": self.total}

    def cost(self, price: dict | None):
        """Cost from the declared price, or None when there is no price or no measured usage."""
        if not price or self.calls == self.unmeasured:
            return None
        total = 0.0
        for key, count in (("prompt", self.prompt), ("completion", self.completion)):
            rate = price.get(key)
            if rate is None:
                continue
            total += count / 1e6 * rate
        return total


def _with_checks(trial: Trial, names, task) -> Trial:
    """Run the deterministic result-level checks (eval.checks) on a scored trial.

    Imported lazily: eval does not depend on the runner. Results are recorded, not used to
    overturn the scorer. One numeric score is added: `check_violations` = number of failed
    checks. `unknown` is neither a violation nor a pass.
    """
    if not names:
        return trial
    from ..eval.checks import run_all

    results = run_all(list(names), task, trial)
    meta = dict(trial.meta)
    meta["checks"] = [{"name": item.name, "status": item.status, "detail": item.detail} for item in results]
    meta["checks_unknown"] = sum(1 for item in results if item.status == "unknown")
    scores = dict(trial.scores)
    scores["check_violations"] = float(sum(1 for item in results if item.status == "failed"))
    return trial.replace(meta=meta, scores=scores)


def run_trial(task, candidate: Candidate, workload, ctx: RolloutContext, seed: int, k_index: int = 0) -> Trial:
    """Run one rollout and score it. Never raises for infrastructure failures."""
    if k_index < 0:
        raise ContractError("k_index must be non-negative")
    started = ctx.clock()
    deadline = started + ctx.max_wall_s if ctx.max_wall_s is not None else None
    base = {"candidate": candidate.digest, "task": task.task_id, "k": k_index, "seed": seed, "model": ctx.model_identity,
            "env": ctx.env}
    rollout_id = "r" + digest(base)[:24]
    counting = _CountingChat(ctx.chat, deadline, ctx.clock)
    infra_error = None
    timed_out = False
    trace, output = [], {}
    try:
        trace, output = workload.run(public_task(task), candidate.files, counting.chat, ctx.model, seed)
    except RolloutDeadline:
        timed_out = True
    except (ModelError, SandboxError) as exc:
        infra_error = type(exc).__name__ + ": " + str(exc)
    finally:
        cleanup = pop_cleanup(workload)
    wall = ctx.clock() - started

    if not isinstance(trace, list) or not isinstance(output, dict):
        raise ContractError("workload must return (list, dict); got " + type(trace).__name__ + ", " + type(output).__name__)
    if timed_out:
        output = dict(output)
        output.setdefault("abstained", True)
        output["error"] = "deadline"
    meta = {"k_index": k_index, "model_calls": counting.calls, "parent": candidate.parent, **ctx.meta}
    if timed_out:
        meta["timed_out"] = True
    served = (counting.identity or {}).get("served")
    if served is not None:
        meta["served_model"] = served
    if cleanup is not None:
        meta["cleanup"] = cleanup

    if infra_error is not None:
        meta["infra_error"] = infra_error
        output = dict(output)
        output["error"] = infra_error
        scores = {}
        trace = trace if isinstance(trace, list) else []
    else:
        scores = workload.evaluate_task(task, output)
        if not isinstance(scores, dict):
            raise ContractError("workload.evaluate_task must return a dict")
        owned = {"latency", "cost"} & set(scores)
        if owned:
            # One producer only: the runner derives these from wall time, tokens and the declared price.
            raise ContractError("workload scorer must not define runner-owned scores: " + ", ".join(sorted(owned)))
        for name, value in scores.items():
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
                raise ContractError("score " + str(name) + " must be a finite number or None")
        tags = workload.failure_tags(task, output, trace)
        if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
            raise ContractError("workload.failure_tags must return a list of strings")
        meta["failure_tags"] = list(tags)
        scores["latency"] = wall
        cost = counting.cost(ctx.price_per_mtok)
        if cost is not None:
            scores["cost"] = cost

    digest_of_split = ctx.dataset_digests.get(task.split)
    if digest_of_split is not None:
        meta["dataset_digest"] = digest_of_split

    trial = Trial(rollout_id, task.task_id, task.split, candidate.digest, candidate.parent, dict(ctx.model_identity), dict(ctx.env),
                  seed, trace, output, {name: (None if value is None else float(value)) for name, value in scores.items()},
                  counting.tokens(), wall, infra_failed=infra_error is not None,
                  cleanup_verified=bool(cleanup and cleanup.get("cleanup_verified")), started_at=now(), meta=meta)
    # Checks need the full task (gold, expected); they run here, outside the rollout.
    return _with_checks(trial, ctx.checks, task) if infra_error is None else trial
