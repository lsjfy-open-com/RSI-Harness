"""Tests for `rsi_harness.node`.

Everything here runs in-process or as local subprocesses on the developer's machine: no Docker,
no VM, no root, no network. `LocalPlatform` (support.py) stands in for the RSI-Infra platform, so
these tests prove the node checks' own logic: that each one passes when the platform behaves the
way the real one is specified to, and names the right failure when it does not. They prove
nothing about Docker; that is what running the check on a node is for.
"""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from rsi_harness.core.errors import ContractError, SandboxError
from rsi_harness.core.io import digest_bytes, digest_file
from rsi_harness.node import docker_check, guest_runner, platform_config
from rsi_harness.sandbox.docker import DockerProvider
from rsi_harness.workloads.telecom_nlq.workload import TelecomNlqWorkload, build_dataset
from tests.node.support import LocalPlatform

PLATFORM_DIR = Path(__file__).resolve().parents[2]
SMALL = {"days": 4, "cities": 3, "sites_per_city": 2, "cells_per_site": 4}
WORKDIR, GUEST_DB = docker_check.GUEST_WORKDIR, docker_check.GUEST_DB
RUNNER_ARGV = [sys.executable, "-m", "rsi_harness.node.guest_runner", "--workspace", WORKDIR, "--db", GUEST_DB]


def _failures(report) -> dict:
    return {name: entry["error"] for name, entry in report["checks"].items() if not entry["passed"]}


class _WithDataset(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cls_tmp = Path(tempfile.mkdtemp(prefix="rsi-node-test-"))
        cls.dataset = cls.cls_tmp / "dataset"
        build_dataset(cls.dataset, **SMALL)
        cls.db = cls.dataset / "telecom.sqlite"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.cls_tmp, ignore_errors=True)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="case-", dir=self.cls_tmp))

    def local_env(self, image="test-image"):
        """`guest_env` with a probe that can run here: the guest path is its own argv token, so the
        test platform can translate it (the real probe embeds the path in Python code)."""
        base = docker_check.guest_env(image, "a" * 64, digest_file(self.db))
        code = "import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], 'rb').read()).hexdigest())"
        probe = [{"argv": [sys.executable, "-c", code, GUEST_DB], "stdout_sha256": base.probe[0]["stdout_sha256"]}]
        return type(base).from_dict({**base.to_dict(), "probe": probe})


# ---- pure helpers -----------------------------------------------------------------------------------
class SummarizeTests(unittest.TestCase):
    def test_min_median_p90_max_and_mean(self):
        self.assertEqual(docker_check.summarize(range(1, 11)),
                         {"n": 10, "min": 1.0, "median": 5.5, "p90": 9.0, "max": 10.0, "mean": 5.5})

    def test_one_value_and_an_odd_count(self):
        self.assertEqual(docker_check.summarize([4]), {"n": 1, "min": 4.0, "median": 4.0, "p90": 4.0, "max": 4.0, "mean": 4.0})
        self.assertEqual(docker_check.summarize([5, 1, 3])["median"], 3.0)
        self.assertEqual(docker_check.summarize([5, 1, 3])["p90"], 5.0)

    def test_nothing_measured_is_none_never_zero(self):
        summary = docker_check.summarize([])
        self.assertEqual(summary["n"], 0)
        self.assertTrue(all(summary[key] is None for key in ("min", "median", "p90", "max", "mean")))

    def test_values_that_are_not_measurements_are_ignored(self):
        summary = docker_check.summarize([True, float("nan"), "3", None, 2])
        self.assertEqual((summary["n"], summary["min"], summary["max"]), (1, 2.0, 2.0))

    def test_strip_latency_removes_only_the_timing(self):
        trace = [{"step": 1, "kind": "model", "latency_s": 0.2}, {"step": 2, "kind": "tool", "tool": "submit", "latency_s": 0.3}]
        self.assertEqual(docker_check.strip_latency(trace), [{"step": 1, "kind": "model"}, {"step": 2, "kind": "tool", "tool": "submit"}])


