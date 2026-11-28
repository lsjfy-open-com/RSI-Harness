from __future__ import annotations

import json
import unittest

from rsi_harness.core import EvidenceError
from rsi_harness.core import ContractError
from rsi_harness.optimizer.feedback import build_feedback, canary_report
from rsi_harness.optimizer.mutation import apply_mutation

from .fakes import TRAIN_MARKER, make_rollout, make_tasks, write_quality


def train_trials(count=3, events=5, **rollout_kwargs):
    tasks = make_tasks("t", "train", count)
    files = apply_mutation({"agent/skills/nlq.md": "# skill\nquality=0.3\n"}, write_quality(0.3))
    trials = make_rollout(**rollout_kwargs)({"digest": "c" * 64, "files": files}, tasks, 1, 7)
    for trial in trials:
        trial.trace.extend([{"tool": "query", "arguments": {"sql": "SELECT " + "x" * 50}, "result": "ok"}] * (events - len(trial.trace)))
    return tasks, trials


class FeedbackTests(unittest.TestCase):
    def test_any_non_train_trial_or_task_is_refused(self):
        _, trials = train_trials()
        for split in ("val", "test", "regression"):
            with self.assertRaises(EvidenceError, msg=split):
                build_feedback([trials[0].replace(split=split)])
            with self.assertRaises(EvidenceError, msg=split):
                build_feedback(trials, tasks=make_tasks("v", split, 1))
        self.assertEqual("train", build_feedback(trials)["split"])
        self.assertEqual("train", build_feedback([trial.to_dict() for trial in trials])["split"])

    def test_case_carries_input_scores_tags_and_full_trace_but_never_gold(self):
        tasks, trials = train_trials(count=2, events=3)
        feedback = build_feedback(trials, tasks=tasks)
        dumped = json.dumps(feedback)
        self.assertNotIn("GOLD-", dumped)
        self.assertIn("q t 0", dumped)
        self.assertIn("SELECT 1", dumped)
        self.assertIn(TRAIN_MARKER, dumped)
        case = feedback["cases"][0]
        self.assertEqual(["wrong_join"], case["failure_tags"])
        self.assertEqual(3, case["event_count"])
        self.assertIn("score", case["mean_scores"])
        self.assertIsNotNone(case["final_output"])
        self.assertEqual(["wrong_join"], feedback["failure_tags"])
        self.assertEqual(0, feedback["truncated_cases"])

    def test_truncation_is_counted(self):
        tasks, trials = train_trials(count=5, events=10)
        feedback = build_feedback(trials, tasks=tasks, max_cases=2, max_events_per_case=4, max_field_chars=20)
        self.assertEqual(5, feedback["n_cases"])
        self.assertEqual(3, feedback["truncated_cases"])
        self.assertEqual(5 * (10 - 4), feedback["truncated_events"])
        self.assertGreater(feedback["truncated_fields"], 0)
        self.assertTrue(all(len(case["trace"]) == 4 for case in feedback["cases"]))

    def test_redact_reaches_every_string_and_infra_failures_are_excluded(self):
        tasks, trials = train_trials(count=3)
        feedback = build_feedback(trials, tasks=tasks, redact=lambda text: text.replace("SELECT", "[REDACTED]"))
        self.assertNotIn("SELECT 1", json.dumps(feedback))
        self.assertIn("[REDACTED] 1", json.dumps(feedback))
        _, failing = train_trials(count=2, infra_fail_for=(0.3,))
        feedback = build_feedback(failing)
        self.assertEqual(0, feedback["n_cases"])
        self.assertEqual(2, feedback["infra_failed_trials"])

    def test_sanitized_mode_drops_arguments_and_results(self):
        _, trials = train_trials(count=1, events=2)
        full = build_feedback(trials)
        thin = build_feedback(trials, trace_mode="sanitized")
        self.assertIn("SELECT 1", json.dumps(full))
        self.assertNotIn("SELECT 1", json.dumps(thin))
        self.assertEqual(["query", "submit"], [event["tool"] for event in thin["cases"][0]["trace"]])
        with self.assertRaises(ContractError):
            build_feedback(trials, trace_mode="whatever")

    def test_canary_report_lists_leaks_only(self):
        report = canary_report({"a.md": "safe", "b.md": "leak ONE here"}, ["ONE", "TWO", ""])
        self.assertEqual(["ONE"], report["leaked"])
        self.assertEqual([], canary_report("nothing here", ["ONE"])["leaked"])


if __name__ == "__main__":
    unittest.main()
