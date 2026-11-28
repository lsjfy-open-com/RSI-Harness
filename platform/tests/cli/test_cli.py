#!/usr/bin/env python3
"""End-to-end tests of the command line: the real loop, runner, seal, archive and gateway, driven by the
scripted fixtures in `rsi_harness.scripted` on a small generated dataset.

These prove control flow and failure boundaries only. The improvement the smoke run reports is
written into the fixture on purpose; nothing here is evidence that evolution works."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest

from rsi_harness import cli
from rsi_harness.core import ContractError

SMALL = {"days": 4, "cities": 3, "sites_per_city": 2, "cells_per_site": 4}
SPLITS = ("train", "val", "test", "regression")


def invoke(*argv) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(list(argv))
        except SystemExit as exc:  # argparse's own errors exit(2)
            code = exc.code
    return code, out.getvalue(), err.getvalue()


class _Base(unittest.TestCase):
    root: Path
    dataset: Path

    @classmethod
    def setUpClass(cls):
        cls.root = Path(tempfile.mkdtemp(prefix="rsi-cli-"))
        cls.dataset = cls.root / "dataset"
        from rsi_harness.workloads.telecom_nlq.workload import build_dataset

        cls.manifest = build_dataset(cls.dataset, seed=3, **SMALL)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, ignore_errors=True)

    def run_dir(self, name) -> Path:
        return self.root / name

    def report(self, name) -> dict:
        return json.loads((self.run_dir(name) / "report.json").read_text(encoding="utf-8"))

    def files_under(self, path: Path) -> list[Path]:
        return sorted(p for p in path.rglob("*") if p.is_file())

    def smoke(self, name, *extra, dataset=None) -> tuple[int, str, str]:
        """A smoke run in `name`; every test builds the runs it reads."""
        return invoke("smoke", "--dataset", str(dataset or self.dataset), "--run-dir", str(self.run_dir(name)),
                      "--allow-underpowered", *extra)

    def token_of(self, name) -> str:
        return json.loads((self.run_dir(name) / "frozen.json").read_text(encoding="utf-8"))["token"]


class DatasetTests(_Base):
    def test_small_preset_has_every_split_and_records_power(self):
        self.assertEqual({s: v["tasks"] for s, v in self.manifest["splits"].items()}["val"], 46)
        for split in SPLITS:
            self.assertGreater(self.manifest["splits"][split]["tasks"], 0, split)

    def test_a_tampered_database_is_refused(self):
        copy = self.root / "tampered"
        shutil.copytree(self.dataset, copy)
        conn = sqlite3.connect(copy / self.manifest["db"]["path"])
        try:
            conn.execute("PRAGMA user_version = 7")  # changes the file without touching any table
            conn.commit()
        finally:
            conn.close()
        with self.assertRaises(ContractError) as caught:
            cli.load_dataset(copy)
        self.assertIn("does not match manifest", str(caught.exception))

    def test_a_changed_task_file_is_refused(self):
        copy = self.root / "short"
        shutil.copytree(self.dataset, copy)
        lines = (copy / "tasks.jsonl").read_text(encoding="utf-8").splitlines()
        (copy / "tasks.jsonl").write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
        with self.assertRaises(ContractError) as caught:
            cli.load_dataset(copy)
        self.assertIn("task count differs", str(caught.exception))

    def test_unknown_command_and_missing_arguments_are_errors(self):
        self.assertEqual(2, invoke("nope")[0])
        self.assertEqual(2, invoke("smoke")[0])
        self.assertEqual(0, invoke("--help")[0])


class PowerTests(_Base):
    def test_under_powered_run_is_refused_by_default(self):
        run_dir = self.run_dir("refused")
        code, out, err = invoke("smoke", "--dataset", str(self.dataset), "--run-dir", str(run_dir))
        self.assertEqual(2, code)
        self.assertIn("under-powered", err)
        self.assertIn("val has 46 tasks", err)
        self.assertIn("--allow-underpowered", err, "the refusal must say how to override it")
        self.assertEqual("", out)
        self.assertFalse((run_dir / "run.json").exists(), "a refused run must not leave a run behind")

    def test_power_report_is_a_model_calculation_and_says_so(self):
        power = cli.power_report(46, 0.1, 1, 0.05, None)
        self.assertTrue(power["underpowered"])
        self.assertGreater(power["required_tasks_at_base_rate_0_5"], 46)
        self.assertNotIn("min_detectable_effect_at_observed_base_rate", power)
        flat = cli.power_report(46, 0.1, 1, 0.05, 1.0)
        self.assertIsNone(flat["min_detectable_effect_at_observed_base_rate"])
        self.assertIn("under-powered", flat["note"])

    def test_a_larger_min_effect_needs_fewer_tasks(self):
        self.assertLess(cli.power_report(46, 0.3, 1, 0.05, None)["required_tasks_at_base_rate_0_5"],
                        cli.power_report(46, 0.1, 1, 0.05, None)["required_tasks_at_base_rate_0_5"])


class SmokeTests(_Base):
    def test_smoke_runs_the_whole_control_flow_and_spends_the_seal_once(self):
        run_dir = self.run_dir("smoke")
        code, out, err = self.smoke("smoke")
        self.assertEqual(0, code, err)
        printed = json.loads(out)
        self.assertEqual(("control flow only; the improvement is scripted into the fixture", True, "candidate"),
                         (printed["what_this_proves"], printed["improved"], printed["winner"]))
        self.assertTrue(printed["test"]["seal_used"])

        report = self.report("smoke")
        self.assertEqual(("passed", "smoke", True), (report["status"], report["mode"], report["holdout_used"]))
        self.assertEqual(1, report["summary"]["accepted"])
        self.assertTrue(report["summary"]["improved"])
        self.assertTrue(report["power"]["underpowered"], "an allowed under-powered run must still be recorded as one")
        self.assertEqual(report["winner"]["digest"], report["final_test"]["candidate_digest"])
        self.assertEqual(report["winner"]["digest"], json.loads((run_dir / "frozen.json").read_text())["candidate_digest"])
        self.assertEqual(len(report["generations"]), 2)
        # every candidate is archived, accepted or not
        statuses = sorted(p.parent.name for p in (run_dir / "archive" / "candidates").glob("*/*.json"))
        self.assertGreaterEqual(len(statuses), 3)
        # the winner's files are materialised and carry the scripted marker
        self.assertIn("SMOKE_ANSWER=CORRECT", (run_dir / "winner" / "prompt.md").read_text(encoding="utf-8"))
        winner = json.loads((run_dir / "winner" / "winner.json").read_text())
        self.assertEqual(report["winner"]["digest"], winner["digest"])
        # one seal, spent
        seals = sorted(p.suffix for p in (run_dir / "seals").iterdir())
        self.assertEqual([".json", ".used"], seals)
        # test tasks leave no per-task record on disk: the report holds counts and aggregates only
        test_ids = [json.loads(line)["task_id"] for line in (self.dataset / "tasks.jsonl").read_text(encoding="utf-8").splitlines()
                    if json.loads(line)["split"] == "test"]
        for name in ("report.json", "frozen.json", "final-test.json"):
            text = (run_dir / name).read_text(encoding="utf-8")
            self.assertFalse([task_id for task_id in test_ids if task_id in text], name)
        for path in self.files_under(run_dir / "archive"):
            self.assertFalse([task_id for task_id in test_ids if task_id in path.read_text(encoding="utf-8")],
                             str(path.relative_to(run_dir)))

    def test_report_command_shows_the_evolution_report_after_the_final_test(self):
        self.assertEqual(0, self.smoke("report-cmd")[0])
        code, out, err = invoke("report", "--run-dir", str(self.run_dir("report-cmd")))
        self.assertEqual(0, code, err)
        view = json.loads(out)
        self.assertEqual(("passed", True, True), (view["status"], view["summary"]["improved"], view["holdout_used"]))
        self.assertTrue(view["underpowered"])
        self.assertEqual("candidate", view["final_test"]["winner_source"])

    def test_a_run_directory_is_not_reused(self):
        self.assertEqual(0, self.smoke("reused", "--evolve-only")[0])
        code, out, err = self.smoke("reused", "--evolve-only")
        self.assertEqual(2, code)
        self.assertIn("already holds a run", err)
        self.assertEqual(2, self.smoke("reused")[0], "not even with other options")

    def test_evolve_only_never_touches_the_test_split(self):
        run_dir = self.run_dir("loop-only")
        code, out, err = self.smoke("loop-only", "--evolve-only")
        self.assertEqual(0, code, err)
        self.assertFalse((run_dir / "seals").exists(), "no seal without `freeze`")
        self.assertFalse((run_dir / "frozen.json").exists())
        report = self.report("loop-only")
        self.assertEqual(("passed", False, None), (report["status"], report["holdout_used"], report.get("final_test")))
        self.assertNotIn("test", [t["split"] for g in report["generations"] for c in g["children"] for t in c.get("train_task_ids", [])])

    def test_freeze_and_final_test_as_separate_commands(self):
        run_dir = self.run_dir("steps")
        self.assertEqual(0, self.smoke("steps", "--evolve-only")[0])
        before = self.report("steps")
        code, out, err = invoke("freeze", "--run-dir", str(run_dir))
        self.assertEqual(0, code, err)
        token = json.loads((run_dir / "frozen.json").read_text())["token"]
        self.assertEqual(64, len(token))
        self.assertEqual(2, invoke("freeze", "--run-dir", str(run_dir))[0], "a run is sealed once")

        self.assertEqual(2, invoke("final-test", "--run-dir", str(run_dir), "--token", "0" * 64)[0])
        self.assertFalse((run_dir / "seals" / (token + ".used")).exists(), "a wrong token must not spend the seal")

        code, out, err = invoke("final-test", "--run-dir", str(run_dir), "--token", token)
        self.assertEqual(0, code, err)
        self.assertTrue(json.loads(out)["summary"]["seal_used"])
        after = self.report("steps")
        # the final test adds to the evolution report; it does not replace it
        self.assertEqual(before["generations"], after["generations"])
        self.assertEqual(before["summary"], after["summary"])
        self.assertEqual((before["status"], before["power"]), (after["status"], after["power"]))
        self.assertTrue(after["holdout_used"])
        self.assertEqual(after["winner"]["digest"], after["final_test"]["candidate_digest"])

        self.assertEqual(2, invoke("final-test", "--run-dir", str(run_dir), "--token", token)[0], "the seal is spent")

    def test_freeze_needs_a_finished_run(self):
        run_dir = self.run_dir("unfinished")
        run_dir.mkdir()
        (run_dir / "run.json").write_text("{}", encoding="utf-8")
        self.assertNotEqual(0, invoke("freeze", "--run-dir", str(run_dir))[0])
        self.assertFalse((run_dir / "frozen.json").exists())

    def test_no_secret_from_the_environment_reaches_the_run_directory(self):
        key = "FAKE-KEY-FOR-THE-LEAK-TEST-0123456789"  # not shaped like a real token, so secret scanning ignores it
        os.environ["RSI_MODEL_KEY"] = key
        os.environ["RSI_MODEL_ENDPOINT"] = "http://127.0.0.1:9/v1"
        try:
            run_dir = self.run_dir("secrets")
            code, _, err = self.smoke("secrets")
        finally:
            os.environ.pop("RSI_MODEL_KEY", None)
            os.environ.pop("RSI_MODEL_ENDPOINT", None)
        self.assertEqual(0, code, err)
        for path in self.files_under(run_dir):
            self.assertNotIn(key.encode(), path.read_bytes(), str(path.relative_to(run_dir)))

    def test_the_baseline_bundle_manifest_has_no_machine_path(self):
        from rsi_harness.workloads.telecom_nlq.harness import baseline_dir

        manifest = json.loads((baseline_dir() / "bundle.json").read_text(encoding="utf-8"))
        self.assertEqual(".", manifest["root"])


class _WithEvaluatedRun(_Base):
    """One real (scripted) loop-only run in `<root>/verdict`, built once for every subclass that needs it."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        code, out, err = invoke("smoke", "--dataset", str(cls.dataset), "--run-dir", str(cls.root / "verdict"),
                                "--allow-underpowered", "--evolve-only")
        if code != 0:
            raise RuntimeError("the shared loop-only run failed: code={} err={!r} out={}".format(code, err, out))


