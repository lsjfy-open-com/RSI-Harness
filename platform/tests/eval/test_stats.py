from __future__ import annotations
import math
import unittest

from rsi_harness.core import ContractError, EvidenceError
from rsi_harness.eval.metrics import summarize, trial_table
from rsi_harness.eval.stats import (compare, mcnemar_exact, min_detectable_effect, paired_bootstrap, repeat_variance,
                                   required_tasks)
from . import ENV, MODEL, trial

N = 20


def side(candidate, per_task, **changes):
    return [trial("t%02d" % index, candidate=candidate, score=score, seed=index, rollout_id="%s-%d" % (candidate, index), **changes)
            for index, score in enumerate(per_task)]


BASELINE = [1.0] * 8 + [0.0] * 12
IMPROVED = [1.0] * 16 + [0.0] * 4
REGRESSED = [1.0] * 3 + [0.0] * 17


class CompareRefusalTests(unittest.TestCase):
    def test_mismatched_env_refused(self):
        b = side("c2", IMPROVED)
        b[3] = b[3].replace(env=dict(ENV, template="b" * 64))
        with self.assertRaises(EvidenceError):
            compare(side("c1", BASELINE), b, "score")

    def test_mismatched_model_refused(self):
        b = side("c2", IMPROVED, model=dict(MODEL, fingerprint="e" * 64))
        with self.assertRaises(EvidenceError):
            compare(side("c1", BASELINE), b, "score")

    def test_mismatch_within_one_side_refused(self):
        a = side("c1", BASELINE)
        a[0] = a[0].replace(model={"name": "other"})
        with self.assertRaises(EvidenceError):
            compare(a, side("c2", IMPROVED), "score")

    def test_task_sets_differ_refused(self):
        with self.assertRaises(EvidenceError):
            compare(side("c1", BASELINE), side("c2", IMPROVED[:-1]), "score")
        extra = side("c2", IMPROVED) + [trial("zz", candidate="c2", score=1.0)]
        with self.assertRaises(EvidenceError):
            compare(side("c1", BASELINE), extra, "score")

    def test_splits_differ_refused(self):
        with self.assertRaises(EvidenceError):
            compare(side("c1", BASELINE), side("c2", IMPROVED, split="train"), "score")

    def test_infra_failure_on_either_side_refused(self):
        a = side("c1", BASELINE)
        a[5] = a[5].replace(infra_failed=True)
        with self.assertRaises(EvidenceError):
            compare(a, side("c2", IMPROVED), "score")
        b = side("c2", IMPROVED)
        b[5] = b[5].replace(infra_failed=True)
        with self.assertRaises(EvidenceError):
            compare(side("c1", BASELINE), b, "score")

    def test_empty_or_unmeasured_side_refused(self):
        with self.assertRaises(EvidenceError):
            compare([], side("c2", IMPROVED), "score")
        with self.assertRaises(EvidenceError):
            compare(side("c1", BASELINE), [], "score")
        only_failed = [trial("t%02d" % i, candidate="c2", score=1.0, infra_failed=True) for i in range(N)]
        with self.assertRaises(EvidenceError):
            compare(side("c1", BASELINE), only_failed, "score")
        with self.assertRaises(EvidenceError):
            compare(side("c1", BASELINE), side("c2", IMPROVED), "not_a_metric")
        with self.assertRaises(EvidenceError):
            compare(side("c1", BASELINE), side("c2", IMPROVED, scores={"score": None}), "score")

    def test_dataset_digest_mismatch_refused(self):
        a = side("c1", BASELINE, meta={"dataset_digest": "d1"})
        b = side("c2", IMPROVED, meta={"dataset_digest": "d2"})
        with self.assertRaises(EvidenceError):
            compare(a, b, "score")
        self.assertTrue(compare(a, side("c2", IMPROVED, meta={"dataset_digest": "d1"}), "score")["significant"])

    def test_dataset_digest_mixed_recording_refused(self):
        """Integrator ruling: some trials with meta.dataset_digest and others without is inconsistent evidence."""
        # Within one side.
        a = [t.replace(meta={"dataset_digest": "d1"}) if index < 10 else t for index, t in enumerate(side("c1", BASELINE))]
        b = side("c2", IMPROVED, meta={"dataset_digest": "d1"})
        with self.assertRaisesRegex(EvidenceError, "others do not"):
            compare(a, b, "score")
        # Across sides: one candidate recorded, the other not.
        with self.assertRaisesRegex(EvidenceError, "others do not"):
            compare(side("c1", BASELINE, meta={"dataset_digest": "d1"}), side("c2", IMPROVED), "score")
        with self.assertRaisesRegex(EvidenceError, "others do not"):
            compare(side("c1", BASELINE), side("c2", IMPROVED, meta={"dataset_digest": "d1"}), "score")
        # A single trial missing on one side is enough.
        b = side("c2", IMPROVED, meta={"dataset_digest": "d1"})
        b[7] = b[7].replace(meta={})
        with self.assertRaises(EvidenceError):
            compare(side("c1", BASELINE, meta={"dataset_digest": "d1"}), b, "score")

    def test_dataset_digest_all_absent_is_allowed(self):
        result = compare(side("c1", BASELINE), side("c2", IMPROVED), "score")
        self.assertTrue(result["significant"])
        # An explicit None is "not recorded", same as an absent key.
        result = compare(side("c1", BASELINE, meta={"dataset_digest": None}), side("c2", IMPROVED, meta={}), "score")
        self.assertTrue(result["significant"])

    def test_non_string_dataset_digest_refused(self):
        with self.assertRaises(EvidenceError):
            compare(side("c1", BASELINE, meta={"dataset_digest": 1}), side("c2", IMPROVED, meta={"dataset_digest": 1}), "score")

    def test_mixed_candidates_inside_a_side_refused(self):
        mixed = side("c1", BASELINE) + [trial("x", candidate="c3", score=1.0)]
        with self.assertRaises(ContractError):
            compare(mixed, side("c2", IMPROVED), "score")


