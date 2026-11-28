#!/usr/bin/env python3
"""Evaluation metrics over lists of `Trial` records.

Scope: pure functions on in-memory trials. No model calls, no LLM judge, no I/O.

Rules that hold throughout this module:
- `None` means "not measured" and is never treated as 0.
- An `infra_failed` trial is never a valid attempt: it is excluded from every
  aggregate and its task is flagged incomplete.
- pass@k uses the unbiased HumanEval estimator; pass^k uses its mirror image
  C(c, k) / C(n, k). Both are undefined for a task with fewer than k valid
  trials; such tasks are dropped from the estimate (not counted as failures).

Limitations: metrics are point estimates per candidate. They say nothing about
uncertainty; use `rsi_harness.eval.stats.compare` for that.
"""
from __future__ import annotations

from collections import defaultdict
import math

from ..core.errors import ContractError
from ..core.io import canonical_bytes
from ..core.records import Trial

PASS_AT_K = "pass_at_k"
PASS_POWER_K = "pass_power_k"
# Trial.tokens uses the OpenAI usage names; `summarize` reports them under these shorter keys.
TOKEN_KEYS = {"prompt": "prompt_tokens", "completion": "completion_tokens", "total": "total_tokens"}
CHECK_STATUSES = ("passed", "failed", "unknown")


class TrialTable(dict):
    """`{task_id: [valid Trial, ...]}` plus what was excluded and why.

    Attributes
    candidate, split  the single candidate / split every trial belongs to
    incomplete        frozenset of task ids that had at least one infra failure
                      (a task whose trials all failed is present with an empty list)
    infra_failed      `{task_id: [Trial, ...]}` of the excluded trials
    """

    def __init__(self, groups, infra_failed, candidate, split):
        super().__init__(groups)
        self.candidate = candidate
        self.split = split
        self.infra_failed = {key: list(value) for key, value in infra_failed.items()}
        self.incomplete = frozenset(self.infra_failed)


def _measured(trial, metric):
    value = trial.score(metric)
    if value is None or not math.isfinite(value):
        return None
    return value


def trial_table(trials, metric="score") -> TrialTable:
    """Group valid trials by task.

    Refuses (ContractError) trials that mix candidates or splits, a non-string
    metric, or a duplicated rollout_id (the same rollout counted twice would
    inflate every aggregate). Infra-failed trials are moved to `.infra_failed`
    and their task ids to `.incomplete`; they are not in the mapping values.
    """
    if not isinstance(metric, str) or not metric:
        raise ContractError("metric must be a non-empty string")
    groups = defaultdict(list)
    failed = defaultdict(list)
    seen_rollouts = set()
    candidate = None
    split = None
    for trial in trials:
        if not isinstance(trial, Trial):
            raise ContractError("trial_table expects rsi_harness.core.Trial records")
        if trial.rollout_id in seen_rollouts:
            raise ContractError("duplicate rollout_id: " + trial.rollout_id)
        seen_rollouts.add(trial.rollout_id)
        if candidate is None:
            candidate, split = trial.candidate, trial.split
        elif trial.candidate != candidate:
            raise ContractError("trials mix candidates: " + candidate + " and " + trial.candidate)
        elif trial.split != split:
            raise ContractError("trials mix splits: " + split + " and " + trial.split)
        if trial.infra_failed:
            failed[trial.task_id].append(trial)
            groups.setdefault(trial.task_id, [])
        else:
            groups[trial.task_id].append(trial)
    if candidate is None:
        raise ContractError("trial_table needs at least one trial")
    return TrialTable(groups, failed, candidate, split)


def task_means(table, metric) -> dict:
    """`{task_id: mean}` over measured scores; tasks with nothing measured map to None."""
    means = {}
    for task_id, trials in table.items():
        values = [value for value in (_measured(trial, metric) for trial in trials) if value is not None]
        means[task_id] = math.fsum(values) / len(values) if values else None
    return means


def average_score(table, metric):
    """Mean of per-task means (every task weighted equally); None if nothing is measured.

    Incomplete tasks (`.incomplete`) are not special-cased here: a task with no
    valid trial has nothing measured and drops out. Callers that must not
    silently drop tasks should check `.incomplete` (see `stats.compare`).
    """
    means = [mean for mean in task_means(table, metric).values() if mean is not None]
    if not means:
        return None
    return math.fsum(means) / len(means)


def _passes(table, metric, threshold):
    """`[(n, c)]` per task: valid trials and how many pass. Passes are only counted on measured scores."""
    counts = []
    for trials in table.values():
        values = [value for value in (_measured(trial, metric) for trial in trials) if value is not None]
        counts.append((len(values), sum(1 for value in values if value >= threshold)))
    return counts


def _check_k(k):
    if isinstance(k, bool) or not isinstance(k, int) or k < 1:
        raise ContractError("k must be a positive integer")