class NothingEvaluatedTests(_WithEvaluatedRun):
    """A run in which every child failed is not a result, whatever status the loop gives it."""

    def failed_report(self) -> dict:
        real = self.report("verdict")  # a real report, with the outcome replaced
        real["summary"] = {**real["summary"], "children": 2, "failed": 2, "accepted": 0, "rejected": 0}
        real["budget_used"]["rollouts"] = 0
        real["gateway_usage"] = {"calls": 0, "retries": 48}
        return real

    def test_a_report_where_every_child_failed_is_called_out(self):
        good, bad = self.report("verdict"), self.failed_report()
        self.assertFalse(cli.nothing_evaluated(good))
        self.assertEqual("evaluated", cli.verdict(good)["verdict"])
        self.assertTrue(cli.nothing_evaluated(bad))
        said = cli.verdict(bad)
        self.assertEqual("nothing_evaluated", said["verdict"])
        for expected in ("every candidate (2) failed", "0 rollout(s) ran", "0 call(s)", "48 retried"):
            self.assertIn(expected, said["detail"])
        # a run with some failures and some judgements is a result
        part = {**bad, "summary": {**bad["summary"], "failed": 1, "rejected": 1}}
        self.assertFalse(cli.nothing_evaluated(part))
        self.assertFalse(cli.nothing_evaluated({"summary": {"children": 0}}))
        self.assertFalse(cli.nothing_evaluated({"summary": None}))
        self.assertFalse(cli.nothing_evaluated({}))

    def test_report_command_states_the_verdict(self):
        run_dir = self.run_dir("verdict-bad")
        shutil.copytree(self.run_dir("verdict"), run_dir)
        (run_dir / "report.json").write_text(json.dumps(self.failed_report()), encoding="utf-8")
        code, out, err = invoke("report", "--run-dir", str(run_dir))
        self.assertEqual(0, code, err)
        self.assertEqual("nothing_evaluated", json.loads(out)["verdict"])

    def test_freeze_refuses_to_seal_an_unevaluated_run(self):
        run_dir = self.run_dir("verdict-bad2")
        shutil.copytree(self.run_dir("verdict"), run_dir)
        (run_dir / "report.json").write_text(json.dumps(self.failed_report()), encoding="utf-8")
        code, out, err = invoke("freeze", "--run-dir", str(run_dir))
        self.assertEqual(2, code)
        self.assertIn("nothing was evaluated", err)
        self.assertFalse((run_dir / "frozen.json").exists())
        self.assertFalse((run_dir / "seals").exists(), "no seal is created for an unevaluated run")


