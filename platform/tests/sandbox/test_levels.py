"""Recovery levels: coercion, ordering, and the "lowest sufficient supported level" rule."""
from __future__ import annotations

import unittest

from rsi_harness.core.errors import SandboxError
from rsi_harness.sandbox.levels import ROLLOUT_LEVELS, RecoveryLevel, at_least, coerce, select_level


class CoerceTests(unittest.TestCase):
    def test_accepts_enum_case_insensitive_string_and_integer(self):
        self.assertIs(RecoveryLevel.L2, coerce(RecoveryLevel.L2))
        self.assertIs(RecoveryLevel.L2, coerce("L2"))
        self.assertIs(RecoveryLevel.L2, coerce("l2"))
        self.assertIs(RecoveryLevel.L0, coerce(0))
        self.assertIs(RecoveryLevel.L5, coerce(5))

    def test_rejects_everything_else(self):
        for bad in ("L6", "L", "", " 2", 6, -1, 2.0, True, None, ["L2"]):
            with self.assertRaises(SandboxError, msg=repr(bad)):
                coerce(bad)

    def test_matches_core_vocabulary(self):
        from rsi_harness.core.bundles import RECOVERY_LEVELS
        self.assertEqual(tuple(level.code for level in RecoveryLevel), RECOVERY_LEVELS)


class RuleTests(unittest.TestCase):
    def test_at_least(self):
        self.assertTrue(at_least("L2", "L1"))
        self.assertTrue(at_least("L2", "L2"))
        self.assertFalse(at_least("L1", "L3"))
        self.assertTrue(at_least(RecoveryLevel.L3, 2))

    def test_every_level_is_documented_and_rollout_path_excludes_build_levels(self):
        descriptions = [level.description for level in RecoveryLevel]
        self.assertEqual(6, len(set(descriptions)), "each level needs its own description")
        self.assertIn("never on the rollout path", RecoveryLevel.L4.description)
        self.assertIn("Default", RecoveryLevel.L2.description)
        self.assertEqual((RecoveryLevel.L0, RecoveryLevel.L1, RecoveryLevel.L2, RecoveryLevel.L3), ROLLOUT_LEVELS)

    def test_selects_the_lowest_supported_level_that_is_sufficient(self):
        supported = [RecoveryLevel.L1, RecoveryLevel.L2]
        self.assertIs(RecoveryLevel.L1, select_level("L0", supported))  # L0 unsupported: pay for L1, not L2
        self.assertIs(RecoveryLevel.L1, select_level("L1", supported))
        self.assertIs(RecoveryLevel.L2, select_level("L2", supported))
        self.assertIs(RecoveryLevel.L3, select_level("L0", [RecoveryLevel.L3]))  # order in the list does not matter
        self.assertIs(RecoveryLevel.L2, select_level("L0", [RecoveryLevel.L3, RecoveryLevel.L2]))

    def test_refuses_when_nothing_supported_is_high_enough(self):
        with self.assertRaisesRegex(SandboxError, "unsupported recovery level L3"):
            select_level("L3", [RecoveryLevel.L1, RecoveryLevel.L2])
        with self.assertRaises(SandboxError):
            select_level("L1", [])

    def test_build_pipeline_levels_are_never_acquired(self):
        for level in ("L4", "L5"):
            with self.assertRaisesRegex(SandboxError, "build-pipeline only"):
                select_level(level, list(RecoveryLevel))

    def test_supported_build_levels_are_skipped_not_selected(self):
        # A provider that lists L4 must not have it chosen for an L2 rollout.
        with self.assertRaises(SandboxError):
            select_level("L2", [RecoveryLevel.L4])


if __name__ == "__main__":
    unittest.main()
