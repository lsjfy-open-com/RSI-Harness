#!/usr/bin/env python3
"""Paired statistics for promotion decisions.

Scope: pure Python, seeded, deterministic. Every function here is an
approximation tuned for small evaluation sets (tens to a few hundred tasks).

These are NOT a license to promote. `compare` refuses to run on evidence that
is unpaired or inconsistent, but a significant p-value from 20 tasks is still a
weak statement: the minimum detectable effect at that size is tens of
percentage points (see `min_detectable_effect`). The caller must combine
`significant`, `paired_complete`, effect size and regression checks.
"""
from __future__ import annotations

from fractions import Fraction
import math
import random
from statistics import NormalDist

from ..core.errors import ContractError, EvidenceError
from ..core.io import canonical_bytes
from ..core.records import Trial
from .metrics import TrialTable, pass_at_k, pass_power_k, task_means, trial_table

PASS_THRESHOLD = 1.0


def _finite(value, label):
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ContractError(label + " must be a finite number")
    return float(value)


def _unit_interval(value, label):
    """A probability strictly between 0 and 1; 0 and 1 are degenerate and refused."""
    value = _finite(value, label)
    if not 0 < value < 1:
        raise ContractError(label + " must be strictly between 0 and 1")
    return value


def _positive_int(value, label):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ContractError(label + " must be a positive integer")
    return value


def paired_bootstrap(deltas, n_resamples=2000, alpha=0.05, seed=0):
    """Percentile bootstrap of the mean of paired differences (b - a).

    Returns `{"mean", "ci_low", "ci_high", "p_two_sided", "n", "n_resamples"}`.

    Method
    - Resample the per-task deltas with replacement `n_resamples` times using
      `random.Random(seed)`; the result is a deterministic function of the input.
    - CI: percentile interval, the `alpha/2` and `1 - alpha/2` empirical
      quantiles of the resampled means (order statistics, no interpolation).
    - p: two-sided. With observed mean m > 0, count the resampled means that
      fall on the other side of zero (<= 0); p = min(1, 2 * (count + 1) / (R + 1)).
      Symmetrically for m < 0; m == 0 gives p = 1. The "+1" keeps p strictly
      above 0, so the floor is 2 / (R + 1).

    Limitations (be honest about them in reports)
    - Percentile intervals under-cover for small n and skewed deltas; no BCa.
    - The p-value is not a true null-redistribution p-value: the resampled means
      are centred on m, not on 0, so the "other side of zero" count is
      optimistic (anti-conservative) when n is small. It is not the
      Efron-Tibshirani |m* - m| >= |m| form.
    - Assumes tasks are independent and exchangeable. Near-duplicate questions
      in a val split violate this and shrink the interval.
    - Resolution is limited by R: with R = 2000 the smallest attainable p is
      about 0.001.
    - No correction for multiple comparisons across candidates or generations.
    """
    deltas = list(deltas)
    if not deltas:
        raise ContractError("paired_bootstrap needs at least one delta")
    deltas = [_finite(value, "delta") for value in deltas]
    n_resamples = _positive_int(n_resamples, "n_resamples")
    alpha = _unit_interval(alpha, "alpha")
    n = len(deltas)
    mean = math.fsum(deltas) / n
    rng = random.Random(seed)
    resampled = []
    for _ in range(n_resamples):
        resampled.append(math.fsum(deltas[int(rng.random() * n)] for _ in range(n)) / n)
    resampled.sort()
    if mean == 0:
        p = 1.0
    else:
        other_side = sum(1 for value in resampled if (value <= 0 if mean > 0 else value >= 0))
        p = min(1.0, 2.0 * (other_side + 1) / (n_resamples + 1))
    low = resampled[min(int(math.floor(alpha / 2 * n_resamples)), n_resamples - 1)]
    high = resampled[min(int(math.floor((1 - alpha / 2) * n_resamples)), n_resamples - 1)]
    return {"mean": mean, "ci_low": low, "ci_high": high, "p_two_sided": p, "n": n, "n_resamples": n_resamples}