class CompareTests(unittest.TestCase):
    def test_identical_inputs_give_zero_delta_and_are_not_significant(self):
        a = side("c1", BASELINE)
        result = compare(a, a, "score")
        self.assertEqual(result["delta"], 0.0)
        self.assertEqual((result["ci_low"], result["ci_high"]), (0.0, 0.0))
        self.assertEqual(result["p"], 1.0)
        self.assertFalse(result["significant"])
        self.assertTrue(result["paired_complete"])
        self.assertEqual(result["n_tasks"], N)
        self.assertEqual(result["mcnemar"], {"p": 1.0, "b": 0, "c": 0})

    def test_clear_improvement_is_significant(self):
        result = compare(side("c1", BASELINE), side("c2", IMPROVED), "score")
        self.assertAlmostEqual(result["delta"], 8 / N)
        self.assertGreater(result["ci_low"], 0.0)
        self.assertLess(result["p"], 0.05)
        self.assertTrue(result["significant"])
        self.assertTrue(result["paired_complete"])
        self.assertEqual(result["candidate_a"], "c1")
        self.assertEqual(result["candidate_b"], "c2")
        # b = a passes where b fails, c = the reverse.
        self.assertEqual(result["mcnemar"], {"p": 2 * math.comb(8, 0) / 2 ** 8, "b": 0, "c": 8})
        self.assertEqual(result["pass_at_k_a"], 0.4)
        self.assertEqual(result["pass_at_k_b"], 0.8)

    def test_regression_has_negative_delta(self):
        result = compare(side("c1", BASELINE), side("c2", REGRESSED), "score")
        self.assertLess(result["delta"], 0.0)
        self.assertLess(result["p"], 0.05)

    @staticmethod
    def swapped(up, down):
        """Candidate b passes `up` tasks the baseline fails and fails `down` tasks the baseline passes."""
        other = list(BASELINE)
        for index in [i for i, s in enumerate(BASELINE) if s == 0][:up]:
            other[index] = 1.0
        for index in [i for i, s in enumerate(BASELINE) if s == 1][:down]:
            other[index] = 0.0
        return other

    def test_noise_is_not_significant(self):
        balanced = compare(side("c1", BASELINE), side("c2", self.swapped(4, 4)), "score")
        self.assertEqual((balanced["delta"], balanced["p"], balanced["significant"]), (0.0, 1.0, False))
        mixed = compare(side("c1", BASELINE), side("c2", self.swapped(5, 2)), "score")
        self.assertAlmostEqual(mixed["delta"], 3 / N)
        self.assertGreater(mixed["p"], 0.05)
        self.assertFalse(mixed["significant"])
        # Even five net gains with one loss among 20 tasks does not clear alpha: this is the power problem MDE warns about.
        nearly_clean = compare(side("c1", BASELINE), side("c2", self.swapped(5, 1)), "score")
        self.assertGreater(nearly_clean["p"], 0.05)

    def test_unpaired_tasks_are_flagged(self):
        a = side("c1", BASELINE)
        b = side("c2", IMPROVED)
        b[0] = b[0].replace(scores={"score": None})
        result = compare(a, b, "score")
        self.assertFalse(result["paired_complete"])
        self.assertEqual(result["n_paired_tasks"], N - 1)
        self.assertEqual(result["n_tasks"], N)

    def test_unequal_trial_counts_are_flagged(self):
        b = side("c2", IMPROVED) + [trial("t00", candidate="c2", score=1.0, rollout_id="extra")]
        self.assertFalse(compare(side("c1", BASELINE), b, "score")["paired_complete"])
        with self.assertRaises(EvidenceError):
            compare(side("c1", BASELINE), side("c2", IMPROVED), "score", k=2)

    def test_significance_is_computed_on_which_side_is_b(self):
        forward = compare(side("c1", BASELINE), side("c2", IMPROVED), "score")
        backward = compare(side("c2", IMPROVED), side("c1", BASELINE), "score")
        self.assertEqual(forward["delta"], -backward["delta"])

    def test_same_candidate_different_seeds_is_allowed(self):
        a = side("c1", BASELINE)
        b = [t.replace(rollout_id="again-" + t.rollout_id) for t in a]
        result = compare(a, b, "score")
        self.assertEqual(result["delta"], 0.0)
        self.assertFalse(result["significant"])


