#!/usr/bin/env python3
"""Harness loader and workload adapter tests: typed fields, digest stability, malformed
files refused, manifest verification, run/evaluate/env_identity protocol."""
from __future__ import annotations

import json
import unittest

from rsi_harness.core import ContractError, Task
from rsi_harness.core.io import digest_file
from rsi_harness.workloads import OUTPUT_KEYS, WORKLOADS, load_workload
from rsi_harness.workloads.telecom_nlq import (TelecomNlqWorkload, baseline_dir, bundle_manifest, evaluate, harness_digest, load_harness,
                                      make_output, schema_ddl)
from rsi_harness.workloads.telecom_nlq.harness import matches, parse_harness, read_harness_dir, write_bundle_manifest
from rsi_harness.workloads.telecom_nlq import TEMPLATES
from rsi_harness.workloads.telecom_nlq.workload import SCHEMA_ID, build_dataset, write_examples
from tests.workloads.helpers import (ScriptedClient, baseline_harness, call, expect_contract_error, gold_client, scratch_dir, small_db,
                                      small_tasks)


class TestHarness(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = TelecomNlqWorkload.baseline_files()
        cls.harness = load_harness(baseline_dir())

    def test_baseline_loads_with_typed_fields(self):
        harness = self.harness
        self.assertEqual(harness.config.max_steps, 12)
        self.assertEqual(harness.tools, ("schema", "query", "submit", "ask_user"))
        self.assertEqual(set(harness.skills), {"diagnose"})
        self.assertIn("掉线率", harness.glossary)
        self.assertEqual(set(harness.metrics), {"drop_rate", "ho_succ_rate"})
        self.assertEqual(set(harness.metrics["drop_rate"]["sql"]), {"vendorA"}, "baseline metrics only know vendorA")
        vendor_b_codes = [k for k, v in harness.glossary.items() if v.get("vendor") == "vendorB" and v.get("kind") == "alarm_code"]
        self.assertLess(len(vendor_b_codes), 8, "baseline glossary is deliberately incomplete")
        self.assertNotIn("RRC连接建立成功率", harness.glossary)
        self.assertEqual(harness.digest, harness_digest(self.files))
        self.assertEqual(harness.digest, harness_digest({k: v.encode() for k, v in self.files.items()}))
        self.assertEqual(harness.digest, load_harness(baseline_dir()).digest)

    def test_bundle_manifest_describes_files(self):
        manifest = bundle_manifest(self.files)
        self.assertEqual(manifest["kind"], "agent")
        self.assertEqual(set(manifest["files"]), set(self.files))
        self.assertEqual(manifest["meta"]["digest"], harness_digest(self.files))
        self.assertTrue(matches("knowledge/alarm_codes.json", "knowledge/**"))
        self.assertFalse(matches("config.json", "knowledge/**"))
        self.assertTrue(matches("config.json", "config.json"))

    def test_malformed_harness_is_refused(self):
        base = self.files
        for rel in ("prompt.md", "knowledge/glossary.json", "skills/diagnose.md", "model/metrics.json", "tools.json", "config.json"):
            files = dict(base)
            files.pop(rel)
            expect_contract_error(self, parse_harness, files)
        cases = {
            "prompt.md": "   ",
            "knowledge/glossary.json": "{not json",
            "model/metrics.json": json.dumps({"metrics": {"drop_rate": {"sql": {"vendorA": 5}}}}),
            "tools.json": json.dumps({"enabled": ["schema", "format_disk"]}),
            "config.json": json.dumps({"max_steps": 0}),
            "config.json ": json.dumps({"query_timeout_s": 0}),
        }
        for rel, body in cases.items():
            files = dict(base)
            files[rel.strip()] = body
            expect_contract_error(self, parse_harness, files)
        files = dict(base)
        files["knowledge/glossary.json"] = json.dumps({"terms": {"7712": "小区退服"}})
        expect_contract_error(self, parse_harness, files)
        files = dict(base)
        files["skills/diagnose.md"] = " "
        expect_contract_error(self, parse_harness, files)
        expect_contract_error(self, load_harness, "/nonexistent/harness")

    def test_manifest_verification(self):
        files = dict(self.files)
        manifest = bundle_manifest(files)
        files["bundle.json"] = json.dumps(manifest)
        self.assertEqual(parse_harness(files).digest, harness_digest(self.files))
        tampered = dict(files)
        tampered["prompt.md"] = files["prompt.md"] + "\n# mutated\n"
        expect_contract_error(self, parse_harness, tampered)
        lying = dict(files)
        lying["bundle.json"] = json.dumps({**manifest, "files": {**manifest["files"], "prompt.md": "0" * 64}})
        expect_contract_error(self, parse_harness, lying)
        lying = dict(files)
        lying["bundle.json"] = json.dumps({**manifest, "files": {**manifest["files"], "ghost.md": "0" * 64}})
        expect_contract_error(self, parse_harness, lying)
        # mutating a file changes the harness digest (so candidates can be told apart)
        mutated = dict(self.files)
        mutated["prompt.md"] += "\nextra"
        self.assertNotEqual(harness_digest(mutated), harness_digest(self.files))
        self.assertEqual(harness_digest(self.files), harness_digest(dict(reversed(list(self.files.items())))))

    def test_baseline_manifest_on_disk_matches(self):
        on_disk = read_harness_dir(baseline_dir())
        self.assertIn("bundle.json", on_disk)
        manifest = json.loads(on_disk["bundle.json"])
        self.assertEqual(manifest["meta"]["digest"], harness_digest(self.files))


class TestWorkload(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = small_db()
        cls.workload = TelecomNlqWorkload(cls.db)
        cls.tasks = small_tasks()

    def test_registry_and_identity(self):
        self.assertEqual(TelecomNlqWorkload(self.db).name, "telecom_nlq")
        self.assertEqual(load_workload("telecom_nlq", self.db).name, "telecom_nlq")
        self.assertEqual(load_workload("telecom_nlq", self.db).env_identity(), self.workload.env_identity())
        with self.assertRaises(KeyError):
            load_workload("bird", self.db)
        expect_contract_error(self, TelecomNlqWorkload, "/nonexistent/telecom.sqlite")
        identity = self.workload.env_identity()
        self.assertEqual(identity["db_sha256"], digest_file(self.db))
        self.assertEqual(identity["schema"], SCHEMA_ID)
        self.assertEqual(identity["vendors"], ["vendorA", "vendorB"])
        self.assertEqual(identity["data_end"], "2026-10-05 00:00:00")

    def test_run_with_baseline_files(self):
        task = next(t for t in self.tasks if t.meta["template"] == "kpi_rate" and t.split == "train")
        client = gold_client(task)
        trace, output = self.workload.run(task, TelecomNlqWorkload.baseline_files(), client, model="fake", seed=3)
        self.assertEqual(set(output), set(OUTPUT_KEYS))
        self.assertEqual(client.calls[0]["seed"], 3)
        self.assertEqual(self.workload.evaluate_task(task, output), evaluate(task, output, self.db))
        self.assertEqual(self.workload.evaluate_task(task, output)["score"], 1.0)
        self.assertEqual(self.workload.failure_tags(task, output, trace), [])
        self.assertEqual([t.task_id for t in self.workload.tasks(seed=0)], [t.task_id for t in self.tasks])

    def test_run_rejects_bad_harness_files(self):
        task = self.tasks[0]
        files = TelecomNlqWorkload.baseline_files()
        files.pop("prompt.md")
        expect_contract_error(self, self.workload.run, task, files, gold_client(task))
        bad = dict(TelecomNlqWorkload.baseline_files(), **{"../escape.md": "x"})
        expect_contract_error(self, self.workload.run, task, bad, gold_client(task))
        bad = dict(TelecomNlqWorkload.baseline_files(), **{"prompt.md": 42})
        expect_contract_error(self, self.workload.run, task, bad, gold_client(task))

    def test_a_wrong_answer_through_the_full_loop_is_a_silent_error(self):
        task = next(t for t in self.tasks if t.meta["template"] == "alarm_count_city" and t.split == "test")
        client = ScriptedClient([
            {"tool_calls": [call("query", {"sql": "SELECT COUNT(*) - 1 AS alarm_count FROM alarm a JOIN cm_ne n ON n.ne_id = a.ne_id JOIN cm_site s ON s.site_id = n.site_id"}, "c1")]},
            {"tool_calls": [call("submit", {"answer_json": {"answer": {"kind": "count", "value": 1, "unit": "条"}}}, "c2")]},
        ])
        _trace, output = self.workload.run(task, TelecomNlqWorkload.baseline_files(), client)
        scores = self.workload.evaluate_task(task, output)
        self.assertEqual(scores["score"], 0.0)
        self.assertEqual(scores["silent_error"], 1.0)
        tags = self.workload.failure_tags(task, output, _trace)
        self.assertTrue({"time", "scope"} & set(tags), tags)

    def test_runner_protocol(self):
        """The adapter as ``runner.rollout.run_trial`` drives it: gold-free task in, (trace, output)
        out; a ModelError is an infrastructure failure, not an agent failure."""
        from rsi_harness.core.errors import ModelError
        from rsi_harness.runner.rollout import Candidate, RolloutContext, run_trial
        from rsi_harness.runner.workload import public_task

        candidate = Candidate(digest="a" * 64, files=TelecomNlqWorkload.baseline_files())
        ctx = RolloutContext(chat=None, model="fake", model_identity={"name": "fake", "fingerprint": "fp"}, env=self.workload.env_identity())
        task = next(t for t in self.tasks if t.meta["template"] == "kpi_rate" and t.split == "train")
        public = public_task(task)
        self.assertIsNone(public.gold)
        self.assertEqual(public.meta, {})
        client = gold_client(task)
        trial = run_trial(task, candidate, self.workload, RolloutContext(chat=client, model="fake",
                                                                        model_identity={"name": "fake"}, env={}), seed=0)
        self.assertFalse(trial.infra_failed)
        self.assertEqual(trial.score("score"), 1.0)
        self.assertEqual(trial.meta["failure_tags"], [])
        self.assertEqual(trial.meta["model_calls"], len(client.calls))
        self.assertEqual(trial.tokens["total_tokens"], 15 * len(client.calls))
        broken = run_trial(task, candidate, self.workload, RolloutContext(chat=ScriptedClient([ModelError("down", retryable=True)]),
                                                                         model="fake", model_identity={"name": "fake"}, env={}), seed=0)
        self.assertTrue(broken.infra_failed)
        self.assertEqual(broken.scores, {})
        self.assertIsNone(broken.score("score"))
        wrong = ScriptedClient([
            {"tool_calls": [call("submit", {"answer_json": {"sql": "SELECT COUNT(*) AS n FROM alarm", "answer": {"value": 1, "kind": "count", "unit": "%"}}}, "c1")]},
        ])
        trial = run_trial(task, candidate, self.workload, RolloutContext(chat=wrong, model="fake", model_identity={"name": "fake"}, env={}), seed=0)
        self.assertFalse(trial.infra_failed)
        self.assertEqual(trial.score("score"), 0.0)
        self.assertEqual(trial.score("silent_error"), 1.0)
        self.assertTrue(trial.meta["failure_tags"])

    def test_gold_outputs_never_fail_a_result_level_check(self):
        """``eval.checks`` runs on every scored trial (runner ``checks=``); a correct answer must
        not be flagged, and the hierarchy check must catch dropped children."""
        from rsi_harness.core import Trial
        from rsi_harness.eval import checks

        def trial_of(task, output):
            return Trial("r-" + task.task_id, task.task_id, task.split, "a" * 64, None, {}, {}, 0, [], output, {}, {}, 0.0)

        names = checks.available()
        flagged = []
        for task in self.tasks:
            trace, output = self.workload.run(task, TelecomNlqWorkload.baseline_files(), gold_client(task))
            for result in checks.run_all(names, task, trial_of(task, output)):
                if result.status == checks.FAILED:
                    flagged.append((task.task_id, result.name, dict(result.detail)))
        self.assertEqual(flagged, [])
        task = next(t for t in self.tasks if t.meta["template"] == "site_alarm_table"
                    and 0 < sum(1 for row in t.gold["result"] if row[-1] > 0) < len(t.gold["result"]))
        dropped = [row for row in task.gold["result"] if row[-1] > 0]
        output = make_output(
            sql=task.gold["sql"].replace("LEFT JOIN alarm a", "JOIN alarm a"), columns=task.gold["columns"], rows=dropped,
            answer={"value": None, "kind": "table"}, query={"time_window": task.meta["expected"]["time_window"],
                                                            "scope": task.meta["expected"]["scope"]})
        result = checks.run_check("hierarchy_completeness", task, trial_of(task, output))
        self.assertEqual(result.status, checks.FAILED)
        self.assertEqual(result.detail["checks"]["children"]["n_missing"], len(task.gold["result"]) - len(dropped))
    def test_build_dataset_is_reproducible(self):
        params = dict(seed=0, days=3, cities=1, sites_per_city=1, cells_per_site=2)
        first = build_dataset(scratch_dir("ds-a"), **params)
        second = build_dataset(scratch_dir("ds-b"), **params)
        self.assertEqual({k: v for k, v in first.items() if k != "name"}, {k: v for k, v in second.items() if k != "name"})
        self.assertNotEqual(first["name"], second["name"])
        other = build_dataset(scratch_dir("ds-c"), **{**params, "seed": 1})
        self.assertNotEqual(other["db"]["sha256"], first["db"]["sha256"])
        self.assertEqual(set(first["db"]["tables"]), set(schema_ddl()))
        self.assertEqual(first["db"]["tables"]["cm_cell"], first["generate"]["cells"])
        self.assertEqual(sum(split["tasks"] for split in first["splits"].values()), first["tasks_file"]["count"])
        self.assertEqual(first["splits"]["train"]["window"][1], first["splits"]["val"]["window"][0])
        self.assertEqual(first["splits"]["val"]["tasks"] > 0, first["splits"]["val"]["digest"] is not None)
        records = [Task.from_dict(json.loads(line)) for line in
                   (scratch_dir("ds-a") / "tasks.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(records), first["tasks_file"]["count"])
        self.assertEqual(load_workload("telecom_nlq", scratch_dir("ds-a") / "telecom.sqlite").env_identity()["db_sha256"],
                         first["db"]["sha256"])
        self.assertNotIn("gold", json.dumps(first))  # the manifest carries digests and counts, not answers

    def test_examples_are_small_json_from_the_train_split_only(self):
        from rsi_harness.workloads import OUTPUT_KEYS

        out = scratch_dir("examples")
        manifest = build_dataset(scratch_dir("ds-ex"), seed=0, days=3, cities=1, sites_per_city=1, cells_per_site=2)
        written = write_examples(out, small_tasks(), small_db(), manifest)
        names = sorted(path.name for path in out.iterdir())
        self.assertEqual(names, sorted(written))
        self.assertTrue(all(name.endswith(".json") for name in names))
        total = sum(path.stat().st_size for path in out.iterdir())
        self.assertLess(total, 400_000)
        loaded = {name: json.loads((out / name).read_text(encoding="utf-8")) for name in names}
        samples = loaded["task_samples.json"]["tasks"]
        self.assertEqual({s["meta"]["template"] for s in samples}, set(TEMPLATES))
        self.assertTrue(all(s["split"] == "train" for s in samples), "proposers may read this file")
        self.assertTrue(all(s["scores"]["score"] == 1.0 for s in samples))
        schema = loaded["schema.json"]
        self.assertNotIn("faults", schema["tables"])
        self.assertIn("faults", schema["hidden_tables_refused_by_the_guard"])
        cases = {entry["case"]: entry for entry in loaded["output_examples.json"]}
        self.assertEqual(cases["wrong_confident_answer_silent_error"]["scores"]["silent_error"], 1.0)
        self.assertEqual(cases["clarification_expected"]["scores"]["clarification_ok"], 1.0)
        self.assertEqual(cases["truncated_series"]["scores"]["ex_match"], 0.0)
        self.assertEqual(cases["no_submit"]["scores"]["ex_match"], None)
        for entry in cases.values():
            self.assertEqual(tuple(entry["output"]), OUTPUT_KEYS)
        kinds = [event["kind"] for event in loaded["trace_example.json"]["trace"]]
        self.assertEqual(kinds[0::2], ["model"] * (len(kinds) // 2))
        self.assertEqual([e["tool"] for e in loaded["trace_example.json"]["trace"] if e["kind"] == "tool"],
                         ["schema", "query", "submit"])
        self.assertEqual(loaded["dataset_summary.json"]["splits"], manifest["splits"])
        # regenerating gives the same files
        again = scratch_dir("examples-again")
        write_examples(again, small_tasks(), small_db(), manifest)
        self.assertEqual({n: (again / n).read_bytes() for n in names}, {n: (out / n).read_bytes() for n in names})


if __name__ == "__main__":
    unittest.main()