def mcnemar_exact(x, y):
    """Exact McNemar test on paired binary outcomes (1 = pass, 0 = fail).

    Returns `{"p", "b", "c"}`: b = x pass / y fail, c = x fail / y pass, and the
    two-sided exact binomial p-value of b out of b + c against p = 0.5
    (doubled tail, capped at 1; 1.0 when b + c == 0). None is refused: an
    unmeasured outcome is not a failure.

    Limitations: a pure sign test. It ignores effect magnitude on graded
    metrics and has very low power below roughly 10 discordant pairs.
    """
    x = list(x)
    y = list(y)
    if len(x) != len(y):
        raise ContractError("mcnemar_exact needs equally long paired outcomes")
    if not x:
        raise ContractError("mcnemar_exact needs at least one pair")
    b = 0
    c = 0
    for pair_x, pair_y in zip(x, y):
        pair_x = _binary(pair_x)
        pair_y = _binary(pair_y)
        if pair_x and not pair_y:
            b += 1
        elif pair_y and not pair_x:
            c += 1
    total = b + c
    if total == 0:
        return {"p": 1.0, "b": 0, "c": 0}
    # Exact integer tail counts out of 2^total; the doubled smaller tail is capped at 1.
    lower = sum(math.comb(total, i) for i in range(b + 1))
    upper = sum(math.comb(total, i) for i in range(b, total + 1))
    p = min(Fraction(1), Fraction(2 * min(lower, upper), 1 << total))
    return {"p": float(p), "b": b, "c": c}


def _binary(value):
    if value is None:
        raise ContractError("binary outcome is None (not measured); it cannot be treated as pass or fail")
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise ContractError("binary outcome must be 0/1/True/False")


def _identity(trials, key):
    """The single value of `trial.key` across trials; EvidenceError if it varies."""
    seen = set()
    value = None
    for trial in trials:
        item = getattr(trial, key)
        try:
            token = canonical_bytes(item)
        except ContractError:
            raise EvidenceError("trial " + key + " identity is not canonical JSON") from None
        if token in seen:
            continue
        seen.add(token)
        value = item
    if len(seen) > 1:
        raise EvidenceError("trials have different " + key + " identity; comparison refused")
    return value


def compare(trials_a, trials_b, metric, alpha=0.05, n_resamples=2000, seed=0, k=1, threshold=PASS_THRESHOLD):
    """Paired comparison of candidate b against candidate a on per-task means (delta = b - a).

    Returns `{"metric", "n_tasks", "delta", "ci_low", "ci_high", "p",
    "significant", "paired_complete"}` plus the per-side pass@k / pass^k and an
    exact McNemar on per-task pass/fail (`mcnemar`, `pass_at_k_a`, ...).

    Raises EvidenceError, and must not be worked around, when:
    - the two sides see different task id sets or different splits;
    - either side has an incomplete task (any infra-failed trial, or a task
      with no valid trial);
    - trials differ in `model`, `env` or in the data digest
      (`trial.meta["dataset_digest"]`: all must be equal, and a mix of present
      and absent is refused; all absent is allowed), within a side or across
      sides;
    - either side has zero valid trials, or nothing is measurable on the metric.

    `paired_complete` is False when some task could not be paired (metric None
    on one side, or fewer than k valid trials on a side); the statistics are
    then computed on the paired subset only. `significant` is `p < alpha`
    and says nothing about regressions; that is the caller's job.
    """
    table_a = _table(trials_a, metric)
    table_b = _table(trials_b, metric)
    _positive_int(k, "k")
    if table_a.split != table_b.split:
        raise EvidenceError("splits differ: " + table_a.split + " and " + table_b.split)
    if set(table_a) != set(table_b):
        only_a = sorted(set(table_a) - set(table_b))
        only_b = sorted(set(table_b) - set(table_a))
        raise EvidenceError("task sets differ; only in a: " + str(only_a) + "; only in b: " + str(only_b))
    for table in (table_a, table_b):
        if table.incomplete:
            raise EvidenceError("candidate " + table.candidate + " has infra-failed tasks: " + str(sorted(table.incomplete)))
        empty = sorted(task_id for task_id, trials in table.items() if not trials)
        if empty:
            raise EvidenceError("candidate " + table.candidate + " has tasks without a valid trial: " + str(empty))
    all_trials = [t for trials in table_a.values() for t in trials] + [t for trials in table_b.values() for t in trials]
    for key in ("model", "env"):
        _identity(all_trials, key)
    _dataset_identity(all_trials)

    means_a = task_means(table_a, metric)
    means_b = task_means(table_b, metric)
    paired = []
    for task_id in sorted(table_a):
        if means_a[task_id] is None or means_b[task_id] is None:
            continue
        if len(table_a[task_id]) < k or len(table_b[task_id]) < k:
            continue
        paired.append(means_b[task_id] - means_a[task_id])
    if not paired:
        raise EvidenceError("no task is measurable on metric " + metric + " with k=" + str(k) + " on both sides")
    complete = len(paired) == len(table_a) and all(
        len(table_a[task_id]) == len(table_b[task_id]) for task_id in table_a)
    boot = paired_bootstrap(paired, n_resamples=n_resamples, alpha=alpha, seed=seed)
    pass_a, pass_b = _binary_passes(table_a, means_a), _binary_passes(table_b, means_b)
    mcnemar = mcnemar_exact(pass_a, pass_b) if pass_a is not None and pass_b is not None else None
    return {
        "metric": metric,
        "n_tasks": len(table_a),
        "n_paired_tasks": len(paired),
        "delta": boot["mean"],
        "ci_low": boot["ci_low"],
        "ci_high": boot["ci_high"],
        "p": boot["p_two_sided"],
        "significant": boot["p_two_sided"] < alpha,
        "paired_complete": complete,
        "candidate_a": table_a.candidate,
        "candidate_b": table_b.candidate,
        "split": table_a.split,
        "pass_at_k_a": pass_at_k(table_a, metric, k, threshold),
        "pass_at_k_b": pass_at_k(table_b, metric, k, threshold),
        "pass_power_k_a": pass_power_k(table_a, metric, k, threshold),
        "pass_power_k_b": pass_power_k(table_b, metric, k, threshold),
        "mcnemar": mcnemar,
    }


