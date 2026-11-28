from __future__ import annotations

from pathlib import Path
import random
import shutil
import tempfile
import unittest

from rsi_harness.core import ContractError
from rsi_harness.core.io import digest, immutable_json

from rsi_harness.optimizer.archive import Archive
from .fakes import sha


def record(files: dict, parent=None, generation=0, **extra) -> dict:
    artifacts = {path: sha(content) for path, content in files.items()}
    value = {"digest": digest(artifacts), "parent": parent, "generation": generation, "created_at": 1.0, "artifacts": artifacts,
             "mutation_summary": {"rationale": "r", "target": "wrong_join"}, "proposer_usage": {"total_tokens": 5}}
    value.update(extra)
    return value


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="rsi-archive-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.archive = Archive(self.dir)
        self.root = record({"a.md": "a"})
        self.child = record({"a.md": "b"}, parent=self.root["digest"], generation=1)
        self.grandchild = record({"a.md": "c"}, parent=self.child["digest"], generation=2)

    def test_persistence_roundtrip_and_lineage(self):
        self.archive.add(self.root)
        self.archive.add(self.child)
        self.archive.add(self.grandchild)
        self.archive.set_status(self.child["digest"], "accepted", eval={"val": {"score": 0.7}})
        self.archive.set_status(self.grandchild["digest"], "rejected", eval={"decision": {"reason": "train_regression"}})
        reloaded = Archive(self.dir)
        self.assertEqual(3, len(reloaded))
        self.assertEqual("accepted", reloaded.get(self.child["digest"])["status"])
        self.assertEqual({"val": {"score": 0.7}}, reloaded.get(self.child["digest"])["eval"])
        self.assertEqual([self.child["digest"]], reloaded.children(self.root["digest"]))
        self.assertEqual([self.grandchild["digest"]], reloaded.children(self.child["digest"]))
        self.assertEqual([self.root["digest"], self.child["digest"]], [item["digest"] for item in reloaded.lineage(self.grandchild["digest"])])
        self.assertEqual("proposed", reloaded.get(self.root["digest"])["status"])
        self.assertEqual([self.root["digest"], self.child["digest"], self.grandchild["digest"]], [item["digest"] for item in reloaded.all()])
        self.assertEqual([self.grandchild["digest"]], [item["digest"] for item in reloaded.by_status("rejected")])
        with self.assertRaises(KeyError):
            reloaded.get("f" * 64)
        with self.assertRaises(ContractError):
            reloaded.lineage(record({"a.md": "zzz"}, parent="e" * 64)["digest"])

    def test_write_once_and_add_idempotent(self):
        self.archive.add(self.root)
        self.assertEqual(self.root["digest"], self.archive.add(dict(self.root)))
        conflicting = dict(self.root, parent="e" * 64)
        with self.assertRaises(ContractError):
            self.archive.add(conflicting)
        self.assertEqual(self.root["digest"], self.archive.add(dict(self.root, created_at=99.0)), "a re-registration keeps the first created_at")
        self.assertEqual(1.0, self.archive.get(self.root["digest"])["created_at"])
        self.assertEqual("proposed", self.archive.get(self.root["digest"])["status"])

    def test_only_allowed_transitions(self):
        self.archive.add(self.root)
        candidate = self.root["digest"]
        self.archive.set_status(candidate, "accepted")
        self.archive.set_status(candidate, "archived")
        for bad in ("accepted", "rejected", "failed", "proposed", "nonsense"):
            with self.assertRaises(ContractError, msg=bad):
                self.archive.set_status(candidate, bad)
        self.archive.add(self.child)
        self.archive.set_status(self.child["digest"], "rejected")
        with self.assertRaises(ContractError):
            self.archive.set_status(self.child["digest"], "accepted")
        with self.assertRaises(ContractError):
            self.archive.set_status(self.child["digest"], "proposed")
        with self.assertRaises(KeyError):
            self.archive.set_status("f" * 64, "accepted")
        self.assertEqual("rejected", Archive(self.dir).get(self.child["digest"])["status"], "refused transitions change nothing")
        retryable = record({"a.md": "d"}, parent=self.root["digest"], generation=1)
        self.archive.add(retryable)
        for status in ("failed", "failed", "accepted", "archived"):
            self.archive.set_status(retryable["digest"], status)
        self.assertEqual(["proposed", "failed", "failed", "accepted", "archived"],
                         [step["status"] for step in Archive(self.dir).get(retryable["digest"])["history"]])

    def test_eval_is_write_once(self):
        self.archive.add(self.child)
        self.archive.set_status(self.child["digest"], "accepted", eval={"decision": {"reason": "accepted"}})
        with self.assertRaises(ContractError):
            self.archive.set_status(self.child["digest"], "archived", eval={"decision": {"reason": "changed"}})
        self.assertEqual("accepted", Archive(self.dir).get(self.child["digest"])["status"])
        self.archive.set_status(self.child["digest"], "archived")  # retiring without new evidence is fine
        self.assertEqual("archived", Archive(self.dir).get(self.child["digest"])["status"])

    def test_bad_records_are_refused(self):
        for bad in ({"digest": "x"}, dict(self.root, digest="0" * 64), dict(self.root, generation=-1), dict(self.root, artifacts={}),
                    dict(self.root, artifacts={"a.md": "zz"}), dict(self.root, status="accepted"), dict(self.root, eval={"x": 1}),
                    dict(self.root, mutation_summary="text")):
            with self.assertRaises(ContractError, msg=repr(bad)):
                self.archive.add(bad)

    def test_loader_refuses_an_illegal_transition_written_on_disk(self):
        self.archive.add(self.child)
        candidate = self.child["digest"]
        folder = self.dir / "candidates" / candidate[:2]
        immutable_json(folder / (candidate + ".status.0000.accepted.json"), {"digest": candidate, "seq": 0, "from": "proposed", "to": "accepted", "at": 1.0})
        immutable_json(folder / (candidate + ".status.0001.rejected.json"), {"digest": candidate, "seq": 1, "from": "accepted", "to": "rejected", "at": 2.0})
        with self.assertRaises(ContractError):
            Archive(self.dir)

    def test_pareto_front_on_known_three_point_example(self):
        vectors = {"A": {"score": 1.0, "neg_cost": 1.0}, "B": {"score": 2.0, "neg_cost": 0.9}, "C": {"score": 1.5, "neg_cost": 0.8}}
        self.assertEqual(["A", "B"], self.archive.pareto_front(vectors))
        self.assertEqual(["A", "B"], self.archive.pareto_front({**vectors, "D": {"score": 1.0, "neg_cost": None}}), "unmeasured never passes")
        self.assertEqual(["A", "A2", "B"], self.archive.pareto_front({**vectors, "A2": {"score": 1.0, "neg_cost": 1.0}}), "ties stay")
        with self.assertRaises(ContractError):
            self.archive.pareto_front({"A": {"score": "high"}})

    def test_parent_selection_covers_both_front_members_and_follows_coverage(self):
        vectors = {"A": {"score": 1.0, "neg_cost": 1.0}, "B": {"score": 2.0, "neg_cost": 0.9}}
        task_scores = {"A": {"t1": 0.9, "t2": 0.9, "t3": 0.9, "t4": 0.1}, "B": {"t1": 0.5, "t2": 0.5, "t3": 0.5, "t4": 0.8}}
        rng = random.Random(7)
        draws = [self.archive.select_parent(vectors, rng, task_scores=task_scores) for _ in range(600)]
        self.assertEqual({"A", "B"}, set(draws))
        self.assertGreater(draws.count("A"), 600 * 0.6)
        rng = random.Random(7)
        uniform = [self.archive.select_parent(vectors, rng) for _ in range(600)]
        self.assertLess(abs(uniform.count("A") - 300), 80)
        with self.assertRaises(ContractError):
            self.archive.select_parent(vectors, random.Random(7), strategy="random")

    def test_under_explored_lineage_keeps_a_floor_probability(self):
        self.archive.add(self.root)
        for index in range(5):
            self.archive.add(record({"a.md": f"c{index}"}, parent=self.root["digest"], generation=1))
        vectors = {self.root["digest"]: {"score": 2.0, "neg_cost": 0.5}, self.child["digest"]: {"score": 1.0, "neg_cost": 1.0}}
        self.assertEqual(2, len(self.archive.pareto_front(vectors)))
        rng = random.Random(3)
        draws = [self.archive.select_parent(vectors, rng, task_scores={self.root["digest"]: {"t": 1.0}, self.child["digest"]: {"t": 0.0}}, explore=1.0)
                 for _ in range(400)]
        self.assertGreater(draws.count(self.child["digest"]), 400 * 0.75)
        self.assertIsNone(self.archive.select_parent({"A": {"score": None}}, random.Random(3)))


if __name__ == "__main__":
    unittest.main()
