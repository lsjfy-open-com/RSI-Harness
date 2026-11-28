from __future__ import annotations

import random
import unittest

from rsi_harness.core import ContractError
from rsi_harness.curriculum import FailureBandit


def run(bandit, tags, reward_for, steps, seed=0):
    luck = random.Random(seed)
    for _ in range(steps):
        tag = bandit.select(tags)
        bandit.update(tag, reward_for(tag, luck))
    return {arm["tag"]: arm["pulls"] for arm in bandit.arms()}


class FailureBanditTests(unittest.TestCase):
    def test_converges_to_the_better_arm(self):
        bandit = FailureBandit(c=0.5, rng=random.Random(1))
        pulls = run(bandit, ["a", "b"], lambda tag, luck: (0.8 if luck.random() < 0.8 else 0.0) if tag == "a" else 0.2, 200)
        self.assertGreater(pulls["a"], 200 * 0.7, pulls)
        self.assertGreater(bandit.arms()[0]["mean_reward"], 0.5)

    def test_new_arm_is_explored_before_exploited_arms(self):
        bandit = FailureBandit(c=0.2, rng=random.Random(1))
        run(bandit, ["a"], lambda tag, luck: 1.0, 30)
        self.assertEqual("new-tag", bandit.select(["a", "new-tag"]))
        bandit.update("new-tag", 0.0)
        self.assertEqual(["a", "new-tag"], [arm["tag"] for arm in bandit.arms()])
        self.assertEqual("a", bandit.select(["a", "new-tag"]))
        self.assertEqual(1, [arm for arm in bandit.arms() if arm["tag"] == "new-tag"][0]["pulls"])

    def test_stale_arm_decays_when_its_reward_changes(self):
        bandit = FailureBandit(c=0.2, rng=random.Random(2))
        good = {"a": 1.0, "b": 0.0}
        run(bandit, ["a", "b"], lambda tag, luck: good[tag], 40)
        before = {arm["tag"]: arm["pulls"] for arm in bandit.arms()}
        self.assertGreater(before["a"], before["b"])
        good.update({"a": 0.0, "b": 1.0})  # the world changes: a stops paying off
        run(bandit, ["a", "b"], lambda tag, luck: good[tag], 120)
        after = {arm["tag"]: arm["pulls"] for arm in bandit.arms()}
        self.assertGreater(after["b"] - before["b"], after["a"] - before["a"], after)
        means = {arm["tag"]: arm["mean_reward"] for arm in bandit.arms()}
        self.assertGreater(means["b"], means["a"])

    def test_pull_counts_and_rewards_decay_with_gamma(self):
        bandit = FailureBandit(gamma=0.5, c=1.0, rng=random.Random(3), window=4)
        bandit.update("a", 1.0)
        self.assertAlmostEqual(1.0, bandit.arms()[0]["discounted_pulls"])
        bandit.update("b", 0.0)
        self.assertAlmostEqual(0.5, [arm for arm in bandit.arms() if arm["tag"] == "a"][0]["discounted_pulls"])
        for _ in range(10):
            bandit.update("b", 0.0)
        arm = [arm for arm in bandit.arms() if arm["tag"] == "b"][0]
        self.assertEqual(4, len(arm["recent_rewards"]), "only the last `window` rewards are kept")
        self.assertLess(arm["discounted_pulls"], 2.0)

    def test_invalid_inputs_are_refused_and_state_round_trips(self):
        for kwargs in ({"gamma": 0}, {"gamma": 1.5}, {"c": -1}, {"window": 0}, {"unseen_bonus": float("inf")}):
            with self.assertRaises(ContractError, msg=str(kwargs)):
                FailureBandit(**kwargs)
        bandit = FailureBandit(rng=random.Random(4))
        with self.assertRaises(ContractError):
            bandit.select([])
        with self.assertRaises(ContractError):
            bandit.update("a", None)
        with self.assertRaises(ContractError):
            bandit.update("a", float("nan"))
        run(bandit, ["a", "b"], lambda tag, luck: 0.1 if tag == "a" else 0.0, 20)
        restored = FailureBandit.from_dict(bandit.to_dict(), rng=random.Random(4))
        self.assertEqual(bandit.arms(), restored.arms())
        with self.assertRaises(ContractError):
            FailureBandit.from_dict([])


if __name__ == "__main__":
    unittest.main()