class LazyGatewayTests(_WithEvaluatedRun):
    """`freeze` and `report` bind the catalog's model identity; they never call a model and must not need an endpoint."""

    def http_run(self, name) -> Path:
        run_dir = self.run_dir(name)
        shutil.copytree(self.run_dir("verdict"), run_dir)
        catalog = self.root / (name + "-models.json")
        catalog.write_text(json.dumps({"m": {"fingerprint": "f" * 64, "provider_name": "p", "served_names": ["m"]}}), encoding="utf-8")
        spec = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        spec.update(mode="http", model="m", catalog_file=str(catalog), catalog=None)
        (run_dir / "run.json").write_text(json.dumps(spec), encoding="utf-8")
        return run_dir

    def test_freeze_and_report_work_without_a_model_endpoint(self):
        run_dir = self.http_run("http-freeze")
        saved = {k: os.environ.pop(k, None) for k in ("RSI_MODEL_ENDPOINT", "RSI_MODEL_KEY")}
        try:
            run = cli.Run(run_dir)
            self.assertEqual({"name": "m", "fingerprint": "f" * 64}, run.ctx.model_identity)
            with self.assertRaises(ContractError) as caught:
                run.gateway  # noqa: B018  the first model call is where the endpoint is demanded
            self.assertIn("RSI_MODEL_ENDPOINT", str(caught.exception))
            code, out, err = invoke("freeze", "--run-dir", str(run_dir))
            self.assertEqual(0, code, err)
            frozen = json.loads((run_dir / "frozen.json").read_text(encoding="utf-8"))
            self.assertEqual({"name": "m", "fingerprint": "f" * 64}, frozen["model"])
            self.assertEqual(0, invoke("report", "--run-dir", str(run_dir))[0])
            # and the token still cannot be spent without the model: the final test needs the service
            self.assertEqual(2, invoke("final-test", "--run-dir", str(run_dir), "--token", frozen["token"])[0])
            self.assertFalse((run_dir / "seals" / (frozen["token"] + ".used")).exists(), "a missing endpoint must not spend the seal")
        finally:
            for key, value in saved.items():
                if value is not None:
                    os.environ[key] = value


class ScriptedFixtureTests(_Base):
    def test_an_unknown_question_raises_instead_of_being_improvised(self):
        from rsi_harness.scripted import SmokeClient

        client = SmokeClient([])
        with self.assertRaises(LookupError):
            client.chat("m", [{"role": "user", "content": "not a dataset question"}])


if __name__ == "__main__":
    unittest.main()
