from __future__ import annotations
from itertools import combinations
import math
import unittest

from rsi_harness.core import ContractError
from rsi_harness.eval.metrics import (answer_consistency, average_score, check_summary, consistency, pass_at_k,
                                      pass_power_k, silent_error_rate, summarize, task_means, trial_table)
from . import UNMEASURED_TOKENS, checked, trial


def brute_force(table, k, threshold=1.0, want_all_pass=False):
    """Average over every k-subset of each task's trials: what 'unbiased' means."""
    estimates = []
    for trials in table.values():
        scores = [t.score("score") for t in trials]
        if len(scores) < k:
            continue
        outcomes = []
        for subset in combinations(scores, k):
            passed = [s >= threshold for s in subset]
            outcomes.append(all(passed) if want_all_pass else any(passed))
        estimates.append(sum(outcomes) / len(outcomes))
    return sum(estimates) / len(estimates) if estimates else None


class TrialTableTests(unittest.TestCase):
    def test_mixed_candidates_refused(self):
        with self.assertRaises(ContractError):
            trial_table([trial("t1"), trial("t2", candidate="c2")], "score")

    def test_mixed_splits_refused(self):
        with self.assertRaises(ContractError):
            trial_table([trial("t1", split="val"), trial("t2", split="train")], "score")

    def test_duplicate_rollout_refused(self):
        first = trial("t1")
        with self.assertRaises(ContractError):
            trial_table([first, trial("t1", rollout_id=first.rollout_id, seed=2)], "score")

    def test_empty_and_bad_metric_refused(self):
        with self.assertRaises(ContractError):
            trial_table([], "score")
        with self.assertRaises(ContractError):
            trial_table([trial()], "")

    def test_infra_failed_excluded_and_flagged(self):
        trials = [trial("t1", seed=1, score=1.0), trial("t1", seed=2, score=1.0, infra_failed=True),
                  trial("t2", seed=1, score=0.0), trial("t3", seed=1, score=0.0, infra_failed=True)]
        table = trial_table(trials, "score")
        self.assertEqual([t.seed for t in table["t1"]], [1])
        self.assertEqual(table["t3"], [])
        self.assertEqual(table.incomplete, {"t1", "t3"})
        self.assertEqual([t.task_id for t in table.infra_failed["t1"]], ["t1"])
        # A failing-but-valid trial still counts; an infra failure never does.
        self.assertEqual(average_score(table, "score"), 0.5)
        self.assertEqual(task_means(table, "score"), {"t1": 1.0, "t2": 0.0, "t3": None})

    def test_plain_dict_semantics_preserved(self):
        table = trial_table([trial("t1"), trial("t2")], "score")
        self.assertEqual(dict(table), {"t1": [table["t1"][0]], "t2": [table["t2"][0]]})
        self.assertEqual((table.candidate, table.split), ("c1", "val"))


class NoneIsNotZeroTests(unittest.TestCase):
    def test_unmeasured_trials_do_not_drag_means_down(self):
        table = trial_table([trial("t1", seed=1, score=None), trial("t1", seed=2, score=1.0)], "score")
        self.assertEqual(task_means(table, "score"), {"t1": 1.0})
        self.assertEqual(average_score(table, "score"), 1.0)

    def test_nothing_measured_is_none(self):
        table = trial_table([trial("t1", score=None), trial("t2", score=None)], "score")
        self.assertIsNone(average_score(table, "score"))
        self.assertIsNone(pass_at_k(table, "score"))
        self.assertIsNone(pass_power_k(table, "score"))

    def test_missing_metric_is_unmeasured(self):
        table = trial_table([trial()], "other_metric")
        self.assertIsNone(average_score(table, "other_metric"))

    def test_each_task_weighted_equally(self):
        table = trial_table([trial("a", seed=1), trial("a", seed=2), trial("a", seed=3), trial("b", score=0.0)], "score")
        self.assertEqual(average_score(table, "score"), 0.5)


