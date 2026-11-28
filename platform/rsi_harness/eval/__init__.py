#!/usr/bin/env python3
"""Evaluation: metrics over trials, paired statistics for promotion, deterministic result-level checks.

- `metrics`  pass@k, pass^k, consistency (scores and answers), check summary, averages,
             silent-error rate, token totals (per candidate)
- `stats`    paired bootstrap, exact McNemar, `compare`, minimum detectable effect, repeat variance
- `checks`   registry of deterministic checks on a single (task, trial) result

Nothing here calls a model or a database. Statistical results are
approximations; see the docstrings in `stats` before quoting a p-value.
"""
from __future__ import annotations

from .checks import CheckResult, available, register, run_all, run_check
from .metrics import (TOKEN_KEYS, TrialTable, answer_consistency, average_score, check_summary, consistency, pass_at_k,
                      pass_power_k, silent_error_rate, summarize, task_means, trial_table)
from .stats import compare, mcnemar_exact, min_detectable_effect, paired_bootstrap, repeat_variance, required_tasks

__all__ = ["CheckResult", "register", "run_check", "run_all", "available", "TrialTable", "trial_table", "task_means",
           "average_score", "pass_at_k", "pass_power_k", "consistency", "silent_error_rate", "summarize",
           "paired_bootstrap", "mcnemar_exact", "compare", "min_detectable_effect", "required_tasks", "repeat_variance",
           "check_summary", "answer_consistency", "TOKEN_KEYS"]