def _table(trials, metric) -> TrialTable:
    if isinstance(trials, TrialTable):
        if not any(trials.values()):
            raise EvidenceError("candidate " + trials.candidate + " has zero valid trials")
        return trials
    trials = list(trials)
    if not trials:
        raise EvidenceError("comparison needs trials on both sides; one side is empty")
    if not all(isinstance(trial, Trial) for trial in trials):
        raise ContractError("compare expects rsi_harness.core.Trial records")
    table = trial_table(trials, metric)
    if not any(table.values()):
        raise EvidenceError("candidate " + table.candidate + " has zero valid trials")
    return table


def _dataset_identity(trials):
    """Data digest is a convention, not a Trial field (integrator ruling, 2026-11-28).

    The runner writes `trial.meta["dataset_digest"]` on every trial it produces,
    per split. Within one comparison all trials must carry the same digest.
    Hand-built records may all omit it ("all absent" is allowed), but a mix of
    present and absent is inconsistent evidence and is refused.
    """
    seen = set()
    missing = 0
    for trial in trials:
        token = trial.meta.get("dataset_digest")
        if token is None:
            missing += 1
            continue
        if not isinstance(token, str):
            raise EvidenceError("trial meta dataset_digest must be a string")
        seen.add(token)
        if len(seen) > 1:
            raise EvidenceError("trials have different dataset_digest; comparison refused")
    if seen and missing:
        raise EvidenceError("some trials carry a dataset_digest and others do not (" + str(len(seen) + missing)
                            + " trials, " + str(missing) + " without); comparison refused")


def _binary_passes(table, means):
    """Per-task 1/0 on the pass threshold, in sorted task order.

    None unless every task's mean is exactly 0.0 or 1.0: graded or partial
    metrics have no honest binary outcome, so McNemar is simply not reported.
    """
    outcomes = []
    for task_id in sorted(table):
        mean = means[task_id]
        if mean is None or mean not in (0.0, 1.0):
            return None
        outcomes.append(1 if mean >= PASS_THRESHOLD else 0)
    return outcomes


def _z(alpha, power):
    normal = NormalDist()
    return normal.inv_cdf(1 - alpha / 2) + normal.inv_cdf(power)