def pass_at_k(table, metric, k=1, threshold=1.0):
    """Unbiased HumanEval estimator 1 - C(n-c, k) / C(n, k), averaged over tasks with n >= k.

    None when no task has k measured trials. Tasks with n < k are not failures;
    they are simply not estimable at this k.
    """
    _check_k(k)
    estimates = [1.0 - math.comb(n - c, k) / math.comb(n, k) for n, c in _passes(table, metric, threshold) if n >= k]
    if not estimates:
        return None
    return math.fsum(estimates) / len(estimates)


def pass_power_k(table, metric, k=1, threshold=1.0):
    """Probability that k draws all pass, estimated as C(c, k) / C(n, k), averaged over tasks with n >= k.

    This is the unbiased mirror of pass@k. Note its behaviour at the boundary:
    when n == k the estimate is exactly 1 or 0, and any task with c < k gets 0.
    None when no task has k measured trials.
    """
    _check_k(k)
    estimates = [math.comb(c, k) / math.comb(n, k) for n, c in _passes(table, metric, threshold) if n >= k]
    if not estimates:
        return None
    return math.fsum(estimates) / len(estimates)


def consistency(table, metric):
    """Fraction of multi-trial tasks whose measured scores are all exactly equal.

    Tasks with fewer than two measured trials are excluded from the denominator.
    None when no task has two measured trials ("not measured", not 1.0).
    """
    same = 0
    total = 0
    for trials in table.values():
        values = [value for value in (_measured(trial, metric) for trial in trials) if value is not None]
        if len(values) < 2:
            continue
        total += 1
        if all(value == values[0] for value in values):
            same += 1
    if total == 0:
        return None
    return same / total


def _claims_answer(output) -> bool:
    """True when the output states an answer: not abstaining and a non-null answer.value."""
    if not isinstance(output, dict) or output.get("abstained", False):
        return False
    answer = output.get("answer")
    return isinstance(answer, dict) and answer.get("value") is not None


def silent_error_rate(table, metric="score"):
    """Fraction of scored attempts that are confidently wrong, for a pass/fail metric.

    An attempt is silently wrong when its measured score is 0 and the output
    claims an answer (not abstained, non-null `answer.value`). The denominator
    is every valid attempt with a measured score, so an abstention on a wrong
    answer lowers the rate instead of counting as a failure.

    None when the outputs carry no answer information at all (no trial has an
    `answer` key), or when nothing is scored.
    """
    if metric != "score":
        return None
    wrong = 0
    scored = 0
    saw_answer_field = False
    for trials in table.values():
        for trial in trials:
            value = _measured(trial, metric)
            if value is None:
                continue
            output = trial.output if isinstance(trial.output, dict) else {}
            if "answer" in output:
                saw_answer_field = True
            scored += 1
            if value == 0 and _claims_answer(output):
                wrong += 1
    if scored == 0 or not saw_answer_field:
        return None
    return wrong / scored


def _sum_if_complete(trials, getter):
    """Sum of `getter(trial)`; None unless every trial reports a finite number."""
    total = 0.0
    for trial in trials:
        value = getter(trial)
        if value is None:
            return None
        total += value
    return total


def _token_count(trial, key):
    """One usage counter of a trial; None unless it is a finite, non-negative number."""
    value = trial.tokens.get(key) if isinstance(trial.tokens, dict) else None
    if (value is None or isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
            or value < 0):
        return None
    return float(value)


def _token_total(trial):
    """Measured `total_tokens` when present; otherwise prompt + completion when both are present; else None.

    The same rule the runner applies when a gateway omits `total_tokens`.
    """
    total = _token_count(trial, "total_tokens")
    if total is not None:
        return total
    prompt, completion = _token_count(trial, "prompt_tokens"), _token_count(trial, "completion_tokens")
    return prompt + completion if prompt is not None and completion is not None else None


def check_summary(trials) -> dict | None:
    """Aggregate `trial.meta["checks"]` over one candidate's valid trials.

    Returns `{check name: {"passed": n, "failed": n, "unknown": n}}`, or None when
    no valid trial carries a non-empty `meta["checks"]` list (checks not run).

    Rules: infra-failed trials are excluded (the runner does not check them). A
    status outside passed/failed/unknown is counted as "unknown", never as
    "passed". A malformed entry (not an object, or without a non-empty string
    `name` and a string `status`) raises ContractError rather than being
    dropped silently. This is a count of outcomes, not a score: the numeric
    score the runner derives is `scores["check_violations"]`.
    """
    table = trials if isinstance(trials, TrialTable) else trial_table(trials)
    summary = None
    for task_id in sorted(table):
        for trial in table[task_id]:
            checks = trial.meta.get("checks")
            if not isinstance(checks, list) or not checks:
                continue
            if summary is None:
                summary = {}
            for item in checks:
                if not isinstance(item, dict):
                    raise ContractError("check result must be an object")
                name, status = item.get("name"), item.get("status")
                if not isinstance(name, str) or not name or not isinstance(status, str):
                    raise ContractError("check result needs a non-empty string name and a string status")
                counts = summary.setdefault(name, {"passed": 0, "failed": 0, "unknown": 0})
                counts[status if status in CHECK_STATUSES else "unknown"] += 1
    return summary


