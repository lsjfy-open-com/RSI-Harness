from __future__ import annotations

import itertools
import json
from pathlib import Path
import random
import shutil
import tempfile
import unittest

from rsi_harness.core import AgentBundle, BudgetError, ContractError, EvidenceError, OptimPolicy, Task
from rsi_harness.core.io import digest, read_json
from rsi_harness.curriculum import FailureBandit
from rsi_harness.optimizer import Archive, EvolutionLoop, ScriptedProposer

from .fakes import (REG_MARKER, TEST_MARKER, TRAIN_MARKER, VAL_MARKER, baseline_files, bundle_files, fake_compare, make_rollout,
                    make_tasks, write_quality)


def policy(**changes):
    value = {"schema_version": 1, "kind": "policy"}
    value.update(changes)
    return OptimPolicy.from_dict(value)


class LoopCase(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="rsi-loop-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.archive = Archive(self.dir / "archive")
        self.bundle = AgentBundle.from_dict({"schema_version": 1, "kind": "agent", "id": "nlq", "version": "baseline", "root": "agent/",
                                             "entrypoint": ["python", "-m", "agent"], "files": bundle_files(),
                                             "evolvable": ["agent/skills/**"], "frozen": ["agent/submit.py", "agent/prompt.md"]})

    def loop(self, script, rollout=None, policy_value=None, compare=fake_compare, **kwargs):
        rollout = rollout or make_rollout()
        proposer = ScriptedProposer(script)
        loop = EvolutionLoop(policy_value or policy(), self.bundle, self.archive, proposer, rollout, compare,
                             files=baseline_files(), **kwargs)
        return loop, proposer, rollout

    @staticmethod
    def tasks():
        return (make_tasks("tr", "train", 8, tag_sets=[("wrong_join",), ("wrong_unit",)]), make_tasks("va", "val", 6),
                make_tasks("rg", "regression", 2))

    @staticmethod
    def children(report, index=1):
        return report["generations"][index - 1]["children"]


class LoopDecisionTests(LoopCase):
    def test_improvement_is_accepted_and_becomes_the_winner(self):
        loop, proposer, rollout = self.loop([write_quality(0.8), write_quality(0.9)])
        report = loop.run(2, train_tasks=self.tasks()[0], val_tasks=self.tasks()[1])
        self.assertEqual("passed", report["status"])
        [first, second] = [child for generation in report["generations"] for child in generation["children"]]
        self.assertEqual(("accepted", "accepted"), (first["status"], second["status"]))
        self.assertEqual(first["digest"], second["parent"])
        self.assertAlmostEqual(0.3, first["delta"], places=6)
        self.assertLess(first["p"], 0.05)
        self.assertEqual({"digest": second["digest"], "source": "candidate", "val_primary_mean": report["winner"]["val_primary_mean"]}, report["winner"])
        self.assertTrue(report["summary"]["improved"])
        self.assertFalse(report["holdout_used"])
        self.assertEqual("candidate", report["winner"]["source"])
        self.assertEqual(second["digest"], report["winner"]["digest"])
        archived = Archive(self.dir / "archive")
        self.assertEqual("accepted", archived.get(first["digest"])["status"])
        self.assertEqual("archived", archived.get(digest(bundle_files()))["status"])
        self.assertAlmostEqual(0.3, archived.get(first["digest"])["eval"]["decision"]["delta"], places=6)
        self.assertIn("status 'passed' means the loop ran", " ".join(report["notes"]))
        # the proposer saw the parent's full train traces; in generation 2 the accepted child is the parent
        self.assertIn(TRAIN_MARKER, json.dumps(proposer.calls[0]["feedback"]))
        self.assertEqual(digest(bundle_files()), proposer.calls[0]["parent"])
        self.assertEqual(first["digest"], proposer.calls[1]["parent"])

    def test_regressions_are_rejected_with_their_reason(self):
        train, val, reg = self.tasks()
        cases = [
            ("train_regression", [write_quality(0.3)], make_rollout(), policy()),
            ("not_significant", [write_quality(0.52)], make_rollout(), policy()),
            ("primary_not_improved", [write_quality(0.8)], make_rollout(val_quality={0.8: 0.3}), policy()),
            ("effect_below_min", [write_quality(0.8)], make_rollout(), policy(min_effect=0.5)),
            ("regression_regression_score", [write_quality(0.8)], make_rollout(reg_quality={0.8: 0.2}), policy(regression_slack={"score": 0.05})),
            ("regression_val_cost", [write_quality(0.8)], make_rollout(cost_for={0.8: 20.0}), policy(regression_slack={"cost": 5.0})),
            ("regression_unmeasured", [write_quality(0.8)], make_rollout(), policy(regression_slack={"latency": 1.0})),
        ]
        for reason, script, rollout, value in cases:
            with self.subTest(reason=reason):
                self.archive = Archive(self.dir / ("archive-" + reason))
                loop, _, _ = self.loop(script, rollout, value)
                report = loop.run(1, train_tasks=train, val_tasks=val, regression_tasks=reg)
                [child] = self.children(report)
                self.assertEqual("rejected", child["status"], reason)
                self.assertEqual(reason, child["reason"])
                self.assertEqual(digest(bundle_files()), report["winner"]["digest"])
                self.assertFalse(report["summary"]["improved"])
                stored = self.archive.get(child["digest"])
                self.assertEqual(reason, stored["eval"]["decision"]["reason"])
                self.assertEqual("passed", report["status"], "a rejected child is not a failed loop")

    def test_train_screen_rejects_early_without_running_val(self):
        loop, _, rollout = self.loop([write_quality(0.3)])
        report = loop.run(1, train_tasks=self.tasks()[0], val_tasks=self.tasks()[1], regression_tasks=self.tasks()[2])
        [child] = self.children(report)
        self.assertEqual("train_regression", child["reason"])
        self.assertEqual({"train"}, {call["split"] for call in rollout.calls})
        self.assertEqual(16, report["budget_used"]["rollouts"])
        self.assertIsNone(child["delta"])

    def test_evidence_errors_mark_the_child_failed_and_the_loop_continues(self):
        train, val, _ = self.tasks()
        for label, rollout, reason in (("infra failure", make_rollout(infra_fail_for=(0.8,)), "evidence_error"),
                                       ("unmeasured train score", make_rollout(unmeasured_for=(0.8,)), "unmeasured_train_score"),
                                       ("model identity changed", make_rollout(model_for={0.8: {"name": "other-model"}}), "evidence_error")):
            with self.subTest(label=label):
                self.archive = Archive(self.dir / ("archive-" + label.replace(" ", "-")))
                loop, _, _ = self.loop([write_quality(0.8), write_quality(0.9)], rollout)
                report = loop.run(2, train_tasks=train, val_tasks=val)
                first, second = [child for generation in report["generations"] for child in generation["children"]]
                self.assertEqual(("failed", "accepted"), (first["status"], second["status"]), label)
                self.assertEqual(reason, first["reason"], label)
                self.assertEqual("failed", self.archive.get(first["digest"])["status"])
                self.assertEqual(second["digest"], report["winner"]["digest"])
                self.assertEqual("passed", report["status"])
        loop, _, _ = self.loop([])
        report = loop.run(1, train_tasks=train, val_tasks=val)
        [child] = self.children(report)
        self.assertEqual(("failed", "proposer_error"), (child["status"], child["reason"]))

    def test_broken_compare_fn_evidence_never_promotes(self):
        def unpaired(trials_a, trials_b, metric, alpha=0.05, n_resamples=2000, seed=0, k=1):
            raise EvidenceError("unpaired")

        rollout = make_rollout()
        loop = EvolutionLoop(policy(), self.bundle, self.archive, ScriptedProposer([write_quality(0.8)]), rollout, unpaired,
                             files=baseline_files())
        report = loop.run(1, train_tasks=self.tasks()[0], val_tasks=self.tasks()[1])
        [child] = self.children(report)
        self.assertEqual(("failed", "evidence_error"), (child["status"], child["reason"]))
        self.assertEqual(digest(bundle_files()), report["winner"]["digest"])


class LoopGuardTests(LoopCase):
    def test_budget_exhaustion_leaves_a_consistent_state_and_raises(self):
        train, val, _ = self.tasks()
        path = self.dir / "report.json"
        loop, _, _ = self.loop([write_quality(0.8)], policy_value=policy(budgets={"max_rollouts": 20}), report_path=path)
        with self.assertRaises(BudgetError):
            loop.run(3, train_tasks=train, val_tasks=val)
        report = read_json(path)
        self.assertEqual("budget_exhausted", report["status"])
        self.assertEqual(16, report["budget_used"]["rollouts"])
        self.assertEqual({"digest": digest(bundle_files()), "source": "baseline", "val_primary_mean": None}, report["winner"])
        [child] = self.children(report)
        self.assertEqual(("proposed", "budget_exhausted"), (child["status"], child["reason"]))
        reloaded = Archive(self.dir / "archive")
        self.assertEqual("proposed", reloaded.get(child["digest"])["status"])
        self.assertIsNone(reloaded.get(child["digest"])["eval"])

    def test_last_verified_winner_is_retained_when_a_later_generation_runs_out(self):
        train, val, _ = self.tasks()
        loop, _, _ = self.loop([write_quality(0.8), write_quality(0.9)], policy_value=policy(budgets={"max_rollouts": 40}))
        with self.assertRaises(BudgetError):
            loop.run(3, train_tasks=train, val_tasks=val)
        report = loop.report
        first = self.children(report, 1)[0]
        self.assertEqual("budget_exhausted", report["status"])
        self.assertEqual("candidate", report["winner"]["source"])
        self.assertEqual(first["digest"], report["winner"]["digest"])
        self.assertTrue(report["summary"]["improved"])
        self.assertEqual("accepted", self.archive.get(first["digest"])["status"])
        self.assertEqual(36, report["budget_used"]["rollouts"])

    def test_token_and_wall_clock_budgets_are_enforced(self):
        train, val, _ = self.tasks()
        loop, _, _ = self.loop([write_quality(0.8)], policy_value=policy(budgets={"max_tokens": 150}))
        with self.assertRaises(BudgetError):
            loop.run(1, train_tasks=train, val_tasks=val)
        self.assertGreater(loop.report["budget_used"]["tokens"], 150)
        ticks = itertools.count(0, 2)
        loop, _, _ = self.loop([write_quality(0.8)], policy_value=policy(budgets={"max_wall_s": 5}), clock=lambda: float(next(ticks)))
        with self.assertRaises(BudgetError):
            loop.run(1, train_tasks=train, val_tasks=val)
        self.assertEqual("budget_exhausted", loop.report["status"])
        self.assertEqual({"token_trials": 0, "wall_trials": 0, "proposer_calls_without_usage": 0}, loop.report["budget_used"]["unmeasured"])

    def test_test_split_is_refused_everywhere_except_final_test_with_a_token(self):
        train, val, _ = self.tasks()
        test_task = make_tasks("te", "test", 1)
        for kwargs in ({"train_tasks": train + test_task, "val_tasks": val}, {"train_tasks": train, "val_tasks": val + test_task},
                       {"train_tasks": train, "val_tasks": val, "regression_tasks": test_task}):
            loop, _, rollout = self.loop([write_quality(0.8)])
            with self.assertRaises(ContractError):
                loop.run(1, **kwargs)
            self.assertEqual([], rollout.calls)
        loop, _, rollout = self.loop([write_quality(0.8)], policy_value=policy(budgets={"max_rollouts": 17}))
        with self.assertRaises(BudgetError):
            loop.run(1, train_tasks=train, val_tasks=val)  # stops right after the train screen (16 rollouts)
        with self.assertRaises(ContractError):
            loop.final_test(digest(bundle_files()), test_task, frozen_token="")
        with self.assertRaises(ContractError):
            loop.final_test(digest(bundle_files()), val[:1], frozen_token="freeze-me")
        before = len(rollout.calls)
        result = loop.final_test(digest(bundle_files()), test_task, frozen_token="freeze-me")
        self.assertEqual("test", rollout.calls[before]["split"])
        self.assertIn(TEST_MARKER, json.dumps([trial.to_dict() for trial in result["trials"]]))
        self.assertTrue(loop.report["holdout_used"])
        self.assertNotIn(TEST_MARKER, json.dumps(loop.report))
        self.assertNotIn("freeze-me", json.dumps(loop.report))
        self.assertEqual(17, loop.report["budget_used"]["rollouts"], "the test rollout was charged")

    def test_rejected_candidates_stay_in_the_archive(self):
        train, val, _ = self.tasks()
        loop, _, _ = self.loop([write_quality(0.3), write_quality(0.52), write_quality(0.8)])
        report = loop.run(3, train_tasks=train, val_tasks=val)
        reloaded = Archive(self.dir / "archive")
        rejected = reloaded.by_status("rejected")
        self.assertEqual(2, len(rejected))
        all_children = [child for generation in report["generations"] for child in generation["children"]]
        archived = {item["digest"] for item in reloaded.all()} - {digest(bundle_files())}
        self.assertEqual({child["digest"] for child in all_children}, archived, "every proposed child is in the archive")
        self.assertEqual(4, len(reloaded.all()))

    def test_report_and_archive_never_contain_val_or_regression_traces(self):
        train, val, reg = self.tasks()
        loop, proposer, _ = self.loop([write_quality(0.8), write_quality(0.85)])
        report = loop.run(2, train_tasks=train, val_tasks=val, regression_tasks=reg)
        dumped = json.dumps(report)
        for marker in (VAL_MARKER, REG_MARKER, TEST_MARKER, "GOLD-"):
            self.assertNotIn(marker, dumped, marker)
        for path in sorted((self.dir / "archive").rglob("*.json")):
            text = path.read_text()
            self.assertNotIn(VAL_MARKER, text, str(path))
            self.assertNotIn(TRAIN_MARKER, text, str(path))
            self.assertNotIn('"trace"', text, str(path))
        for call in proposer.calls:
            text = json.dumps(call["feedback"])
            self.assertIn(TRAIN_MARKER, text)
            self.assertNotIn(VAL_MARKER, text)
            self.assertNotIn(REG_MARKER, text)
            self.assertNotIn("GOLD-", text)

    def test_canary_leak_is_rejected_before_any_val_rollout(self):
        train, val, _ = self.tasks()
        canary = Task("va-canary", "val", {"q": 1}, {"a": 1}, (), {"canary": "CANARY-9f3a"})
        mutation = [{"op": "write", "path": "agent/skills/nlq.md", "content": "quality=0.9 CANARY-9f3a"}]
        loop, _, rollout = self.loop([mutation])
        report = loop.run(1, train_tasks=train, val_tasks=val + [canary])
        [child] = self.children(report)
        self.assertEqual(("rejected", "canary_leak"), (child["status"], child["reason"]))
        self.assertEqual({"train"}, {call["split"] for call in rollout.calls})
        self.assertNotIn("CANARY-9f3a", json.dumps(report))

    def test_duplicate_candidates_are_not_reevaluated_but_failed_ones_are_retried(self):
        train, val, _ = self.tasks()
        loop, _, rollout = self.loop([write_quality(0.8), write_quality(0.9), write_quality(0.8)])
        report = loop.run(3, train_tasks=train, val_tasks=val)
        first, second, third = [child for generation in report["generations"] for child in generation["children"]]
        self.assertEqual(("accepted", "accepted", "accepted"), (first["status"], second["status"], third["status"]))
        self.assertEqual(("accepted", "accepted", "already_archived"), (first["reason"], second["reason"], third["reason"]))
        self.assertEqual(first["digest"], third["digest"])
        self.assertEqual(second["digest"], third["parent"])
        self.assertEqual(3, len(self.archive.all()))
        self.assertEqual(second["digest"], report["winner"]["digest"])
        self.assertEqual(28 + 28 + 8, report["budget_used"]["rollouts"], "the duplicate cost only its parent's train batch")

    def test_a_candidate_that_failed_on_infrastructure_is_retried_not_lost(self):
        train, val, _ = self.tasks()
        good, bad = make_rollout(), make_rollout(infra_fail_for=(0.8,))
        state = {"calls": 0}

        def flaky(candidate, tasks, k, seed):
            state["calls"] += 1
            return (bad if state["calls"] == 2 else good)(candidate, tasks, k, seed)

        loop, _, _ = self.loop([write_quality(0.8), write_quality(0.8)], rollout=flaky)
        report = loop.run(2, train_tasks=train, val_tasks=val)
        first, second = [child for generation in report["generations"] for child in generation["children"]]
        self.assertEqual(("failed", "accepted"), (first["status"], second["status"]))
        self.assertEqual("evidence_error", first["reason"])
        self.assertEqual(first["digest"], second["digest"])
        self.assertEqual(["proposed", "failed", "accepted"], [step["status"] for step in self.archive.get(first["digest"])["history"]])
        self.assertEqual(second["digest"], report["winner"]["digest"])


class LoopMechanicsTests(LoopCase):
    def test_population_comes_from_the_baseline_first_then_from_the_pareto_front(self):
        train, val, _ = self.tasks()
        loop, _, _ = self.loop([write_quality(0.8), write_quality(0.7), write_quality(0.9), write_quality(0.96)], policy_value=policy(population=2))
        report = loop.run(2, train_tasks=train, val_tasks=val)
        baseline = digest(bundle_files())
        self.assertEqual([baseline, baseline], [child["parent"] for child in self.children(report, 1)])
        second_generation = self.children(report, 2)
        self.assertEqual(self.children(report, 1)[0]["digest"], second_generation[0]["parent"], "the best val mean of generation 1 is the parent")
        self.assertEqual(second_generation[0]["digest"], second_generation[1]["parent"], "later children see the latest val vectors, including this generation's")
        self.assertEqual(4, report["summary"]["accepted"])

    def test_trace_mode_selects_the_e1_arm_and_is_recorded(self):
        train, val, _ = self.tasks()
        full, proposer, _ = self.loop([write_quality(0.8)])
        report = full.run(1, train_tasks=train, val_tasks=val)
        events = proposer.calls[0]["feedback"]["cases"][0]["trace"]
        self.assertEqual(["query", "submit"], [event["tool"] for event in events])
        self.assertIn("sql", events[0]["arguments"], "full arm sees arguments")
        self.assertIn("rows", events[0]["result"], "full arm sees results")
        self.assertIn(TRAIN_MARKER, json.dumps(events))
        self.assertEqual("full", report["policy"]["trace_mode"])

        thin, proposer, _ = self.loop([write_quality(0.8)], trace_mode="sanitized")
        report = thin.run(1, train_tasks=train, val_tasks=val)
        events = proposer.calls[0]["feedback"]["cases"][0]["trace"]
        self.assertEqual(["query", "submit"], [event["tool"] for event in events], "the control arm keeps only tool names")
        self.assertEqual({"tool"}, set(events[0]))
        self.assertNotIn(TRAIN_MARKER, json.dumps(events), "trace contents are gone")
        self.assertEqual("sanitized", report["policy"]["trace_mode"])
        with self.assertRaises(ContractError):
            self.loop([write_quality(0.8)], trace_mode="summary")

    def test_curriculum_selects_the_tag_and_receives_learning_progress(self):
        train, val, _ = self.tasks()
        calls = []

        class RecordingBandit(FailureBandit):
            def select(self, available_tags):
                calls.append(("select", list(available_tags)))
                return "wrong_unit"

            def update(self, tag, reward):
                calls.append(("update", tag, reward))
                super().update(tag, reward)

        loop, _, rollout = self.loop([write_quality(0.8), write_quality(0.6), write_quality(0.9), write_quality(0.88)],
                                     curriculum=RecordingBandit(c=0.05, rng=random.Random(1)))
        report = loop.run(2, train_tasks=train, val_tasks=val)
        self.assertEqual(("select", ["wrong_join", "wrong_unit"]), calls[0])
        updates = [call for call in calls if call[0] == "update"]
        self.assertEqual(2, len(updates))
        self.assertEqual("wrong_unit", updates[0][1])
        first_deltas = [child["train_delta"] for child in self.children(report, 1)]
        self.assertAlmostEqual(sum(first_deltas) / len(first_deltas), updates[0][2], places=9)
        self.assertEqual("wrong_unit", report["generations"][0]["tag"])
        self.assertEqual({"tr-1", "tr-3", "tr-5", "tr-7"}, set(rollout.calls[0]["tasks"][:4]), "tagged tasks come first")

    def test_minibatch_is_sampled_and_parent_train_trials_are_shared(self):
        train, val, _ = self.tasks()
        loop, _, rollout = self.loop([write_quality(0.8), write_quality(0.85)], policy_value=policy(population=2, train_minibatch=4))
        report = loop.run(1, train_tasks=train, val_tasks=val)
        self.assertEqual(4, len(report["generations"][0]["train_task_ids"]))
        self.assertEqual(4 * 3 + 6 * 3, report["budget_used"]["rollouts"],
                         "three train batches of 4, three val batches of 6: " + str(rollout.calls))
        seeds = {(call["digest"], call["seed"]) for call in rollout.calls if call["split"] == "val"}
        self.assertEqual(1, len({seed for _, seed in seeds}), "parent and children share val seeds so evidence is paired")

    def test_baseline_must_match_the_bundle_and_is_archived(self):
        train, val, _ = self.tasks()
        wrong = baseline_files()
        wrong["agent/prompt.md"] = "tampered"
        loop = EvolutionLoop(policy(), self.bundle, self.archive, ScriptedProposer([write_quality(0.8)]), make_rollout(), fake_compare, files=wrong)
        with self.assertRaises(ContractError):
            loop.run(1, train_tasks=train, val_tasks=val)
        loop, _, _ = self.loop([write_quality(0.8)], policy_value=policy(objectives=("score", "cost")))
        with self.assertRaises(ContractError):
            EvolutionLoop("not a policy", self.bundle, self.archive, ScriptedProposer([]), make_rollout(), fake_compare)
        with self.assertRaises(ContractError):
            loop.run(0, train_tasks=train, val_tasks=val)
        with self.assertRaises(ContractError):
            loop.run(1, train_tasks=val, val_tasks=val)
        with self.assertRaises(ContractError):
            loop.run(1, train_tasks=train, val_tasks=[])

    def test_unmeasured_objective_falls_back_to_baseline_parent_with_a_note(self):
        train, val, _ = self.tasks()
        loop, _, _ = self.loop([write_quality(0.8), write_quality(0.9)], policy_value=policy(objectives=("score", "latency")))
        report = loop.run(2, train_tasks=train, val_tasks=val)
        self.assertTrue(any("complete val objective vector" in note for note in report["notes"]))
        self.assertEqual(digest(bundle_files()), self.children(report, 2)[0]["parent"])
        self.assertEqual(2, report["summary"]["accepted"], "children are still gated on the primary metric")


if __name__ == "__main__":
    unittest.main()