class PassKTests(unittest.TestCase):
    def test_known_example_and_brute_force(self):
        table = trial_table([trial("t1", seed=1, score=1.0), trial("t1", seed=2, score=0.0)], "score")
        self.assertEqual(pass_at_k(table, "score", k=1), 0.5)
        self.assertEqual(pass_power_k(table, "score", k=1), 0.5)
        # n == k == 2 with one pass: "at least one of 2 passes" is certain, "both pass" is impossible.
        self.assertEqual(pass_at_k(table, "score", k=2), 1.0)
        self.assertEqual(pass_power_k(table, "score", k=2), 0.0)

    def test_estimators_equal_subset_averages(self):
        scores = [1.0, 0.0, 1.0, 0.0, 1.0, 1.0, 0.0, 1.0]
        table = trial_table([trial("t1", seed=i, score=s) for i, s in enumerate(scores)], "score")
        for k in (1, 2, 3, 5, 8):
            with self.subTest(k=k):
                self.assertAlmostEqual(pass_at_k(table, "score", k=k), brute_force(table, k))
                self.assertAlmostEqual(pass_power_k(table, "score", k=k), brute_force(table, k, want_all_pass=True))

    def test_hand_computed_values(self):
        table = trial_table([trial("t1", seed=i, score=s) for i, s in enumerate([1, 1, 1, 0])], "score")
        self.assertAlmostEqual(pass_power_k(table, "score", k=2), math.comb(3, 2) / math.comb(4, 2))
        self.assertAlmostEqual(pass_at_k(table, "score", k=2), 1 - math.comb(1, 2) / math.comb(4, 2))
        self.assertAlmostEqual(pass_power_k(table, "score", k=4), 0.0)

    def test_fewer_trials_than_k_is_not_estimable(self):
        table = trial_table([trial("t1", score=1.0)], "score")
        self.assertIsNone(pass_at_k(table, "score", k=2))
        self.assertIsNone(pass_power_k(table, "score", k=2))
        mixed = trial_table([trial("t1", score=1.0), trial("t2", score=1.0), trial("t2", seed=2, score=1.0)], "score")
        # t1 is dropped, not counted as a failure.
        self.assertEqual(pass_at_k(mixed, "score", k=2), 1.0)

    def test_threshold_and_bad_k(self):
        table = trial_table([trial("t1", score=0.6)], "score")
        self.assertEqual(pass_at_k(table, "score", k=1, threshold=0.5), 1.0)
        self.assertEqual(pass_at_k(table, "score", k=1, threshold=0.9), 0.0)
        for bad in (0, -1, 1.5, True):
            with self.assertRaises(ContractError):
                pass_at_k(table, "score", k=bad)


class ConsistencyTests(unittest.TestCase):
    def test_fraction_of_identical_tasks(self):
        table = trial_table([trial("a", seed=1, score=1.0), trial("a", seed=2, score=1.0),
                             trial("b", seed=1, score=0.0), trial("b", seed=2, score=1.0),
                             trial("c", seed=1, score=0.5)], "score")
        # Single-trial task "c" is excluded from the denominator.
        self.assertEqual(consistency(table, "score"), 0.5)

    def test_single_trial_everywhere_is_none(self):
        table = trial_table([trial("a", score=1.0), trial("b", score=0.0)], "score")
        self.assertIsNone(consistency(table, "score"))

    def test_exact_float_equality(self):
        table = trial_table([trial("a", seed=1, score=0.1 + 0.2), trial("a", seed=2, score=0.3)], "score")
        self.assertEqual(consistency(table, "score"), 0.0)
        self.assertEqual(table["a"][0].score("score") == table["a"][1].score("score"), False)


class SilentErrorTests(unittest.TestCase):
    @staticmethod
    def output(**answer):
        value = {"abstained": False, "answer": None}
        value.update(answer)
        return value

    def test_confidently_wrong_only(self):
        table = trial_table([
            trial("a", seed=1, score=0.0, output=self.output(answer={"value": 42})),
            trial("a", seed=2, score=0.0, output=self.output(abstained=True)),
            trial("b", seed=1, score=0.0, output=self.output(answer={"value": None})),
            trial("b", seed=2, score=1.0, output=self.output(answer={"value": 42})),
        ], "score")
        self.assertEqual(silent_error_rate(table), 0.25)

    def test_missing_abstained_key_counts_as_claim(self):
        table = trial_table([trial("a", score=0.0, output={"answer": {"value": 1}})], "score")
        self.assertEqual(silent_error_rate(table), 1.0)

    def test_unknown_when_outputs_lack_answer_fields_or_metric_differs(self):
        table = trial_table([trial("a", score=0.0, output={})], "score")
        self.assertIsNone(silent_error_rate(table))
        self.assertIsNone(silent_error_rate(trial_table([trial()], "score"), metric="accuracy"))
        self.assertIsNone(silent_error_rate(trial_table([trial(score=None)], "score")))


