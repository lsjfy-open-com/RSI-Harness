"""Behaviour fixed by the integrator's rulings on `research/notes/optimizer-interface-request.md`.

Every test here runs the loop with fakes: they verify contracts and failure boundaries, not evolution.
"""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import unittest

from rsi_harness.core import ContractError, EvalBundle, EvidenceError, Task, tasks_digest
from rsi_harness.core.io import digest
from rsi_harness.optimizer import Archive, EvolutionLoop, ScriptedProposer
from rsi_harness.runner.suite import TestSeal, seal_verifier

from .fakes import ENV, MODEL, baseline_files, bundle_files, editing, fake_compare, make_rollout, make_tasks, sha, write_quality
from .test_loop import LoopCase, policy


def fixed_p(values):
    """A compare_fn with scripted p-values that records the alpha it was asked to test against."""
    seen, queue = [], list(values)

    def compare(trials_a, trials_b, metric, alpha=0.05, n_resamples=2000, seed=0, k=1):
        seen.append((metric, alpha))
        p = queue.pop(0) if queue else 0.9
        return {"metric": metric, "delta": 0.2, "p": p, "significant": p < alpha, "paired_complete": True}

    compare.seen = seen
    return compare


def is_child(trial, quality=0.8):
    """True for trials of the candidate whose `quality=` marker is `quality` (the fake writes it into the output)."""
    return trial.output["answer"] == quality


