#!/usr/bin/env python3
"""Non-stationary bandit over failure tags, for choosing train minibatches.

Scope: `FailureBandit` maintains one arm per failure tag. Arms are created the
first time a tag is selected or updated, so new failure patterns that appear
mid-run get an arm without restarting. The reward is a learning-progress signal
supplied by the caller (the loop passes the mean train-score improvement of a
generation's screened children on that tag's tasks).

Index (discounted UCB with a bounded reward window), for arm i at global
update count t:
    mean_i = sum_j gamma^(t - t_j) * r_j / sum_j gamma^(t - t_j)   over the most
             recent `window` rewards of arm i
    n_i    = discounted pull count, multiplied by gamma on every update
    index_i = mean_i + c * sqrt(ln(N + 1) / (n_i + 1)),  N = sum of n_i
Old evidence decays twice: rewards are discounted by age and dropped after
`window` updates, and the pull count decays, so an arm that has not been tried
for a while regains its exploration bonus. A tag that has never been pulled is
selected before any tried arm (or receives `unseen_bonus` when given).

`c` is in reward units: it should be about the size of a reward difference
that matters. The loop's reward is a mean score difference, typically well
below 1, so a much smaller `c` than the default is appropriate there.

This formulation is INSPIRED BY the curriculum-as-bandit treatment in
ActiveSaddler (arXiv 2610.00906). It is NOT a reproduction of that paper's
algorithm or results, and its benefit here is unverified.

Limitations: rewards must be finite numbers; `gamma` near 1 needs a longer
`window`; everything is in memory unless the caller checkpoints `to_dict()`.
"""
from __future__ import annotations

from collections import deque
import math
import random

from rsi_harness.core import ContractError

TIE = 1e-12


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and value not in (float("inf"), float("-inf"))


class FailureBandit:
    def __init__(self, gamma: float = 0.9, c: float = 1.0, rng=None, *, window: int = 32, unseen_bonus: float | None = None):
        if not _is_number(gamma) or not 0 < gamma <= 1:
            raise ContractError("gamma must be a number in (0, 1]")
        if not _is_number(c) or c < 0:
            raise ContractError("c must be a non-negative number")
        if isinstance(window, bool) or not isinstance(window, int) or window < 1:
            raise ContractError("window must be a positive integer")
        if unseen_bonus is not None and (not _is_number(unseen_bonus)):
            raise ContractError("unseen_bonus must be a finite number or None")
        self.gamma, self.c, self.window, self.unseen_bonus = float(gamma), float(c), window, unseen_bonus
        self.rng = rng if rng is not None else random.Random()
        self._arms = {}
        self._updates = 0

    def _arm(self, tag: str) -> dict:
        if not isinstance(tag, str) or not tag:
            raise ContractError("failure tags must be non-empty strings")
        if tag not in self._arms:
            self._arms[tag] = {"rewards": deque(maxlen=self.window), "discounted_pulls": 0.0, "pulls": 0}
        return self._arms[tag]

    def _mean(self, arm: dict) -> float | None:
        if not arm["rewards"]:
            return None
        weights = [self.gamma ** (self._updates - stamp) for stamp, _ in arm["rewards"]]
        return math.fsum(w * reward for w, (_, reward) in zip(weights, arm["rewards"])) / math.fsum(weights)

    def _index(self, arm: dict, total: float) -> float:
        if arm["pulls"] == 0:
            return math.inf if self.unseen_bonus is None else self.unseen_bonus
        mean = self._mean(arm) or 0.0
        return mean + self.c * math.sqrt(math.log(total + 1.0) / (arm["discounted_pulls"] + 1.0))

    def select(self, available_tags) -> str:
        """Pick one tag. Unknown tags are created as unseen arms and tried first."""
        tags = list(available_tags)
        if not tags:
            raise ContractError("select needs at least one available tag")
        arms = {tag: self._arm(tag) for tag in tags}
        total = math.fsum(arm["discounted_pulls"] for arm in self._arms.values())
        indices = {tag: self._index(arm, total) for tag, arm in arms.items()}
        best = max(indices.values())
        winners = sorted(tag for tag, index in indices.items() if index == best or abs(index - best) <= TIE)
        return winners[0] if len(winners) == 1 else self.rng.choice(winners)

    def update(self, tag: str, reward) -> None:
        """Record a reward for `tag`; decays every arm's pull count first."""
        if not _is_number(reward):
            raise ContractError("reward must be a finite number")
        arm = self._arm(tag)
        for other in self._arms.values():
            other["discounted_pulls"] *= self.gamma
        self._updates += 1
        arm["rewards"].append((self._updates, float(reward)))
        arm["discounted_pulls"] += 1.0
        arm["pulls"] += 1

    def arms(self) -> list[dict]:
        """Reporting view, sorted by tag."""
        total = math.fsum(arm["discounted_pulls"] for arm in self._arms.values())
        rows = []
        for tag, arm in sorted(self._arms.items()):
            mean, index = self._mean(arm), self._index(arm, total)
            rows.append({"tag": tag, "pulls": arm["pulls"], "discounted_pulls": round(arm["discounted_pulls"], 6),
                         "mean_reward": None if mean is None else round(mean, 6),
                         "index": None if math.isinf(index) else round(index, 6),
                         "recent_rewards": [reward for _, reward in arm["rewards"]]})
        return rows

    def to_dict(self) -> dict:
        return {"gamma": self.gamma, "c": self.c, "window": self.window, "unseen_bonus": self.unseen_bonus, "updates": self._updates,
                "arms": {tag: {"rewards": list(arm["rewards"]), "discounted_pulls": arm["discounted_pulls"], "pulls": arm["pulls"]}
                         for tag, arm in sorted(self._arms.items())}}

    @classmethod
    def from_dict(cls, value: dict, rng=None) -> "FailureBandit":
        if not isinstance(value, dict):
            raise ContractError("bandit state must be an object")
        bandit = cls(value.get("gamma", 0.9), value.get("c", 1.0), rng, window=value.get("window", 32), unseen_bonus=value.get("unseen_bonus"))
        bandit._updates = int(value.get("updates", 0))
        for tag, saved in (value.get("arms") or {}).items():
            arm = bandit._arm(tag)
            arm["rewards"].extend(tuple(item) for item in saved.get("rewards", []))
            arm["discounted_pulls"] = float(saved.get("discounted_pulls", 0.0))
            arm["pulls"] = int(saved.get("pulls", 0))
        return bandit