class PlatformConfigTests(unittest.TestCase):
    def test_shape(self):
        config = platform_config.build_platform_config("/tmp/rsi-node", project="rsi-node", cpu_cores=4.5, memory_bytes=2 ** 33,
                                                        disk_bytes=20 * 2 ** 30, containers=16)
        self.assertEqual(config["schema_version"], 1)
        self.assertEqual(config["project"], "rsi-node")
        self.assertEqual(sorted(config["paths"]), ["artifact_dir", "cache_dir", "reports_dir", "state_dir", "workspace_dir"])
        self.assertTrue(all(value.startswith("/tmp/rsi-node/") for value in config["paths"].values()))
        self.assertEqual(len(set(config["paths"].values())), 5)
        self.assertEqual(config["budget"]["cpu_cores"], 4.5)
        self.assertEqual((config["budget"]["containers"], config["budget"]["memory_bytes"]), (16, 2 ** 33))
        self.assertEqual(config["budget"]["min_host_available_bytes"], platform_config.SAFETY_FLOOR_BYTES)
        self.assertIs(config["assets"]["allow_pull"], False, "pulling a moving tag during a run is opt-in")
        self.assertEqual(config["docker"]["endpoint"], "unix:///var/run/docker.sock")
        self.assertEqual(set(config), {"schema_version", "project", "paths", "docker", "budget", "lease_ttl_s", "storage",
                                       "network", "assets"}, "only fields the v0.4.1 validator accepts")

    def test_a_trailing_slash_does_not_double_up(self):
        config = platform_config.build_platform_config("/tmp/rsi-node/", project="p", cpu_cores=1, memory_bytes=1,
                                                       disk_bytes=1, containers=1)
        self.assertEqual(config["paths"]["state_dir"], "/tmp/rsi-node/state")

    def test_refusals(self):
        good = dict(project="rsi-node", cpu_cores=1, memory_bytes=1, disk_bytes=1, containers=1)
        cases = [("relative", {}), ("/", {}), ("/tmp/../etc", {}), ("/tmp/x\x00y", {})]
        for root, _ in cases:
            with self.subTest(root=root), self.assertRaises(ContractError):
                platform_config.build_platform_config(root, **good)
        for project in ("Node", "1node", "a" * 41, "", "node_x", None):
            with self.subTest(project=project), self.assertRaises(ContractError):
                platform_config.build_platform_config("/tmp/n", **{**good, "project": project})
        for key, value in (("cpu_cores", 0), ("cpu_cores", True), ("memory_bytes", 0), ("memory_bytes", 2.5),
                           ("containers", False), ("allow_pull", "yes"), ("docker_endpoint", "tcp://host:2375")):
            with self.subTest(key=key, value=value), self.assertRaises(ContractError):
                platform_config.build_platform_config("/tmp/n", **{**good, key: value})


class LeftoversTests(unittest.TestCase):
    def test_lists_what_is_named_after_the_project_on_the_daemon_and_in_the_workspace_root(self):
        root = Path(tempfile.mkdtemp())
        root.joinpath("s1").mkdir()
        answers = {("ps", "-a"): "rsi-node-saaa-main\nother-container\n", ("volume", "ls"): "rsi-node-saaa-main-data-0\nvolume\n"}
        seen = []

        def run(argv):
            seen.append(tuple(argv[:2]))
            return answers[tuple(argv[:2])]
        found = docker_check.leftovers("rsi-node", root, run=run)
        self.assertEqual(found, {"containers": ["rsi-node-saaa-main"], "volumes": ["rsi-node-saaa-main-data-0"], "workspaces": ["s1"]})
        self.assertEqual(seen, [("ps", "-a"), ("volume", "ls")])
        shutil.rmtree(root)

    def test_a_missing_workspace_root_is_empty_not_an_error(self):
        self.assertEqual(docker_check.leftovers("p", Path(tempfile.gettempdir()) / ("rsi-absent-" + "0" * 8), run=lambda argv: "\n"),
                         {"containers": [], "volumes": [], "workspaces": []})

    def test_the_real_cli_is_asked_for_names_only(self):
        run = mock.Mock(return_value="")
        docker_check.leftovers("p", Path(tempfile.gettempdir()), run=run)
        self.assertEqual([call.args[0] for call in run.call_args_list],
                         [["ps", "-a", "--format", "{{.Names}}"], ["volume", "ls", "--format", "{{.Name}}"]])


