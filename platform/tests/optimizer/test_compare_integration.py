"""The loop driven by the REAL `rsi_harness.eval.stats.compare`, with a fake rollout_fn.

This is the one place the optimizer suite depends on `rsi_harness.eval`. It pins the calling
convention (keyword `alpha` and `k`; `delta`, `p`, `significant`, `paired_complete` in the result)
and shows continuous scores and k > 1 going through it. The resample count is cut to keep it
fast; nothing here is a measurement.
"""
from __future__ import annotations

import unittest

from rsi_harness.core.io import digest
from rsi_harness.eval.stats import compare as real_compare
from rsi_harness.optimizer import EvolutionLoop, ScriptedProposer

from .fakes import baseline_files, bundle_files, make_rollout, make_tasks, write_quality
from .test_loop import LoopCase, policy

N_RESAMPLES = 200
P_FLOOR = 2 / (N_RESAMPLES + 1)  # the smallest two-sided p paired_bootstrap can return for this resample count


def fast_compare(trials_a, trials_b, metric, alpha=0.05, n_resamples=2000, seed=0, k=1):
    return real_compare(trials_a, trials_b, metric, alpha=alpha, n_resamples=N_RESAMPLES, seed=seed, k=k)


def spying(compare):
    calls = []

    def spy(trials_a, trials_b, metric, **kwargs):
        calls.append((metric, kwargs["alpha"], kwargs["k"]))
        return compare(trials_a, trials_b, metric, **kwargs)

    spy.calls = calls
    return spy


class RealCompareTests(LoopCase):
    def build(self, script, **policy_fields):
        compare = spying(fast_compare)
        loop = EvolutionLoop(policy(**policy_fields), self.bundle, self.archive, ScriptedProposer(script), make_rollout(), compare,
                             files=baseline_files())
        return loop, compare

    def test_a_real_improvement_on_continuous_scores_is_accepted(self):
        train, val = make_tasks("tr", "train", 40), make_tasks("va", "val", 60)
        loop, compare = self.build([write_quality(0.8), write_quality(0.9)])
        report = loop.run(2, train_tasks=train, val_tasks=val)
        first, second = [child for generation in report["generations"] for child in generation["children"]]
        self.assertEqual(("accepted", "accepted"), (first["status"], second["status"]), [child["reason"] for child in (first, second)])
        self.assertAlmostEqual(0.3, first["delta"], places=9)
        self.assertAlmostEqual(P_FLOOR, first["p"], places=12, msg="this p is the real bootstrap's floor, not the fake compare's 0.001")
        self.assertEqual([("score", 0.05, 1), ("score", 0.025, 1)], compare.calls, "keyword alpha and k; decision n is tested at alpha / n")
        self.assertEqual((1, 0.05), (first["n_decisions"], first["alpha_corrected"]))
        self.assertEqual((2, 0.025), (second["n_decisions"], second["alpha_corrected"]))
        self.assertEqual(second["digest"], report["winner"]["digest"])

    def test_a_cosmetic_change_is_not_significant(self):
        train, val = make_tasks("tr", "train", 40), make_tasks("va", "val", 60)
        cosmetic = [{"op": "write", "path": "agent/skills/nlq.md", "content": "# skill\nquality=0.5\n# cosmetic tweak\n"}]
        loop, _ = self.build([cosmetic])
        report = loop.run(1, train_tasks=train, val_tasks=val)
        [child] = [child for generation in report["generations"] for child in generation["children"]]
        self.assertEqual(("rejected", "not_significant"), (child["status"], child["reason"]))
        self.assertEqual((0.0, 1.0), (child["delta"], child["p"]), "identical per-task scores give delta 0 and p 1")
        self.assertEqual(digest(bundle_files()), report["winner"]["digest"])
        self.assertFalse(report["summary"]["improved"])

    def test_k_greater_than_one_goes_through_compare(self):
        train, val = make_tasks("tr", "train", 40), make_tasks("va", "val", 20)
        loop, compare = self.build([write_quality(0.8)], trials=2)
        report = loop.run(1, train_tasks=train, val_tasks=val)
        [child] = [child for generation in report["generations"] for child in generation["children"]]
        self.assertEqual(("accepted", ("score", 0.05, 2)), (child["status"], compare.calls[0]))
        self.assertAlmostEqual(0.3, child["delta"], places=9)
        self.assertEqual(2 * (8 + 8 + 20 + 20), report["budget_used"]["rollouts"], "two trials per task on every batch")


if __name__ == "__main__":
    unittest.main()