class RunnerScoreTests(unittest.TestCase):
    """The runner always writes `latency`, but `cost` only when a price is configured. eval must not assume otherwise."""

    @staticmethod
    def with_runner_scores(candidate, passes, cost):
        trials = []
        for index, passed in enumerate(passes):
            scores = {"score": passed, "latency": 1.0 + 0.1 * index}
            if cost is not None:
                scores["cost"] = cost
            trials.append(trial("t%02d" % index, candidate=candidate, score=passed, seed=index,
                                rollout_id="%s-%d" % (candidate, index), scores=scores))
        return trials

    def test_metric_absent_on_a_whole_side_refuses(self):
        a = self.with_runner_scores("c1", BASELINE, cost=0.01)
        b = self.with_runner_scores("c2", IMPROVED, cost=None)
        with self.assertRaisesRegex(EvidenceError, "no task is measurable on metric cost"):
            compare(a, b, "cost")
        with self.assertRaises(EvidenceError):
            compare(b, b, "cost")
        # The same trials compare fine on the metrics that are measured.
        self.assertTrue(compare(a, b, "score")["significant"])
        self.assertTrue(compare(a, b, "latency")["paired_complete"])

    def test_metric_unmeasured_on_some_tasks_is_flagged_not_refused(self):
        a = self.with_runner_scores("c1", BASELINE, cost=0.01)
        b = self.with_runner_scores("c2", IMPROVED, cost=0.02)
        for index in range(5):
            b[index] = b[index].replace(scores=dict(b[index].scores, cost=None))
        result = compare(a, b, "cost")
        self.assertFalse(result["paired_complete"])
        self.assertEqual(result["n_paired_tasks"], N - 5)
        self.assertEqual(result["n_tasks"], N)
        self.assertAlmostEqual(result["delta"], 0.01)
        self.assertIsNone(result["mcnemar"])  # cost is not a pass/fail metric

    def test_unmeasured_metric_summaries_are_none(self):
        b = self.with_runner_scores("c2", IMPROVED, cost=None)
        summary = summarize(b, "cost")
        self.assertIsNone(summary["average"])
        self.assertIsNone(summary["pass_at_k"])
        self.assertEqual(summary["per_task"]["t00"], {"mean": None, "trials": 1, "all_pass": None})
        self.assertAlmostEqual(summarize(b, "latency")["average"], 1.0 + 0.1 * (N - 1) / 2)