class SummarizeTests(unittest.TestCase):
    @staticmethod
    def measured(prompt=10, completion=5, total=15):
        return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total}

    def test_shape_and_values(self):
        trials = [trial("t1", seed=1, score=1.0, tokens=self.measured(), wall_s=2.0),
                  trial("t1", seed=2, score=1.0, tokens=self.measured(), wall_s=3.0),
                  trial("t2", seed=1, score=0.0, tokens=self.measured(), wall_s=1.0),
                  trial("t2", seed=2, score=0.0, infra_failed=True, cleanup_verified=False)]
        summary = summarize(trials, "score", k=1)
        self.assertEqual(summary["candidate"], "c1")
        self.assertEqual(summary["split"], "val")
        self.assertEqual(summary["metric"], "score")
        self.assertEqual((summary["n_tasks"], summary["n_complete_tasks"]), (2, 1))
        self.assertEqual(summary["average"], 0.5)
        self.assertEqual(summary["pass_at_k"], 0.5)
        self.assertEqual(summary["pass_power_k"], 0.5)
        self.assertEqual(summary["consistency"], 1.0)
        self.assertEqual(summary["infra_failed"], 1)
        self.assertEqual(summary["cleanup_unverified"], 1)
        # Read from prompt_tokens / completion_tokens / total_tokens, reported as prompt / completion / total.
        self.assertEqual(summary["tokens"], {"prompt": 30.0, "completion": 15.0, "total": 45.0})
        self.assertEqual(summary["wall_s_total"], 6.0)
        self.assertIsNone(summary["checks"])
        self.assertIsNone(summary["answer_consistency"])
        self.assertEqual(summary["per_task"]["t1"], {"mean": 1.0, "trials": 2, "all_pass": True})
        self.assertEqual(summary["per_task"]["t2"], {"mean": 0.0, "trials": 1, "all_pass": False})
        for key in ("candidate", "split", "metric", "n_tasks", "n_complete_tasks", "average", "pass_at_k", "pass_power_k",
                    "consistency", "infra_failed", "cleanup_unverified", "tokens", "wall_s_total", "per_task", "checks"):
            self.assertIn(key, summary)

    def test_partial_totals_are_none_not_understated(self):
        trials = [trial("t1", seed=1, tokens=self.measured(1, 1, 2), wall_s=1.0),
                  trial("t1", seed=2, tokens=dict(UNMEASURED_TOKENS), wall_s=None)]
        summary = summarize(trials, "score")
        # One trial's tokens are known; the sum is still not reported as 2.
        self.assertEqual(summary["tokens"], {"prompt": None, "completion": None, "total": None})
        self.assertIsNone(summary["wall_s_total"])

    def test_runner_shaped_tokens(self):
        # Exactly what runner.rollout writes when the gateway omitted total_tokens and when nothing was measured.
        derived = {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": None}
        summary = summarize([trial("t1", seed=1, tokens=derived), trial("t1", seed=2, tokens=dict(UNMEASURED_TOKENS)),
                             trial("t2", seed=1, tokens=derived)], "score")
        self.assertEqual(summary["tokens"], {"prompt": None, "completion": None, "total": None})
        both = summarize([trial("t1", seed=1, tokens=derived), trial("t2", seed=1, tokens=derived)], "score")
        self.assertEqual(both["tokens"], {"prompt": 14.0, "completion": 6.0, "total": 20.0})

    def test_total_tokens_when_measured_wins_over_derived(self):
        odd = {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 11}  # e.g. cached tokens counted by the gateway
        summary = summarize([trial("t1", tokens=odd)], "score")
        self.assertEqual(summary["tokens"]["total"], 11.0)

    def test_invalid_token_values_are_unmeasured_per_component(self):
        # A bad value makes that component unmeasured; independently measured components are still reported.
        for bad in (-1, True, float("nan"), float("inf")):
            with self.subTest(prompt_tokens=bad):
                tokens = {"prompt_tokens": bad, "completion_tokens": 3, "total_tokens": 2}
                self.assertEqual(summarize([trial("t1", tokens=tokens)], "score")["tokens"],
                                 {"prompt": None, "completion": 3.0, "total": 2.0})
        self.assertEqual(summarize([trial("t1", tokens={"prompt_tokens": 1, "completion_tokens": -2, "total_tokens": None})],
                                   "score")["tokens"], {"prompt": 1.0, "completion": None, "total": None})

    def test_legacy_key_names_are_not_read(self):
        # A stale producer writing the old keys must show up as unmeasured, never as a plausible total.
        tokens = {"prompt": 10, "completion": 5, "total": 15}
        self.assertEqual(summarize([trial("t1", tokens=tokens)], "score")["tokens"],
                         {"prompt": None, "completion": None, "total": None})

    def test_fractional_counts_are_accepted(self):
        # The runner writes ints; a finite non-negative float is still a measured number.
        tokens = {"prompt_tokens": 4.5, "completion_tokens": 3, "total_tokens": 7.5}
        self.assertEqual(summarize([trial("t1", tokens=tokens)], "score")["tokens"],
                         {"prompt": 4.5, "completion": 3.0, "total": 7.5})

    def test_checks_in_summary(self):
        trials = [checked(trial("t1", seed=1), kpi_range="passed", time_window_coverage="unknown"),
                  checked(trial("t1", seed=2), kpi_range="failed"),
                  checked(trial("t2", seed=1), kpi_range=["passed", "unknown"]),
                  checked(trial("t2", seed=2, infra_failed=True), kpi_range="failed")]
        summary = summarize(trials, "score")
        self.assertEqual(summary["checks"], {"kpi_range": {"passed": 2, "failed": 1, "unknown": 1},
                                             "time_window_coverage": {"passed": 0, "failed": 0, "unknown": 1}})
        self.assertIsNone(summarize([trial("t1"), trial("t2")], "score")["checks"])

    def test_accepts_a_prebuilt_table(self):
        table = trial_table([trial("t1", score=None)], "score")
        summary = summarize(table, "score", k=2)
        self.assertIsNone(summary["average"])
        self.assertIsNone(summary["pass_at_k"])
        self.assertEqual(summary["per_task"]["t1"], {"mean": None, "trials": 1, "all_pass": None})


class CheckSummaryTests(unittest.TestCase):
    def test_counts_per_name_and_status(self):
        trials = [checked(trial("t1", seed=1), kpi_range="passed", no_truncation="unknown"),
                  checked(trial("t1", seed=2), kpi_range="failed", no_truncation="passed"),
                  checked(trial("t2", seed=1), kpi_range="passed")]
        self.assertEqual(check_summary(trials), {"kpi_range": {"passed": 2, "failed": 1, "unknown": 0},
                                                "no_truncation": {"passed": 1, "failed": 0, "unknown": 1}})

    def test_unknown_never_lands_in_passed(self):
        # Every way a check can be "not passed": the explicit status, an unrecognised status, a missing detail.
        trials = [checked(trial("t1", seed=1), a="unknown"), checked(trial("t1", seed=2), a="UNKNOWN"),
                  checked(trial("t1", seed=3), a="untermined"), checked(trial("t1", seed=4), a="")]
        trials[3] = trials[3].replace(meta={"checks": [{"name": "a", "status": "unknown"}]})
        summary = check_summary(trials)
        self.assertEqual(summary["a"], {"passed": 0, "failed": 0, "unknown": 4})
        self.assertEqual(sum(entry["passed"] for entry in summary.values()), 0)

    def test_none_when_no_trial_has_checks(self):
        self.assertIsNone(check_summary([trial("t1"), trial("t2")]))
        self.assertIsNone(check_summary([trial("t1", meta={"checks": []}), trial("t2", meta={"checks": None})]))
        self.assertIsNone(check_summary([trial("t1", infra_failed=True, meta={"checks": [{"name": "a", "status": "failed"}]})]))

    def test_infra_failed_trials_are_excluded(self):
        trials = [checked(trial("t1", seed=1), a="passed"),
                  checked(trial("t1", seed=2, infra_failed=True), a="failed")]
        self.assertEqual(check_summary(trials), {"a": {"passed": 1, "failed": 0, "unknown": 0}})

    def test_malformed_entries_refused(self):
        for bad in ([{"status": "passed"}], [{"name": "", "status": "passed"}], [{"name": "a"}],
                    [{"name": "a", "status": 1}], ["passed"], [[]], [{"name": "a", "status": "passed"}, "x"]):
            with self.subTest(checks=bad):
                with self.assertRaises(ContractError):
                    check_summary([trial("t1", meta={"checks": bad})])
        # Anything that is not a list at all means "checks were not run", which is absent, not malformed.
        self.assertIsNone(check_summary([trial("t1", meta={"checks": "kpi_range"})]))

    def test_mixed_candidates_refused(self):
        with self.assertRaises(ContractError):
            check_summary([checked(trial("t1")), checked(trial("t2", candidate="c2"), a="passed")])


def says(value, unit=None, kind="count", **changes):
    return {"answer": {"value": value, "unit": unit, "kind": kind}, "abstained": False, **changes}


class AnswerConsistencyTests(unittest.TestCase):
    def test_same_wrong_answer_is_consistent_but_fails_pass_k(self):
        # Three different wrong numbers: not answer-consistent, although every score is identical (0).
        varying = trial_table([trial("t1", seed=i, score=0.0, output=says(40 + i)) for i in range(3)], "score")
        self.assertEqual(answer_consistency(varying), 0.0)
        self.assertEqual(consistency(varying, "score"), 1.0)  # score-level consistency cannot see the difference
        # The same wrong number three times: answer-consistent, yet pass^3 is 0.
        same = trial_table([trial("t1", seed=i, score=0.0, output=says(42)) for i in range(3)], "score")
        self.assertEqual(answer_consistency(same), 1.0)
        self.assertEqual(pass_power_k(same, "score", k=3), 0.0)

    def test_pass_once_fail_twice_is_neither(self):
        table = trial_table([trial("t1", seed=1, score=1.0, output=says(7)), trial("t1", seed=2, score=0.0, output=says(8)),
                             trial("t1", seed=3, score=0.0, output=says(9))], "score")
        self.assertEqual(answer_consistency(table), 0.0)
        self.assertEqual(pass_power_k(table, "score", k=3), 0.0)

    def test_fraction_and_what_counts_as_an_answer(self):
        trials = [trial("a", seed=1, output=says(1)), trial("a", seed=2, output=says(1)),                      # same
                  trial("b", seed=1, output=says(1, unit="条")), trial("b", seed=2, output=says(1, unit="次")),  # unit differs
                  trial("c", seed=1, output=says(1)), trial("c", seed=2, output={"abstained": True}),           # answered vs abstained
                  trial("d", seed=1, output={"abstained": True}), trial("d", seed=2, output={}),                # no answer at all: skipped
                  trial("e", seed=1, output=says(5))]                                                          # single trial: skipped
        self.assertEqual(answer_consistency(trials), 1 / 3)  # a, b, c are eligible; only a is consistent

    def test_irrelevant_fields_do_not_matter_and_key_order_does_not(self):
        trials = [trial("a", seed=1, output=says(3, kind="rate", unit="%", sql="SELECT 1", rows=[[1]])),
                  trial("a", seed=2, output={"abstained": False, "answer": {"kind": "rate", "unit": "%", "value": 3}})]
        self.assertEqual(answer_consistency(trials), 1.0)

    def test_none_when_not_estimable(self):
        self.assertIsNone(answer_consistency([trial("a", score=1.0), trial("b", score=0.0)]))
        self.assertIsNone(answer_consistency([trial("a", seed=1, output={}), trial("a", seed=2, output={})]))
        self.assertIsNone(answer_consistency([trial("a", seed=1, infra_failed=True, output=says(1)),
                                              trial("a", seed=2, infra_failed=True, output=says(1))]))

    def test_summary_reports_both_consistencies(self):
        trials = [trial("a", seed=1, score=0.0, output=says(42)), trial("a", seed=2, score=0.0, output=says(42)),
                  trial("b", seed=1, score=0.0, output=says(1)), trial("b", seed=2, score=0.0, output=says(2))]
        summary = summarize(trials, "score")
        self.assertEqual((summary["consistency"], summary["answer_consistency"]), (1.0, 0.5))


if __name__ == "__main__":
    unittest.main()
