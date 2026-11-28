#!/usr/bin/env python3
"""Rollout and suite execution: workload protocol, one-rollout runner, split guards, test seal."""
from __future__ import annotations

from .rollout import Candidate, RolloutContext, RolloutDeadline, run_trial
from .sandboxed import SandboxedWorkload
from .suite import TestSeal, final_test_rollout, run_final_test, run_suite, seal_verifier, suite_rollout, trial_seed
from .workload import Workload, pop_cleanup, public_task

__all__ = ["Candidate", "RolloutContext", "RolloutDeadline", "run_trial", "SandboxedWorkload", "TestSeal", "run_final_test", "seal_verifier", "suite_rollout", "final_test_rollout",
           "run_suite", "trial_seed", "Workload", "pop_cleanup", "public_task"]
