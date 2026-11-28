from __future__ import annotations

import json
import unittest

from rsi_harness.core import ContractError
from rsi_harness.optimizer.proposer import (CandidateView, Proposer, ReflectiveProposer, ScriptedProposer, parse_proposal)

from .fakes import FakeClient, FakeResponse, proposal_response, write_quality


def parent_view():
    return CandidateView("a" * 64, {"agent/skills/nlq.md": "quality=0.5"}, {"agent/skills/nlq.md": "b" * 64},
                         ({"digest": "c" * 64, "rationale": "tried X", "outcome": "rejected", "reason": "train_regression"},))


def feedback():
    return {"split": "train", "failure_tags": ["wrong_join"], "cases": [{"trace": [{"tool": "query", "arguments": {"sql": "SELECT 1"}}]}]}


class ProposerTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient([proposal_response(write_quality(0.8), rationale="traces show a wrong join")])
        self.proposer = ReflectiveProposer(self.client, "fixed-model", evolvable=["agent/skills/**"], frozen=["agent/submit.py"])

    def test_valid_proposal_and_usage(self):
        mutation = self.proposer.propose(parent_view(), feedback(), 1)
        self.assertEqual(write_quality(0.8), mutation)
        self.assertEqual({"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}, self.proposer.last_usage)
        self.assertEqual("wrong_join", self.proposer.last_target)
        self.assertIsInstance(self.proposer, Proposer)
        call = self.client.calls[0]
        self.assertEqual("fixed-model", call["model"])
        self.assertEqual("propose_mutation", call["tools"][0]["function"]["name"])
        self.assertEqual(1, call["seed"])
        payload = json.loads(call["messages"][1]["content"])
        self.assertEqual("train", payload["train_feedback"]["split"])
        self.assertEqual(["wrong_join"], payload["failure_tags"])
        self.assertEqual("tried X", payload["lineage_lessons"][0]["rationale"])
        self.assertEqual(["agent/skills/**"], payload["evolvable"])
        self.assertIn("SELECT 1", call["messages"][1]["content"])
        system = call["messages"][0]["content"]
        for rule in ("ONE attributable change", "frozen", "Do not claim a measured gain"):
            self.assertIn(rule, system)

    def test_malformed_responses_are_refused_never_repaired(self):
        good = {"rationale": "r", "target": "wrong_join", "operations": write_quality(0.8)}
        bad_responses = [
            FakeResponse([]),
            FakeResponse([{"id": "1", "name": "propose_mutation", "arguments": good}] * 2),
            FakeResponse([{"id": "1", "name": "other_tool", "arguments": good}]),
            FakeResponse([{"id": "1", "name": "propose_mutation", "arguments": "{not json"}]),
            FakeResponse([{"id": "1", "name": "propose_mutation", "arguments": {"rationale": "r", "target": "t", "operations": []}}]),
            FakeResponse([{"id": "1", "name": "propose_mutation", "arguments": {**good, "expected_gain": 0.3}}]),
            FakeResponse([{"id": "1", "name": "propose_mutation", "arguments": {**good, "rationale": "  "}}]),
            FakeResponse([{"id": "1", "name": "propose_mutation", "arguments": {**good, "target": "unseen_tag"}}]),
            FakeResponse([{"id": "1", "name": "propose_mutation", "arguments": {**good, "operations": [{"op": "write", "path": "agent/skills/a.md"}]}}]),
            FakeResponse([{"id": "1", "name": "propose_mutation", "arguments": {**good, "operations": [{"op": "delete", "path": "agent/skills/a.md", "content": "x"}]}}]),
            FakeResponse([{"id": "1", "name": "propose_mutation", "arguments": {**good, "operations": [{"op": "write", "path": "p", "content": "c", "extra": 1}]}}]),
        ]
        for response in bad_responses:
            proposer = ReflectiveProposer(FakeClient([response]), "fixed-model")
            with self.assertRaises(ContractError, msg=repr(response.tool_calls)):
                proposer.propose(parent_view(), feedback(), 1)

    def test_string_arguments_are_decoded_and_missing_usage_is_unmeasured(self):
        arguments = json.dumps({"rationale": "r", "target": "wrong_join", "operations": write_quality(0.8)})
        client = FakeClient([FakeResponse([{"id": "1", "name": "propose_mutation", "arguments": arguments}], usage={})])
        proposer = ReflectiveProposer(client, "fixed-model")
        self.assertEqual(write_quality(0.8), proposer.propose(parent_view(), feedback(), 1))
        self.assertEqual({"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}, proposer.last_usage)
        with self.assertRaises(ContractError):
            ReflectiveProposer(client, "fixed-model").propose(parent_view(), {"split": "val"}, 1)
        with self.assertRaises(ContractError):
            ReflectiveProposer(object(), "fixed-model")
        with self.assertRaises(ContractError):
            ReflectiveProposer(client, "")

    def test_target_is_free_when_feedback_has_no_failure_tags(self):
        proposer = ReflectiveProposer(FakeClient([proposal_response(write_quality(0.8), target="anything")]), "fixed-model")
        proposer.propose(parent_view(), {"split": "train", "failure_tags": []}, 1)

    def test_scripted_proposer(self):
        scripted = ScriptedProposer([write_quality(0.7), write_quality(0.9)])
        self.assertEqual(write_quality(0.7), scripted.propose(parent_view(), feedback(), 1))
        self.assertEqual(write_quality(0.9), scripted.propose(parent_view(), feedback(), 2))
        self.assertEqual("a" * 64, scripted.calls[1]["parent"])
        with self.assertRaises(ContractError):
            scripted.propose(parent_view(), feedback(), 3)
        repeating = ScriptedProposer([write_quality(0.7)], repeat_last=True)
        for _ in range(3):
            repeating.propose(parent_view(), feedback(), 1)
        with self.assertRaises(ContractError):
            CandidateView.coerce({"files": {}})


if __name__ == "__main__":
    unittest.main()