def repeat_variance(table, metric, threshold=PASS_THRESHOLD):
    """How much a candidate's pass/fail outcome varies across repeated trials of the same task.

    Input is a `metrics.TrialTable` (one candidate, several trials per task).
    Returns a dict, or None when no task has a measured score:
      n_tasks, n_tasks_repeated, k_mean   coverage of the repeat design
      mean_task_var   mean over repeated tasks of the unbiased sample variance of
                      the 0/1 outcomes (the per-task pass variance E3 asks for)
      icc             intra-class correlation of the outcome within a task,
                      one-way ANOVA estimator (MSB - MSW) / (MSB + (k-1) MSW);
                      None if fewer than two repeated tasks. Negative values are
                      reported as is: they mean no more within-task agreement
                      than chance, and are treated as 0 by callers.
      design_effect   1 + (k_mean - 1) icc
      k_eff           k_mean / design_effect: the number of independent trials
                      the repeats are worth. Equal to k_mean when icc is 0.

    Approximations: the ANOVA estimator assumes a balanced design; with uneven
    trial counts k_mean is used. With ~20 tasks the icc estimate itself is too
    noisy to distinguish 0 from 0.3.
    """
    rows = []
    for trials in table.values():
        values = [value for value in (trial.score(metric) for trial in trials)
                  if value is not None and math.isfinite(value)]
        if values:
            rows.append([1 if value >= threshold else 0 for value in values])
    if not rows:
        return None
    repeated = [row for row in rows if len(row) >= 2]
    result = {"n_tasks": len(rows), "n_tasks_repeated": len(repeated),
              "k_mean": math.fsum(len(row) for row in rows) / len(rows),
              "mean_task_var": None, "icc": None, "design_effect": None, "k_eff": None}
    if not repeated:
        return result
    variances = [_sample_var(row) for row in repeated]
    k_mean = math.fsum(len(row) for row in repeated) / len(repeated)
    result["mean_task_var"] = math.fsum(variances) / len(variances)
    if len(repeated) >= 2:
        ms_within = result["mean_task_var"]
        ms_between = k_mean * _sample_var([math.fsum(row) / len(row) for row in repeated])
        denominator = ms_between + (k_mean - 1) * ms_within
        if denominator > 0:
            rho = (ms_between - ms_within) / denominator
            result["icc"] = rho
            result["design_effect"] = 1 + (k_mean - 1) * max(rho, 0.0)
            result["k_eff"] = k_mean / result["design_effect"]
    return result


def _sample_var(values):
    n = len(values)
    mean = math.fsum(values) / n
    return math.fsum((value - mean) ** 2 for value in values) / (n - 1)


def min_detectable_effect(n_tasks, base_pass_rate, k=1, alpha=0.05, power=0.8):
    """Absolute effect (fraction of tasks, 0..1) detectable on a paired pass rate, normal approximation.

    Assumptions, all of which are optimistic:
    - both candidates pass each task with `base_pass_rate` independently, so the
      discordant rate is p_d = 2 p (1 - p) and Var(b - a) per task is p_d;
    - per-task differences are i.i.d. and roughly normal, which is doubtful
      below ~30 tasks;
    - `k` independent trials per task shrink the variance by k (score is the
      per-task mean of k trials). Within-task correlation across trials
      (over-dispersion) reduces this gain to k_eff = k / (1 + (k - 1) rho); E3
      exists to measure rho (`repeat_variance`). Until then, k = 1 is the
      honest setting.

    Returns (z_{1-alpha/2} + z_{power}) * sqrt(p_d / (n * k)). With ~20 tasks
    this is tens of percentage points: most real improvements are invisible at
    that size. Multiply by 100 for percentage points. A base rate of exactly
    0 or 1 has zero variance under the model and is refused rather than
    reported as a zero MDE.
    """
    n_tasks = _positive_int(n_tasks, "n_tasks")
    k = _positive_int(k, "k")
    alpha = _unit_interval(alpha, "alpha")
    power = _unit_interval(power, "power")
    discordant = _discordant(base_pass_rate)
    return _z(alpha, power) * math.sqrt(discordant / (n_tasks * k))


def _discordant(base_pass_rate):
    p = _unit_interval(base_pass_rate, "base_pass_rate")
    return 2 * p * (1 - p)


def required_tasks(effect, base_pass_rate, k=1, alpha=0.05, power=0.8):
    """Smallest n for which `min_detectable_effect(n, ...) <= effect` under the same assumptions.

    `effect` is absolute (fraction of tasks, 0..1). The result is rounded up,
    so it is slightly conservative. Same refusals as `min_detectable_effect`.
    """
    effect = _finite(effect, "effect")
    if not 0 < effect < 1:
        raise ContractError("effect must be strictly between 0 and 1 (absolute fraction of tasks)")
    discordant = _discordant(base_pass_rate)
    k = _positive_int(k, "k")
    alpha = _unit_interval(alpha, "alpha")
    power = _unit_interval(power, "power")
    n = (_z(alpha, power) * math.sqrt(discordant / k) / effect) ** 2
    return max(1, math.ceil(n - 1e-9))