class BootstrapTests(unittest.TestCase):
    def test_deterministic_given_seed(self):
        deltas = [1.0] * 3 + [0.0] * 3 + [-1.0]
        first = paired_bootstrap(deltas)
        self.assertEqual(first, paired_bootstrap(deltas))
        self.assertEqual(first["mean"], 2 / 7)
        self.assertLessEqual(first["ci_low"], first["mean"])
        self.assertGreaterEqual(first["ci_high"], first["mean"])
        self.assertTrue(0.0 <= first["p_two_sided"] <= 1.0)
        self.assertGreaterEqual(first["p_two_sided"], 2 / 2001)

    def test_all_zero_deltas(self):
        result = paired_bootstrap([0.0] * 5)
        self.assertEqual((result["mean"], result["ci_low"], result["ci_high"], result["p_two_sided"]), (0.0, 0.0, 0.0, 1.0))

    def test_bad_input_refused(self):
        for bad in ([], [float("nan")], [None], [1, "a"]):
            with self.assertRaises(ContractError):
                paired_bootstrap(bad)
        with self.assertRaises(ContractError):
            paired_bootstrap([1.0], n_resamples=0)
        with self.assertRaises(ContractError):
            paired_bootstrap([1.0], alpha=0.0)


class McNemarTests(unittest.TestCase):
    def test_exact_values(self):
        self.assertEqual(mcnemar_exact([1, 1, 0, 0, 1], [0, 0, 1, 1, 1]), {"p": 1.0, "b": 2, "c": 2})
        self.assertEqual(mcnemar_exact([1] * 10, [0] * 10), {"p": 2 / 1024, "b": 10, "c": 0})
        self.assertEqual(mcnemar_exact([1] + [0] * 9, [0] + [1] * 9), {"p": 22 / 1024, "b": 1, "c": 9})
        self.assertEqual(mcnemar_exact([0, 0, 1], [0, 0, 1]), {"p": 1.0, "b": 0, "c": 0})

    def test_none_is_not_a_failure(self):
        with self.assertRaises(ContractError):
            mcnemar_exact([1, None], [0, 1])
        with self.assertRaises(ContractError):
            mcnemar_exact([1], [0, 1])
        with self.assertRaises(ContractError):
            mcnemar_exact([0.5], [0])