# ---- the checks, against a platform that behaves like the real one ----------------------------------
class RunChecksTests(_WithDataset):
    def make(self, **platform_options):
        platform = LocalPlatform(self.tmp / "platform", path_map={WORKDIR: "@workspace", GUEST_DB: str(self.db)}, **platform_options)
        platform.env["PYTHONPATH"] = str(PLATFORM_DIR)
        provider = DockerProvider(platform, docker_check.PROJECT, spec_dir=self.tmp / "specs")
        env = self.local_env()
        after = lambda: docker_check.leftovers(docker_check.PROJECT, platform.root / "workspaces", run=lambda argv: "")  # noqa: E731
        return platform, provider, env, after

    def test_every_check_passes(self):
        platform, provider, env, after = self.make()
        report = docker_check.run_checks(provider, env, repeat=3, concurrency=4,
                                         rollout=(TelecomNlqWorkload(self.db), RUNNER_ARGV), leftovers_after=after)
        self.assertTrue(report["passed"], json.dumps(_failures(report), indent=1))
        self.assertEqual(list(report["checks"]), list(docker_check.CHECK_ORDER))
        checks = report["checks"]
        self.assertTrue(all(entry["error"] is None for entry in checks.values()))
        self.assertEqual(checks["isolation"]["measurements"]["marker_visible_in_the_other"], False)
        self.assertEqual(checks["probe_gate"]["measurements"]["refused"]["reason"], "probe_failed")
        self.assertIs(checks["probe_gate"]["measurements"]["refused"]["cleanup_verified"], True)
        self.assertIs(checks["exec_limits"]["measurements"]["timeout"]["timed_out"], True)
        self.assertIs(checks["exec_limits"]["measurements"]["truncation"]["truncated"], True)
        self.assertIs(checks["rollout"]["measurements"]["output_equal_to_in_process"], True)
        self.assertEqual(checks["rollout"]["measurements"]["trace_events"], 6, "three model calls and three tool calls")
        self.assertEqual(len(checks["timing"]["measurements"]["raw_create_s"]), 3)
        self.assertEqual(checks["concurrency"]["measurements"]["sandboxes"], 4)
        self.assertEqual(checks["leftovers"]["measurements"], {"containers": [], "volumes": [], "workspaces": []})

    def test_the_rollout_really_ran_the_guest_runner_as_a_separate_process(self):
        platform, provider, env, after = self.make()
        docker_check.check_rollout(provider, env, TelecomNlqWorkload(self.db), RUNNER_ARGV)
        executed = [call[2] for call in platform.calls if call[0] == "execute"]
        self.assertTrue(any(argv[:3] == RUNNER_ARGV[:3] for argv in executed), executed)
        self.assertTrue(any(argv[:2] == ["cat", WORKDIR + "/result.json"] for argv in executed))
        self.assertFalse(any("gold" in part or "x_meta" in part for argv in executed for part in argv[:1]), "no gold crosses")

    def test_a_platform_that_cannot_confirm_the_reclaim_is_named_and_does_not_stop_the_others(self):
        platform, provider, env, after = self.make(destroy_leaves_workspace=True)
        report = docker_check.run_checks(provider, env, repeat=2, concurrency=2, rollout=(TelecomNlqWorkload(self.db), RUNNER_ARGV),
                                         leftovers_after=after)
        self.assertFalse(report["passed"])
        self.assertEqual(len(report["checks"]), len(docker_check.CHECK_ORDER), "every check ran")
        self.assertIn("did not confirm the reclaim", _failures(report)["lifecycle"])
        self.assertIn("left behind", _failures(report)["leftovers"])

    def test_a_platform_whose_sandboxes_share_a_directory_fails_isolation(self):
        platform, provider, env, after = self.make(shared_workspace=True)
        with self.assertRaises(docker_check._CheckFailed) as caught:
            docker_check.check_isolation(provider, env)
        self.assertIn("visible in another", str(caught.exception))

    def test_a_platform_that_never_reports_truncation_fails_exec_limits(self):
        platform, provider, env, after = self.make(report_truncated=False)
        report = docker_check.run_checks(provider, env, repeat=1, concurrency=1, rollout=None, leftovers_after=after)
        self.assertIn("was not reported as truncated", _failures(report)["exec_limits"])

    def test_a_platform_that_accepts_a_probe_that_cannot_match_fails_probe_gate(self):
        probe = self.local_env().probe[0]
        self.assertEqual(probe["stdout_sha256"], digest_bytes((digest_file(self.db) + "\n").encode()))
        # The platform prints what the "impossible" probe expects, so only a broken gate would pass it.
        platform, provider, env, after = self.make(stdout_overrides={tuple(docker_check._OK_ARGV): "not-ok\n",
                                                                           tuple(probe["argv"]): digest_file(self.db) + "\n"})
        with self.assertRaises(docker_check._CheckFailed) as caught:
            docker_check.check_probe_gate(provider, env)
        self.assertIn("was accepted", str(caught.exception))
        self.assertEqual(len([call for call in platform.calls if call[0] == "destroy"]), 2, "both sandboxes were released")

    def test_without_a_rollout_the_check_is_reported_as_skipped_and_counts_as_not_passed(self):
        platform, provider, env, after = self.make()
        report = docker_check.run_checks(provider, env, repeat=1, concurrency=1, rollout=None, leftovers_after=after)
        self.assertFalse(report["passed"])
        self.assertIn("skipped", _failures(report)["rollout"])

    def test_a_provider_bug_inside_a_check_is_recorded_with_its_type(self):
        platform, provider, env, after = self.make(timings=None)
        platform.inspect = mock.Mock(side_effect=ZeroDivisionError("boom"))
        report = docker_check.run_checks(provider, env, repeat=1, concurrency=1, rollout=None, leftovers_after=after)
        self.assertIn("ZeroDivisionError: boom", _failures(report)["lifecycle"])

    def test_sandbox_errors_keep_their_reason_in_the_report(self):
        platform, provider, env, after = self.make()
        provider.acquire = mock.Mock(side_effect=SandboxError("nope", "acquire_failed", {"cleanup_verified": False}))
        self.assertIn("reason=acquire_failed", docker_check._describe(SandboxError("nope", "acquire_failed", {"cleanup_verified": False})))