class RulingTests(LoopCase):
    # -- rulings 1 and 2: gates are gone; the three settings are policy fields -------------------------

    def test_the_settings_in_effect_come_from_the_policy_fields(self):
        train, val, _ = self.tasks()
        for refused in ({"gates": ["whatever"]}, {"meta": {"train_minibatch": 4}}, {"meta": {"primary_metric": "score"}},
                        {"meta": {"lower_is_better": []}}):
            with self.subTest(refused=refused), self.assertRaises(ContractError):
                policy(**refused)
        cost = make_rollout(cost_for={0.8: 6.0, 0.9: 4.0})
        loop, _, _ = self.loop([write_quality(0.8), write_quality(0.9)], rollout=cost,
                               policy_value=policy(population=2, objectives=("cost",), primary_metric="cost", train_minibatch=3))
        report = loop.run(1, train_tasks=train, val_tasks=val)
        self.assertEqual(("cost", 3, ("silent_error", "cost", "latency")), (loop.primary, loop.train_minibatch, loop.lower_is_better))
        for key, expected in (("primary_metric", "cost"), ("train_minibatch", 3), ("lower_is_better", ["silent_error", "cost", "latency"]),
                              ("multiple_comparisons", "bonferroni")):
            self.assertEqual(expected, report["policy"][key], key)
        self.assertEqual(3, len(report["generations"][0]["train_task_ids"]))
        first, second = self.children(report)
        self.assertEqual(("accepted", "accepted"), (first["status"], second["status"]), "a cheaper candidate passes the train screen")
        self.assertEqual((second["digest"], 4.0), (report["winner"]["digest"], report["winner"]["val_primary_mean"]),
                         "with a lower-is-better primary the cheapest accepted candidate wins, not the most expensive one")
        custom = EvolutionLoop(policy(objectives=("cost",), primary_metric="cost", lower_is_better=["cost"]), self.bundle, Archive(self.dir / "custom"),
                               ScriptedProposer([]), make_rollout(), fake_compare, files=baseline_files())
        self.assertEqual(("cost",), custom.lower_is_better, "a policy's list replaces the built-in one; it is reported as given")

    def test_train_screen_is_sign_normalised(self):
        train, val, _ = self.tasks()
        loop, _, rollout = self.loop([write_quality(0.8)], rollout=make_rollout(cost_for={0.8: 20.0}),
                                     policy_value=policy(objectives=("cost",), primary_metric="cost"))
        report = loop.run(1, train_tasks=train, val_tasks=val)
        [child] = self.children(report)
        self.assertEqual(("rejected", "train_regression"), (child["status"], child["reason"]), "a more expensive candidate is screened out")
        self.assertEqual({"train"}, {call["split"] for call in rollout.calls})

    # -- ruling 3: the baseline is read with core.load_files ---------------------------------------------

    def on_disk_bundle(self, root, contents=None):
        """Write `contents` under <tmp>/bundle and return this case's bundle pointing at them."""
        contents = contents or baseline_files()
        for path, content in contents.items():
            target = Path(self.dir) / "bundle" / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        return replace(self.bundle, root=root, files={path: sha(content) for path, content in contents.items()})

    def test_baseline_is_read_through_load_files(self):
        train, val, _ = self.tasks()
        base = Path(self.dir)
        for label, root in (("relative", "bundle"), ("absolute", str(base / "bundle"))):
            with self.subTest(root=label):
                loop = EvolutionLoop(policy(), self.on_disk_bundle(root), Archive(base / ("archive-" + label)),
                                     ScriptedProposer([write_quality(0.8)]), make_rollout(), fake_compare, base_dir=base)
                [child] = self.children(loop.run(1, train_tasks=train, val_tasks=val))
                self.assertEqual(("accepted", digest(bundle_files())), (child["status"], child["parent"]))
        # Non-ASCII content must survive both digest checks (bytes in load_files, text in the loop).
        chinese = dict(baseline_files(), **{"agent/prompt.md": "你是电信运维问数助手\n"})
        loop = EvolutionLoop(policy(), self.on_disk_bundle("bundle", chinese), Archive(base / "archive-zh"), ScriptedProposer([write_quality(0.8)]),
                             make_rollout(), fake_compare, base_dir=base)
        self.assertEqual(chinese, loop._baseline_files(loop.bundle.files))
        self.assertEqual("accepted", self.children(loop.run(1, train_tasks=train, val_tasks=val))[0]["status"])

    def test_load_files_refuses_tampered_or_missing_files(self):
        train, val, _ = self.tasks()
        base = Path(self.dir)
        loop = EvolutionLoop(policy(), self.on_disk_bundle("bundle"), Archive(base / "archive"), ScriptedProposer([write_quality(0.8)]),
                             make_rollout(), fake_compare, base_dir=base)
        prompt = base / "bundle" / "agent" / "prompt.md"
        prompt.write_text("tampered", encoding="utf-8")
        with self.assertRaises(ContractError):
            loop.run(1, train_tasks=train, val_tasks=val)
        prompt.unlink()
        with self.assertRaises(ContractError):
            loop.run(1, train_tasks=train, val_tasks=val)
        for kwargs in ({"base_dir": base, "files": baseline_files()}, {"base_dir": 42}):
            with self.subTest(kwargs=list(kwargs)), self.assertRaises(ContractError):
                EvolutionLoop(policy(), self.bundle, Archive(base / "unused"), ScriptedProposer([]), make_rollout(), fake_compare, **kwargs)

    # -- ruling 4: token usage uses the OpenAI usage key names --------------------------------------------

    def test_token_budget_is_charged_from_the_openai_usage_keys(self):
        train, val, _ = self.tasks()
        usage = {"prompt_tokens": 6, "completion_tokens": 4, "total_tokens": 10}
        loop, _, _ = self.loop([write_quality(0.8)], rollout=editing(make_rollout(), lambda trial: trial.replace(tokens=dict(usage))),
                               policy_value=policy(budgets={"max_tokens": 500}))
        report = loop.run(1, train_tasks=train, val_tasks=val)
        self.assertEqual((28, 28 * usage["total_tokens"]), (report["budget_used"]["rollouts"], report["budget_used"]["tokens"]))
        self.assertEqual(0, report["budget_used"]["unmeasured"]["token_trials"])
        unmeasured = {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}
        self.archive = Archive(self.dir / "archive-unmeasured")
        loop, _, _ = self.loop([write_quality(0.8)], rollout=editing(make_rollout(), lambda trial: trial.replace(tokens=dict(unmeasured))),
                               policy_value=policy(budgets={"max_tokens": 500}))
        report = loop.run(1, train_tasks=train, val_tasks=val)
        self.assertEqual(0, report["budget_used"]["tokens"], "an unmeasured total is not charged as a number")
        self.assertEqual(28, report["budget_used"]["unmeasured"]["token_trials"], "and it is not a free pass either: it is counted as unmeasured")

    # -- ruling 5: None on any trial is unmeasured evidence ------------------------------------------------

    def test_a_metric_that_is_none_on_any_trial_never_passes(self):
        train, val, reg = self.tasks()

        def one_unmeasured_cost(trial):
            return trial.replace(scores={**trial.scores, "cost": None}) if is_child(trial) and trial.split == "val" and trial.task_id == "va-0" else trial

        loop, _, _ = self.loop([write_quality(0.8)], rollout=editing(make_rollout(cost_for={0.8: 4.0}), one_unmeasured_cost),
                               policy_value=policy(regression_slack={"cost": 5.0}))
        [child] = self.children(loop.run(1, train_tasks=train, val_tasks=val, regression_tasks=reg))
        self.assertEqual(("rejected", "regression_evidence_incomplete"), (child["status"], child["reason"]),
                         "a cheaper candidate with one unmeasured cost is missing evidence, not a clean pass")
        self.assertIsNone(child["regressions"]["val:cost"])
        self.archive = Archive(self.dir / "archive-latency")  # a fresh archive: the candidate above already has a final verdict
        loop, _, _ = self.loop([write_quality(0.8)], policy_value=policy(regression_slack={"latency": 1.0}))
        [child] = self.children(loop.run(1, train_tasks=train, val_tasks=val, regression_tasks=reg))
        self.assertEqual("regression_unmeasured", child["reason"], "absent on every trial is a different, equally refusing, reason")

        def one_blind_train_trial(trial):
            return trial.replace(scores={"score": None, "cost": trial.scores["cost"]}) if is_child(trial) and trial.task_id == "tr-0" else trial

        self.archive = Archive(self.dir / "archive-train-hole")
        loop, _, rollout = self.loop([write_quality(0.8)], rollout=editing(make_rollout(), one_blind_train_trial))
        [child] = self.children(loop.run(1, train_tasks=train, val_tasks=val))
        self.assertEqual(("failed", "unmeasured_train_score"), (child["status"], child["reason"]), "the train screen does not average over holes")
        self.assertEqual({"train"}, {call["split"] for call in rollout.calls})

    # -- ruling 6: data digest convention, enforced on the train screen too ---------------------------------

    def test_a_comparison_whose_trials_disagree_on_the_dataset_digest_is_refused(self):
        train, val, _ = self.tasks()

        def stamped(trial):
            return trial.replace(meta={**trial.meta, "dataset_digest": "digest-" + trial.split})

        loop, _, _ = self.loop([write_quality(0.8)], rollout=editing(make_rollout(), stamped))
        self.assertEqual("accepted", self.children(loop.run(1, train_tasks=train, val_tasks=val))[0]["status"], "consistent digests are fine")

        def other_digest(trial):
            trial = stamped(trial)
            if is_child(trial) and trial.split == "train":
                trial = trial.replace(meta={**trial.meta, "dataset_digest": "digest-other"})
            return trial

        def only_the_parent(trial):
            return stamped(trial) if not is_child(trial) else trial

        for label, edit in (("disagree", other_digest), ("partial", only_the_parent)):
            with self.subTest(case=label):
                self.archive = Archive(self.dir / ("archive-" + label))
                loop, _, rollout = self.loop([write_quality(0.8)], rollout=editing(make_rollout(), edit))
                [child] = self.children(loop.run(1, train_tasks=train, val_tasks=val))
                self.assertEqual(("failed", "evidence_error", "EvidenceError"), (child["status"], child["reason"], child["error_type"]))
                self.assertEqual({"train"}, {call["split"] for call in rollout.calls}, "refused before any val rollout")

    # -- ruling 7: frozen_token verification -------------------------------------------------------------

    def test_final_test_verifies_the_token_before_anything_runs(self):
        train, val, _ = self.tasks()
        test_tasks = make_tasks("te", "test", 2)
        loop, _, rollout = self.loop([write_quality(0.8)], policy_value=policy(budgets={"max_rollouts": 30}))
        loop.run(1, train_tasks=train, val_tasks=val)
        candidate = digest(bundle_files())
        expected = ("freeze-me", candidate, tasks_digest(test_tasks))
        seen = []

        def rejecting(token, candidate_digest, eval_digest):
            seen.append((token, candidate_digest, eval_digest))
            raise ContractError("seal does not match this candidate and eval")

        with self.assertRaises(ContractError):
            loop.final_test(candidate, test_tasks, "freeze-me", verify_token=rejecting)
        self.assertEqual([expected], seen, "the callback gets token, candidate digest and the eval digest of exactly these tasks")
        self.assertEqual(28, sum(len(call["tasks"]) for call in rollout.calls), "nothing ran")
        self.assertFalse(loop.report["holdout_used"])
        self.assertNotIn("final_test", loop.report)
        with self.assertRaises(ContractError):
            loop.final_test(candidate, test_tasks, "freeze-me", verify_token="not callable")

        def accepting(token, candidate_digest, eval_digest):
            seen.append((token, candidate_digest, eval_digest))

        loop.final_test(candidate, test_tasks, "freeze-me", verify_token=accepting)
        self.assertEqual([expected, expected], seen)
        self.assertEqual("test", rollout.calls[-1]["split"])
        self.assertTrue(loop.report["holdout_used"])
        self.assertNotIn("freeze-me", json.dumps(loop.report), "the token is verified, never stored")

    # -- rulings 11 and 12: the eval digest is core.tasks_digest (D25); the pre-check never consumes the seal (D27) --

    @staticmethod
    def eval_bundle(*task_groups) -> EvalBundle:
        return EvalBundle.from_dict({"schema_version": 1, "kind": "eval", "id": "nlq-eval", "version": "v1",
                                     "tasks": [task.to_dict() for tasks in task_groups for task in tasks], "scorer": {"type": "exact"}})

    def test_final_test_hands_an_order_independent_digest_to_the_seal_precheck(self):
        test_tasks = make_tasks("te", "test", 3)
        candidate = digest(bundle_files())
        sealed = self.eval_bundle(test_tasks).public_view()["splits"]["test"]["digest"]  # what a caller seals
        self.assertEqual(tasks_digest(test_tasks), sealed)
        self.assertNotEqual(sealed, digest([task.to_dict() for task in test_tasks]), "the old order-dependent value is not the sealed one")
        seen = []

        def seal_style_check(token, candidate_digest, eval_digest):
            """What `TestSeal.verify` decides on: the sealed identity must equal what is about to run."""
            seen.append((token, candidate_digest, eval_digest))
            if (token, candidate_digest, eval_digest) != ("freeze-me", candidate, sealed):
                raise EvidenceError("seal does not match this candidate / task set / model / environment")

        orders = {"as bundled": list(test_tasks), "reversed": list(reversed(test_tasks)), "rotated": test_tasks[1:] + test_tasks[:1]}
        for label, order in orders.items():
            with self.subTest(order=label):
                loop, _, rollout = self.loop([write_quality(0.8)])
                result = loop.final_test({"digest": candidate, "files": baseline_files()}, order, "freeze-me", verify_token=seal_style_check)
                self.assertEqual(3, len(result["trials"]))
                self.assertEqual(("freeze-me", candidate, sealed), seen[-1], "the pre-check sees the sealed digest whatever the task order")
                self.assertEqual([task.task_id for task in order], rollout.calls[-1]["tasks"], "the tasks themselves still run in the order given")
        self.assertEqual([("freeze-me", candidate, sealed)] * len(orders), seen)

        other = make_tasks("te", "test", 3)
        other[2] = Task("te-9", "test", {"question": "q te 9"}, {"answer": "GOLD-te-9"})
        loop, _, rollout = self.loop([write_quality(0.8)])
        with self.assertRaises(EvidenceError):
            loop.final_test({"digest": candidate, "files": baseline_files()}, other, "freeze-me", verify_token=seal_style_check)
        self.assertEqual([], rollout.calls, "a different task set is refused before any rollout")
        self.assertFalse(loop.report["holdout_used"])
        self.assertNotEqual(sealed, tasks_digest(other), "and that refusal is about the task set, not about its order")

    def test_the_runner_seal_verifier_accepts_the_loop_digest_and_leaves_the_seal_unspent(self):
        seal = TestSeal(self.dir / "seals")
        candidate = digest(bundle_files())
        test_tasks = make_tasks("te", "test", 3)
        token = seal.seal(candidate, tasks_digest(test_tasks), MODEL, ENV)
        loop, _, _ = self.loop([write_quality(0.8)])
        frozen = {"digest": candidate, "files": baseline_files()}
        result = loop.final_test(frozen, list(reversed(test_tasks)), token, verify_token=seal_verifier(seal, MODEL, ENV))
        self.assertEqual(3, len(result["trials"]))
        self.assertFalse(seal.used(token), "a pre-check never consumes the seal: run_final_test still has it to spend")
        seal.verify(token, candidate, tasks_digest(test_tasks), MODEL, ENV)
        for label, tasks, token, verifier in (("other task set", test_tasks, seal.seal(candidate, tasks_digest(test_tasks[:2]), MODEL, ENV),
                                               seal_verifier(seal, MODEL, ENV)),
                                              ("other model", test_tasks, token, seal_verifier(seal, {"name": "other-model", "fingerprint": "b" * 64}, ENV))):
            with self.subTest(case=label), self.assertRaises(EvidenceError):
                loop.final_test(frozen, tasks, token, verify_token=verifier)
            self.assertFalse(seal.used(token))

    def test_the_report_records_task_set_digests_the_way_the_eval_bundle_does(self):
        train, val, reg = self.tasks()
        public = self.eval_bundle(train, val, reg).public_view()["splits"]
        digests = []
        for label, order in ((None, val), ("reversed val", list(reversed(val)))):
            self.archive = Archive(self.dir / ("archive-" + str(label)))
            loop, _, _ = self.loop([write_quality(0.8)])
            report = loop.run(1, train_tasks=train, val_tasks=order, regression_tasks=reg)
            digests.append(report["dataset"])
            self.assertEqual({name + "_tasks": public[name]["digest"] for name in ("train", "val", "regression")}, report["dataset"])
        self.assertEqual(digests[0], digests[1], "a task set is the same task set in any order")

    # -- ruling 10: Bonferroni over the promotion decisions of one run ------------------------------------

    def test_the_significance_threshold_tightens_with_every_val_decision(self):
        train, val, _ = self.tasks()
        compare = fixed_p([0.03, 0.03])
        loop, _, _ = self.loop([write_quality(0.3), write_quality(0.8), write_quality(0.9)], compare=compare)
        report = loop.run(3, train_tasks=train, val_tasks=val)
        screened, first, second = [child for generation in report["generations"] for child in generation["children"]]
        self.assertEqual("train_regression", screened["reason"])
        self.assertEqual([("score", 0.05), ("score", 0.025)], compare.seen, "the train screen is not a val decision; a rejected child is")
        self.assertEqual(("accepted", 1, 0.05), (first["status"], first["n_decisions"], first["alpha_corrected"]))
        self.assertEqual(("rejected", "not_significant", 2, 0.025), (second["status"], second["reason"], second["n_decisions"], second["alpha_corrected"]))
        self.assertEqual((0.03, 0.03), (first["p"], second["p"]), "the raw p is reported unchanged")
        self.assertEqual(0.05, report["policy"]["alpha"])
        self.assertEqual(2, report["summary"]["promotion_decisions"])
        self.assertEqual(first["digest"], report["winner"]["digest"], "the same p that passed at 0.05 fails at 0.025")
        stored = self.archive.get(second["digest"])["eval"]["decision"]
        self.assertEqual({"p": 0.03, "alpha": 0.05, "alpha_corrected": 0.025, "n_decisions": 2, "correction": "bonferroni", "significant": False},
                         {key: stored[key] for key in ("p", "alpha", "alpha_corrected", "n_decisions", "correction", "significant")})

    def test_every_child_that_reaches_val_counts_whatever_its_verdict(self):
        train, val, _ = self.tasks()
        compare = fixed_p([0.03, 0.9])
        loop, _, _ = self.loop([write_quality(0.8), write_quality(0.9)], compare=compare, policy_value=policy(regression_slack={"latency": 1.0}))
        report = loop.run(2, train_tasks=train, val_tasks=val)
        first, second = [child for generation in report["generations"] for child in generation["children"]]
        self.assertEqual(("rejected", "regression_unmeasured", 1, 0.05), (first["status"], first["reason"], first["n_decisions"], first["alpha_corrected"]))
        self.assertEqual(("rejected", "not_significant", 2, 0.025), (second["status"], second["reason"], second["n_decisions"], second["alpha_corrected"]),
                         "a child rejected on a regression still spent one comparison of the val set")
        self.assertEqual(2, report["summary"]["promotion_decisions"])


if __name__ == "__main__":
    unittest.main()
