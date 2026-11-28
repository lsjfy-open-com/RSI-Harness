"""The probe CLI: it writes what the probe determined, and nothing else.

`scripts/probe_node.sh` is only syntax-checked here (`sh -n`). It has never been
executed, on this machine or anywhere else. STATE = 需节点验证 for the script.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from rsi_harness.core.errors import SandboxError
from rsi_harness.sandbox import inventory, probe

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "probe_node.sh"
HOST_KEYS = {"arch", "kernel", "os", "kvm", "memory_available_bytes", "cpu_cores", "filesystem_snapshot", "docker", "firecracker", "unknown"}


def run_cli(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = probe.main(list(argv))
    return code, out.getvalue()


class CliTests(unittest.TestCase):
    def test_prints_json_with_host_and_identity_to_stdout(self):
        with mock.patch.object(inventory, "probe_host", return_value={"arch": "x86_64", "kvm": {"present": False, "nested": False}, "unknown": []}), \
             mock.patch.object(inventory, "host_identity", return_value={"arch": "x86_64", "kernel": "6.8", "cpu_model": "X", "digest": "0" * 64}):
            code, text = run_cli()
        self.assertEqual(0, code)
        report = json.loads(text)
        self.assertEqual(1, report["schema_version"])
        self.assertEqual(["host", "identity", "probed_at", "schema_version"], sorted(report))
        self.assertEqual({"arch": "x86_64", "kvm": {"present": False, "nested": False}, "unknown": []}, report["host"])
        self.assertEqual("0" * 64, report["identity"]["digest"])
        self.assertTrue(report["probed_at"].endswith("+00:00"), "timestamps are UTC and unambiguous")

    def test_output_is_written_atomically_and_the_path_is_printed(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "nested" / "inventory.json"
            with mock.patch.object(inventory, "probe_host", return_value={"arch": "aarch64", "unknown": ["kvm.present"]}):
                code, text = run_cli("--output", str(target), "--reflink-dir", folder)
            self.assertEqual(0, code)
            self.assertEqual(str(target), text.strip())
            report = json.loads(target.read_text())
            self.assertEqual({"arch": "aarch64", "unknown": ["kvm.present"]}, report["host"])
            self.assertEqual(0o644, stat.S_IMODE(target.stat().st_mode), "an inventory is a shared fact, not a secret")
            self.assertEqual([target], list(target.parent.iterdir()), "no temporary file is left behind")

    def test_reflink_dir_is_passed_to_the_probe(self):
        with mock.patch.object(inventory, "probe_host", return_value={}) as probing, mock.patch.object(inventory, "host_identity", return_value={}):
            probe.collect(reflink_dir="/data")
        probing.assert_called_once_with(reflink_dir="/data")

    def test_a_failing_probe_exits_non_zero_without_printing_a_partial_report(self):
        with mock.patch.object(inventory, "probe_host", side_effect=SandboxError("cannot run sh")), contextlib.redirect_stderr(io.StringIO()) as err:
            code, text = run_cli()
        self.assertEqual(1, code)
        self.assertEqual("", text)
        self.assertIn("cannot run sh", err.getvalue())

    def test_unknown_arguments_are_rejected_by_argparse(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            probe.main(["--no-such-flag"])
        self.assertEqual(2, caught.exception.code)

    def test_real_run_on_this_machine_only_asserts_structure(self):
        # The one test that runs the real probe. It says nothing about values: this is macOS without Docker or KVM.
        code, text = run_cli()
        self.assertEqual(0, code)
        report = json.loads(text)
        self.assertEqual(HOST_KEYS, set(report["host"]))
        self.assertEqual({"arch", "kernel", "cpu_model", "digest"}, set(report["identity"]))
        self.assertEqual(64, len(report["identity"]["digest"]))

    def test_real_run_accepts_a_path_for_the_reflink_directory(self):
        # Not mocked: the directory is passed through to the real probe, so a Path must not break it.
        with tempfile.TemporaryDirectory() as folder:
            code, _ = run_cli("--reflink-dir", folder)
            self.assertEqual(0, code)
            self.assertEqual([], os.listdir(folder), "the clone test leaves no scratch directory behind")


class NodeScriptTests(unittest.TestCase):
    def test_script_passes_a_posix_sh_syntax_check(self):
        done = subprocess.run(["sh", "-n", str(SCRIPT)], capture_output=True, text=True, check=False)
        self.assertEqual((0, ""), (done.returncode, done.stderr), "the script is only ever syntax-checked here, never executed")

    def test_script_declares_its_status_and_the_same_top_level_keys(self):
        text = SCRIPT.read_text()
        self.assertTrue(text.startswith("#!/bin/sh\n"))
        self.assertIn("需节点验证", text)
        # It ran on GitHub-hosted runners on 2026-11-28, so the old "never run on a Linux node" claim
        # would now be false. What must stay declared are the limits that are still true.
        self.assertIn("reports whether /dev/kvm EXISTS, not", text)
        self.assertIn("Positive storage-snapshot detection", text)
        for key in HOST_KEYS:
            self.assertIn('"' + key + '"', text, "the node script must print the same keys as probe_host()")
        for leaf in ("reflink", "zfs", "btrfs", "lvm_thin", "present", "nested"):
            self.assertIn('"' + leaf + '"', text)
        self.assertNotIn("local ", text, "POSIX sh has no `local`")


if __name__ == "__main__":
    unittest.main()