def _answer_key(trial):
    """Canonical text of what a trial states as its answer, or None when it states none.

    Only value, unit and kind are compared. An abstention, a missing answer, a
    null value or an answer that cannot be serialised all map to None, which is
    different from any stated answer (so "two answered, one abstained" is not
    consistent).
    """
    output = trial.output
    if not isinstance(output, dict) or output.get("abstained", False):
        return None
    answer = output.get("answer")
    if not isinstance(answer, dict) or answer.get("value") is None:
        return None
    try:
        return canonical_bytes({"value": answer.get("value"), "unit": answer.get("unit"), "kind": answer.get("kind")})
    except ContractError:
        return None


def answer_consistency(trials) -> float | None:
    """Fraction of multi-trial tasks that gave the same answer on every trial.

    This is the project's own "consistency" (topic doc section 1.5): identical
    answers across k runs. It differs from pass^k in both directions: a task
    that returns the same wrong number three times is answer-consistent but
    fails pass^3; a task that passes once and fails twice is neither. Do not
    confuse it with `consistency`, which compares scores; on a 0/1 score that
    is "all pass or all fail" and says nothing about whether the wrong answers
    were the same.

    Tasks with fewer than two valid trials, or with no trial stating an
    answer, are left out of the denominator. None when no task remains.
    """
    table = trials if isinstance(trials, TrialTable) else trial_table(trials)
    same = 0
    total = 0
    for trials_ in table.values():
        if len(trials_) < 2:
            continue
        keys = [_answer_key(trial) for trial in trials_]
        if all(key is None for key in keys):
            continue
        total += 1
        if len(set(keys)) == 1:
            same += 1
    if total == 0:
        return None
    return same / total


def summarize(trials, metric, k=1) -> dict:
    """One-candidate summary. Keys: see the returned dict below.

    `n_tasks` counts every task id seen; `n_complete_tasks` excludes tasks hit by
    infra failures and tasks without a valid trial. Token and wall-time totals are
    None unless every valid trial reports them (a partial sum would understate).

    Token keys are renamed from the Trial's OpenAI usage names:
    `tokens["prompt"]` = sum of `prompt_tokens`, `tokens["completion"]` = sum of
    `completion_tokens`, and `tokens["total"]` = sum of `total_tokens` where
    measured, otherwise prompt + completion where both are measured.

    `consistency` compares scores; `answer_consistency` compares answers (see
    `answer_consistency`). `checks` is `check_summary` (None when no checks
    were run). `silent_error_rate` is only defined for the metric "score".
    """
    table = trials if isinstance(trials, TrialTable) else trial_table(trials, metric)
    valid = [trial for trials_ in table.values() for trial in trials_]
    tokens = None
    if valid:
        prompt = _sum_if_complete(valid, lambda trial: _token_count(trial, "prompt_tokens"))
        completion = _sum_if_complete(valid, lambda trial: _token_count(trial, "completion_tokens"))
        tokens = {"prompt": prompt, "completion": completion, "total": _sum_if_complete(valid, _token_total)}

    def wall(trial):
        value = trial.wall_s
        if value is None or isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return None
        return float(value)

    wall_s_total = _sum_if_complete(valid, wall) if valid else None
    means = task_means(table, metric)
    per_task = {}
    for task_id, trials_ in table.items():
        values = [value for value in (_measured(trial, metric) for trial in trials_) if value is not None]
        per_task[task_id] = {"mean": means[task_id], "trials": len(trials_),
                             "all_pass": all(value >= 1.0 for value in values) if values else None}
    return {
        "candidate": table.candidate,
        "split": table.split,
        "metric": metric,
        "n_tasks": len(table),
        "n_complete_tasks": sum(1 for task_id, trials_ in table.items() if task_id not in table.incomplete and trials_),
        "average": average_score(table, metric),
        PASS_AT_K: pass_at_k(table, metric, k),
        PASS_POWER_K: pass_power_k(table, metric, k),
        "consistency": consistency(table, metric),
        "silent_error_rate": silent_error_rate(table, metric),
        "infra_failed": sum(len(items) for items in table.infra_failed.values()),
        # Cleanup is a property of the sandbox, not of the score, so infra-failed trials count too.
        "cleanup_unverified": sum(1 for trial in valid + [t for items in table.infra_failed.values() for t in items]
                                  if not trial.cleanup_verified),
        "tokens": tokens,
        "wall_s_total": wall_s_total,
        "checks": check_summary(table),
        "answer_consistency": answer_consistency(table),
        "incomplete_tasks": sorted(table.incomplete),
        "per_task": per_task,
    }