# ---- report rendering ------------------------------------------------------------------------------
class RenderSummaryTests(unittest.TestCase):
    def report(self, **changes):
        checks = {name: {"passed": True, "error": None, "wall_s": 0.5, "measurements": {}} for name in docker_check.CHECK_ORDER}
        checks["timing"]["measurements"] = {"create_s": {"n": 30, "median": 0.4, "p90": 0.9, "max": 1.2, "min": 0.1, "mean": 0.5}}
        checks["concurrency"]["measurements"] = {"sandboxes": 8, "wall_s": 3.2, "create_s": {"median": 0.5, "max": 1.1}}
        checks["rollout"]["measurements"] = {"wall_s": 2.5, "trace_events": 6}
        checks["lifecycle"]["measurements"] = {"restore_s": 0.3, "exec_duration_s": 0.02}
        checks["probe_gate"]["measurements"] = {"refused": {"reason": "probe_failed"}}
        checks["exec_limits"]["measurements"] = {"timeout": {"timed_out": True}, "truncation": {"truncated": True}}
        checks["leftovers"]["measurements"] = {"containers": [], "volumes": [], "workspaces": []}
        checks.update(changes)
        return {"passed": all(entry["passed"] for entry in checks.values()), "checks": checks,
                "host": {"kernel": "6.8", "machine": "x86_64", "cpu_count": 4, "docker": "27", "python": "3.12.16"},
                "setup": {"image": "img", "repeat": 30, "concurrency": 8}}

    def test_one_row_per_check_with_raw_numbers(self):
        text = docker_check.render_summary(self.report())
        self.assertIn("### Docker provider on a real node: PASSED", text)
        self.assertEqual(text.count("\n| ") - 1, len(docker_check.CHECK_ORDER), "one row per check besides the header")
        self.assertIn("create_s median 0.4, p90 0.9, max 1.2 over 30 cycles", text)
        self.assertIn("8 sandboxes at once in 3.2 s", text)
        self.assertIn("one rollout in 2.5 s, 6 trace events", text)

    def test_a_failed_check_shows_its_error_and_the_verdict_is_failed(self):
        report = self.report()
        report["checks"]["isolation"] = {"passed": False, "error": "a file written in one sandbox | visible", "wall_s": 1.0, "measurements": {}}
        report["passed"] = False
        text = docker_check.render_summary(report)
        self.assertIn("### Docker provider on a real node: FAILED", text)
        self.assertIn("| isolation | FAILED | 1.0 | a file written in one sandbox / visible |", text)

    def test_incomplete_measurements_do_not_break_the_table(self):
        report = self.report()
        report["checks"]["timing"]["measurements"] = {}
        self.assertIn("| timing | passed | 0.5 | measurements incomplete |", docker_check.render_summary(report))

    def test_summary_mode_prints_the_table_and_returns_the_verdict(self):
        path = Path(tempfile.mkdtemp()) / "report.json"
        path.write_text(json.dumps(self.report()), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(0, docker_check.main(["--summary", str(path)]))
        self.assertIn("PASSED", out.getvalue())
        self.assertNotIn("must run as root", out.getvalue(), "--summary reads a file; it needs neither Linux nor root")


# ---- the entry point -------------------------------------------------------------------------------
class MainTests(_WithDataset):
    def test_refuses_outside_linux(self):
        err = io.StringIO()
        with mock.patch.object(docker_check.sys, "platform", "darwin"), contextlib.redirect_stderr(err):
            self.assertEqual(2, docker_check.main([]))
        self.assertIn("needs a Linux node", err.getvalue())

    def test_refuses_without_root_and_says_why(self):
        err = io.StringIO()
        with mock.patch.object(docker_check.sys, "platform", "linux"), mock.patch.object(docker_check.os, "geteuid", return_value=1000), \
                contextlib.redirect_stderr(err):
            self.assertEqual(2, docker_check.main([]))
        self.assertIn("must run as root", err.getvalue())
        self.assertIn("RSI-Infra platform refuses", err.getvalue())

    def test_refuses_missing_arguments_and_a_missing_platform_package(self):
        err = io.StringIO()
        args = ["--platform-dir", str(self.tmp / "infra"), "--state-root", str(self.tmp / "state"),
                "--image", "img", "--dataset", str(self.dataset)]
        with mock.patch.object(docker_check.sys, "platform", "linux"), mock.patch.object(docker_check.os, "geteuid", return_value=0), \
                contextlib.redirect_stderr(err):
            self.assertEqual(2, docker_check.main([]))
            self.assertIn("--platform-dir is required", err.getvalue())
            self.assertEqual(2, docker_check.main(args))
            self.assertIn("no sandbox_platform package under", err.getvalue())


# ---- the guest runner ------------------------------------------------------------------------------
class GuestRunnerTests(_WithDataset):
    def stage(self, task_id_index=0):
        workload = TelecomNlqWorkload(self.db)
        task = workload.tasks()[task_id_index]
        workspace = self.tmp / "work"
        (workspace / "harness").mkdir(parents=True)
        for rel, content in workload.baseline_files().items():
            target = workspace / "harness" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
        (workspace / "task.json").write_text(json.dumps({"task_id": task.task_id, "split": task.split, "input": task.input},
                                                        ensure_ascii=False), encoding="utf-8")
        return workload, task, workspace

    def test_blind_client_plays_three_fixed_turns_and_needs_no_task(self):
        client = guest_runner.BlindClient()
        replies = [client.chat(model="m", messages=[{"role": "assistant"}] * turn) for turn in range(5)]
        self.assertEqual([[call["name"] for call in reply.tool_calls] for reply in replies],
                         [["schema"], ["query"], ["submit"], ["submit"], ["submit"]])
        self.assertEqual(replies[2].tool_calls[0]["arguments"]["answer_json"], guest_runner.FIXED_ANSWER)

    def test_main_runs_one_rollout_and_writes_the_result_the_runner_expects(self):
        _workload, _task, workspace = self.stage()
        self.assertEqual(0, guest_runner.main(["--workspace", str(workspace), "--db", str(self.db)]))
        payload = json.loads((workspace / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(payload), ["model", "output", "runner", "trace", "usage"])
        self.assertIsNone(payload["usage"], "an unmeasured number is None, never 0")
        self.assertEqual([event["tool"] for event in payload["trace"] if event["kind"] == "tool"], ["schema", "query", "submit"])
        self.assertIsNone(payload["output"]["error"])
        self.assertEqual(payload["output"]["answer"]["value"], 1)
        self.assertEqual(payload["runner"]["model_calls"], 3)

    def test_a_broken_task_view_exits_1_and_says_what_happened(self):
        _workload, _task, workspace = self.stage()
        (workspace / "task.json").write_text("[]", encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(1, guest_runner.main(["--workspace", str(workspace), "--db", str(self.db)]))
        self.assertIn("guest runner failed: ValueError: task.json must be", err.getvalue())
        self.assertFalse((workspace / "result.json").exists())

    def test_missing_arguments_are_a_usage_error(self):
        with self.assertRaises(SystemExit) as caught, contextlib.redirect_stderr(io.StringIO()):
            guest_runner.main(["--workspace", "/x"])
        self.assertEqual(caught.exception.code, 2)

    def test_self_test_passes_against_the_dataset(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(0, guest_runner.main(["--self-test", "--db", str(self.db)]))
        self.assertEqual(out.getvalue().strip(), "ok")


if __name__ == "__main__":
    unittest.main()