class RepeatVarianceTests(unittest.TestCase):
    @staticmethod
    def table(patterns):
        trials = [trial("t%d" % index, seed=rep, score=float(value))
                  for index, pattern in enumerate(patterns) for rep, value in enumerate(pattern)]
        return trial_table(trials, "score")

    def test_hand_computed_icc(self):
        # Task means 1, 0, .5, .5: MSB = 2 * 1/6, MSW = 1/4, rho = (1/3 - 1/4) / (1/3 + 1/4) = 1/7.
        result = repeat_variance(self.table([[1, 1], [0, 0], [1, 0], [1, 0]]), "score")
        self.assertAlmostEqual(result["icc"], 1 / 7)
        self.assertAlmostEqual(result["mean_task_var"], 0.25)
        self.assertAlmostEqual(result["design_effect"], 8 / 7)
        self.assertAlmostEqual(result["k_eff"], 1.75)
        self.assertEqual((result["n_tasks"], result["n_tasks_repeated"], result["k_mean"]), (4, 4, 2.0))

    def test_deterministic_candidate_gains_nothing_from_repeats(self):
        result = repeat_variance(self.table([[1, 1, 1], [1, 1, 1], [0, 0, 0], [0, 0, 0]]), "score")
        self.assertAlmostEqual(result["icc"], 1.0)
        self.assertAlmostEqual(result["k_eff"], 1.0)
        self.assertAlmostEqual(result["design_effect"], 3.0)

    def test_negative_icc_is_reported_but_does_not_inflate_k_eff(self):
        result = repeat_variance(self.table([[1, 0], [1, 0], [1, 0]]), "score")
        self.assertLess(result["icc"], 0)
        self.assertEqual((result["design_effect"], result["k_eff"]), (1.0, 2.0))

    def test_not_estimable(self):
        self.assertIsNone(repeat_variance(trial_table([trial("a", score=None)], "score"), "score"))
        single = repeat_variance(trial_table([trial("a", score=1.0), trial("b", score=0.0)], "score"), "score")
        self.assertEqual((single["n_tasks_repeated"], single["k_mean"], single["icc"], single["mean_task_var"]), (0, 1.0, None, None))
        one_task = repeat_variance(self.table([[1, 0]]), "score")
        self.assertIsNotNone(one_task["mean_task_var"])
        self.assertIsNone(one_task["icc"])


class MdeTests(unittest.TestCase):
    def test_monotone_decreasing_in_tasks_and_increasing_in_k_gain(self):
        sizes = [10, 20, 50, 100, 200, 500]
        effects = [min_detectable_effect(n, 0.5) for n in sizes]
        self.assertEqual(effects, sorted(effects, reverse=True))
        self.assertTrue(all(a > b for a, b in zip(effects, effects[1:])))

    def test_hand_computed_formula(self):
        from statistics import NormalDist
        z = NormalDist().inv_cdf(0.975) + NormalDist().inv_cdf(0.8)
        self.assertAlmostEqual(min_detectable_effect(20, 0.5), z * math.sqrt(0.5 / 20))
        self.assertAlmostEqual(min_detectable_effect(20, 0.5, k=4), z * math.sqrt(0.5 / 80))
        self.assertAlmostEqual(min_detectable_effect(20, 0.2), min_detectable_effect(20, 0.8))

    def test_small_samples_have_large_mde(self):
        self.assertGreater(min_detectable_effect(20, 0.5), 0.4)
        self.assertLess(min_detectable_effect(1000, 0.5), 0.1)

    def test_required_tasks_inverts_mde(self):
        for base in (0.2, 0.5, 0.8):
            for effect in (0.05, 0.1, 0.2):
                n = required_tasks(effect, base)
                self.assertLessEqual(min_detectable_effect(n, base), effect)
                self.assertGreater(min_detectable_effect(n - 1, base), effect)

    def test_bad_input_refused(self):
        for bad in ((0, 0.5), (20, 0.0), (20, 1.0), (20, 0.5, 0), (20, 0.5, 1, 1.0), (20, 0.5, 1, 0.05, 1.0),
                    (20, 0.5, 1, 0.05, "two"), ("20", 0.5), (20, 0.5, True)):
            with self.assertRaises(ContractError):
                min_detectable_effect(*bad)
        with self.assertRaises(ContractError):
            required_tasks(0.0, 0.5)
        with self.assertRaises(ContractError):
            required_tasks(0.1, 1.0)
        with self.assertRaises(ContractError):
            required_tasks(1.0, 0.5)


if __name__ == "__main__":
    unittest.main()
