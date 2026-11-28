from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from rsi_harness.core import (AgentBundle, ContractError, EnvBundle, EvalBundle, OptimPolicy, SandboxError, Task, Trial, load_files,
                               template_digest, tasks_digest, check_primary_metric)
from rsi_harness.core.io import atomic_json, digest, immutable_json, read_json
from rsi_harness.runner import public_task

SHA = "a" * 64


def agent_bundle(**changes):
    value = {"schema_version": 1, "kind": "agent", "id": "nlq", "version": "baseline", "root": "agent/",
             "entrypoint": ["python", "-m", "agent"], "files": {"agent/prompt.md": SHA},
             "evolvable": ["agent/skills/**"], "frozen": ["agent/submit.py"]}
    value.update(changes)
    return AgentBundle.from_dict(value)


def env_bundle(**changes):
    value = {"schema_version": 1, "kind": "env", "id": "nlq-env", "version": "1", "provider": "fake",
             "template": {"kind": "snapshot", "digest": SHA}, "data": [{"path": "data.db", "sha256": SHA, "mount": "/data"}],
             "probe": [{"argv": ["true"], "stdout_sha256": digest_bytes_of("")}]}
    value.update(changes)
    return EnvBundle.from_dict(value)


def digest_file_of(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def digest_bytes_of(text: str) -> str:
    return digest_file_of(text)


def task(task_id="t1", split="train"):
    return {"task_id": task_id, "split": split, "input": {"q": task_id}, "gold": {"a": 1}}


def eval_bundle(tasks=None, **changes):
    value = {"schema_version": 1, "kind": "eval", "id": "ev", "version": "1", "scorer": {"kind": "exact"}}
    value.update(changes)
    tasks = tasks or [{"task_id": "t1", "split": "train", "input": {"q": 1}, "gold": {"a": 1}},
                      {"task_id": "t2", "split": "test", "input": {"q": 2}, "gold": {"a": 2}}]
    return EvalBundle.from_dict({**value, "schema_version": 1, "kind": "eval", "tasks": tasks})


def trial(**changes):
    value = {"rollout_id": "r1", "task_id": "t1", "split": "train", "candidate": "c1", "parent": None,
             "model": {"name": "m", "fingerprint": SHA}, "env": {"template": SHA}, "seed": 1, "trace": [],
             "output": {"a": 1}, "scores": {"score": 1.0, "cost": None}, "tokens": {}, "wall_s": 1.5,
             "cleanup_verified": True}
    value.update(changes)
    return Trial.from_dict(value)


class IoTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="rsi-core-"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_immutable_is_idempotent_for_same_content_and_refuses_different(self):
        path = self.dir / "x.json"
        first = immutable_json(path, {"b": 1, "a": [1, 2]})
        self.assertEqual(first, immutable_json(path, {"a": [1, 2], "b": 1}))
        with self.assertRaises(ContractError):
            immutable_json(path, {"a": [1, 2], "b": 2})
        self.assertEqual({"a": [1, 2], "b": 1}, read_json(path))

    def test_digest_ignores_key_order_and_rejects_nan(self):
        self.assertEqual(digest({"a": 1, "b": 2}), digest({"b": 2, "a": 1}))
        with self.assertRaises(ContractError):
            digest({"x": float("nan")})

    def test_atomic_json_replaces_completely(self):
        path = self.dir / "y.json"
        atomic_json(path, {"a": 1})
        atomic_json(path, {"b": 2})
        self.assertEqual({"b": 2}, read_json(path))
        json.loads(path.read_text())


class TrialTests(unittest.TestCase):
    def test_only_train_is_proposer_visible(self):
        self.assertTrue(trial().proposer_visible)
        self.assertFalse(trial(split="val").proposer_visible)
        self.assertFalse(trial(split="test").proposer_visible)
        self.assertFalse(trial(split="regression").proposer_visible)

    def test_unknown_split_is_refused(self):
        with self.assertRaises(ContractError):
            trial(split="holdout")

    def test_score_none_is_not_zero(self):
        self.assertIsNone(trial().score("cost"))
        self.assertIsNone(trial().score("missing"))
        self.assertEqual(1.0, trial().score("score"))

    def test_roundtrip_preserves_fields(self):
        original = trial(meta={"provider": "fake"})
        self.assertEqual(original, Trial.from_dict(json.loads(json.dumps(original.to_dict()))))

    def test_missing_field_is_a_contract_error(self):
        data = trial().to_dict()
        del data["model"]
        with self.assertRaises(ContractError):
            Trial.from_dict(data)


class BundleTests(unittest.TestCase):
    def test_agent_digest_changes_with_evolvable_surface(self):
        self.assertNotEqual(agent_bundle().digest, agent_bundle(evolvable=["agent/**"]).digest)

    def test_agent_rejects_bad_file_digest_and_empty_entrypoint(self):
        with self.assertRaises(ContractError):
            agent_bundle(files={"agent/prompt.md": "zz"})
        with self.assertRaises(ContractError):
            agent_bundle(entrypoint=[])

    def test_seeded_data_forces_l3_but_empty_writable_space_does_not(self):
        self.assertEqual("L0", env_bundle(recovery_level="L0").recovery_level)
        fresh = env_bundle(recovery_level="L0", data=[{"path": "d", "sha256": SHA, "writable": True, "mount": "/scratch"}])
        self.assertEqual("L0", fresh.recovery_level, "an empty writable space restores nothing")
        self.assertEqual("empty", fresh.data[0]["writable"], "true is normalised to empty")
        seeded = env_bundle(recovery_level="L0", data=[{"path": "d", "sha256": SHA, "writable": "seeded", "mount": "/db"}])
        self.assertEqual("L3", seeded.recovery_level)
        for bad in ({"path": "d", "sha256": SHA, "writable": "sometimes"},
                    {"path": "d", "sha256": SHA, "writable": "seeded"},  # restored state needs a location
                    {"path": "d", "sha256": SHA, "writable": "empty", "mount": "scratch"},
                    {"path": "d", "sha256": SHA, "writable": "empty", "mount": "/../etc"},
                    {"path": "d", "sha256": SHA, "guest_path": "/"},
                    {"path": "d", "sha256": SHA, "guest_path": "data.db"},
                    {"path": "d", "sha256": SHA, "guest_path": "/data/\x00.db"}):
            with self.assertRaises(ContractError, msg=str(bad)):
                env_bundle(recovery_level="L1", data=[bad])

    def test_env_identity_includes_where_data_lives_and_how(self):
        a = env_bundle(data=[{"path": "db/data.db", "sha256": SHA, "mount": "/data"}]).identity
        b = env_bundle(data=[{"path": "db/data.db", "sha256": SHA, "mount": "/elsewhere"}]).identity
        c = env_bundle(data=[{"path": "db/data.db", "sha256": SHA, "guest_path": "/data/data.db"}]).identity
        d = env_bundle(data=[{"path": "db/data.db", "sha256": SHA, "mount": "/data", "writable": "empty"}]).identity
        self.assertEqual("/data/data.db", a["data"][0]["guest"])
        self.assertEqual(a, c, "the same file at the same place is the same environment")
        self.assertNotEqual(a, b)
        self.assertNotEqual(a, d)
        unplaced = env_bundle(data=[{"path": "db/data.db", "sha256": SHA}]).identity
        self.assertIsNone(unplaced["data"][0]["guest"])
        self.assertNotEqual(a, unplaced)

    def test_env_refuses_external_network_and_validates_probe_options(self):
        self.assertEqual("none", env_bundle().network)
        with self.assertRaises(ContractError):
            env_bundle(network="external")
        probe = env_bundle(probe=[{"argv": ["true"], "stdout_sha256": SHA, "workdir": "/work", "timeout_s": 5}]).probe[0]
        self.assertEqual(("/work", 5), (probe["workdir"], probe["timeout_s"]))
        for extra in ({"workdir": "work"}, {"timeout_s": 0}, {"timeout_s": float("inf")}):
            with self.assertRaises(ContractError, msg=str(extra)):
                env_bundle(probe=[{"argv": ["true"], "stdout_sha256": SHA} | extra])

    def test_canary_keys_in_task_meta_are_validated(self):
        for meta in ({"canary": "KEY-1"}, {"canaries": ["KEY-1", "KEY-2"]}, {"canary": None, "other": 1}):
            self.assertEqual(meta, Task.from_dict(task("t1", "val") | {"meta": meta}).meta)
        for meta in ({"canary": ""}, {"canary": 5}, {"canary": ["a"]}, {"canaries": "a"}, {"canaries": []}, {"canaries": ["a", ""]}):
            with self.assertRaises(ContractError, msg=str(meta)):
                Task.from_dict(task("t1", "val") | {"meta": meta})
        # The gold-free view never carries a canary into a rollout.
        self.assertEqual({}, public_task(Task.from_dict(task("t1", "val") | {"meta": {"canary": "KEY-1"}})).meta)

    def test_tasks_digest_ignores_order_but_counts_duplicates(self):
        a, b, c = (Task.from_dict(task(name, "val")) for name in ("t1", "t2", "t3"))
        self.assertEqual(tasks_digest([a, b, c]), tasks_digest([c, a, b]))
        self.assertNotEqual(tasks_digest([a, b]), tasks_digest([a, b, b]))
        self.assertNotEqual(tasks_digest([a, b]), tasks_digest([a, c]))
        bundle = eval_bundle(tasks=[task(name, "val") for name in ("t1", "t2", "t3")])
        self.assertEqual(tasks_digest([c, b, a]), bundle.public_view()["splits"]["val"]["digest"])

    def test_primary_metric_must_agree_between_policy_and_eval_bundle(self):
        agree = eval_bundle(tasks=[task("t1", "val")], primary_metric="score")
        self.assertEqual("score", check_primary_metric(OptimPolicy.from_dict({"schema_version": 1, "kind": "policy"}), agree))
        other = eval_bundle(tasks=[task("t1", "val")], primary_metric="ex_match")
        with self.assertRaises(ContractError):
            check_primary_metric(OptimPolicy.from_dict({"schema_version": 1, "kind": "policy"}), other)
        tuned = OptimPolicy.from_dict({"schema_version": 1, "kind": "policy", "primary_metric": "ex_match"})
        self.assertEqual("ex_match", check_primary_metric(tuned, other))

    def test_sandbox_error_carries_a_reason_and_a_detail_object(self):
        error = SandboxError("post-restore probe failed", "probe_failed", {"cleanup_verified": False})
        self.assertEqual(("probe_failed", False), (error.reason, error.detail["cleanup_verified"]))
        self.assertEqual((None, None), (SandboxError("x").reason, SandboxError("x").detail))
        self.assertEqual("probe_failed", SandboxError("x", "probe_failed", None).reason)
        with self.assertRaises(ContractError):
            SandboxError("x", "probe_failed", "not an object")

    def test_template_digest_covers_behavioural_keys_only(self):
        base = {"image": "python:3.12", "built": "2026-11-28T00:00:00Z"}
        same = {"image": "python:3.12", "built": "1999-01-01T00:00:00Z", "note": "different"}
        self.assertEqual(template_digest(base), template_digest(same))
        self.assertNotEqual(template_digest(base), template_digest({"image": "python:3.13"}))

    def test_env_rejects_unknown_provider_and_probe_without_digest(self):
        with self.assertRaises(ContractError):
            env_bundle(provider="lxc")
        with self.assertRaises(ContractError):
            env_bundle(probe=[{"argv": ["true"]}])

    def test_env_identity_uses_digests_and_guest_paths_not_host_store_paths(self):
        a = env_bundle().identity
        # Where the asset lives on the host does not matter; where it appears in the guest does.
        b = env_bundle(data=[{"path": "store/2026/data.db", "sha256": SHA, "mount": "/data"}]).identity
        self.assertEqual(a, b)
        c = env_bundle(data=[{"path": "renamed.db", "sha256": SHA, "mount": "/data"}]).identity
        self.assertEqual("/data/renamed.db", c["data"][0]["guest"])
        self.assertNotEqual(a, c)
        self.assertNotIn("store/2026", json.dumps(b))

    def test_eval_public_view_hides_gold(self):
        view = eval_bundle().public_view()
        self.assertNotIn("gold", json.dumps(view))
        self.assertEqual({"train": 1, "val": 0, "test": 1, "regression": 0}, {k: v["count"] for k, v in view["splits"].items()})

    def test_eval_rejects_duplicate_task_ids(self):
        with self.assertRaises(ContractError):
            eval_bundle([{"task_id": "t", "split": "train", "input": {}}, {"task_id": "t", "split": "test", "input": {}}])

    def test_policy_defaults_and_validation(self):
        policy = OptimPolicy.from_dict({"schema_version": 1, "kind": "policy"})
        self.assertEqual(1, policy.trials)
        self.assertEqual(("score",), policy.objectives)
        self.assertEqual(("score", 8, ("silent_error", "cost", "latency")), (policy.primary_metric, policy.train_minibatch, policy.lower_is_better))
        custom = OptimPolicy.from_dict({"schema_version": 1, "kind": "policy", "primary_metric": "ex_match", "train_minibatch": 4,
                                        "lower_is_better": ["silent_error"]})
        self.assertEqual(("ex_match", 4, ("silent_error",)), (custom.primary_metric, custom.train_minibatch, custom.lower_is_better))
        self.assertNotEqual(policy.digest, custom.digest)
        for bad in ({"trials": 0}, {"trials": True}, {"alpha": 1.0}, {"objectives": ["nonsense"]}, {"budgets": {"max_rollouts": 0}},
                    {"population": 0}, {"primary_metric": ""}, {"train_minibatch": 0}, {"train_minibatch": True},
                    {"lower_is_better": "cost"}, {"lower_is_better": [1]}, {"gates": ["whatever"]},
                    {"meta": {"primary_metric": "ex_match"}}, {"meta": {"train_minibatch": 4}}, {"meta": {"lower_is_better": []}}):
            value = {"schema_version": 1, "kind": "policy"}
            value.update(bad)
            with self.assertRaises(ContractError, msg=str(bad)):
                OptimPolicy.from_dict(value)

    def test_policy_digest_covers_promotion_settings(self):
        base = {"schema_version": 1, "kind": "policy", "min_effect": 0.05}
        self.assertNotEqual(OptimPolicy.from_dict(base).digest, OptimPolicy.from_dict({**base, "min_effect": 0.1}).digest)
        self.assertNotEqual(OptimPolicy.from_dict(base).digest, OptimPolicy.from_dict({**base, "alpha": 0.01}).digest)


class LoadFilesTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="rsi-load-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / "agent" / "skills").mkdir(parents=True)
        (self.dir / "agent" / "skills" / "diagnose.md").write_text("先查拓扑", encoding="utf-8")
        (self.dir / "agent" / "prompt.md").write_text("you are an agent", encoding="utf-8")

    def bundle(self, **changes):
        # keys are relative to the bundle root ("agent")
        files = {"prompt.md": digest_file_of("you are an agent"), "skills/diagnose.md": digest_file_of("先查拓扑")}
        return agent_bundle(root="agent", files=files, **changes)

    def test_loads_relative_to_base_dir_and_verifies_every_digest(self):
        files = load_files(self.bundle(), base_dir=self.dir)
        self.assertEqual({"prompt.md": "you are an agent", "skills/diagnose.md": "先查拓扑"}, files)
        (self.dir / "agent" / "prompt.md").write_text("tampered", encoding="utf-8")
        with self.assertRaises(ContractError):
            load_files(self.bundle(), base_dir=self.dir)
        with self.assertRaises(ContractError):
            load_files(self.bundle(), base_dir=self.dir / "nowhere")


class TaskTests(unittest.TestCase):
    def test_identity_covers_gold_so_dataset_changes_are_detectable(self):
        a = Task("t", "train", {"q": 1}, {"a": 1})
        self.assertNotEqual(a.identity, Task("t", "train", {"q": 1}, {"a": 2}).identity)
        self.assertEqual(a.identity, Task.from_dict(a.to_dict()).identity)


if __name__ == "__main__":
    unittest.main()
