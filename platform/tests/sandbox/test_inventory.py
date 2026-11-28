"""Host inventory: unknown stays unknown, and is never reported as False or 0.

The hosts below are simulated by an injected runner. The one real run is on this
macOS box, where the probe mostly cannot determine things.
"""
from __future__ import annotations

import unittest

from rsi_harness.core.errors import SandboxError
from rsi_harness.sandbox import inventory
from rsi_harness.sandbox.inventory import host_identity, probe_host, require_host_identity

ALL_KEYS = ["arch", "kernel", "os", "kvm.present", "kvm.nested", "memory_available_bytes", "cpu_cores",
            "filesystem_snapshot.reflink", "filesystem_snapshot.zfs", "filesystem_snapshot.btrfs",
            "filesystem_snapshot.lvm_thin", "docker", "firecracker"]

CPU_MODEL = "Intel(R) Xeon(R) Platinum 8375C"
KVM_LS = ("ls", "-l", "/dev/kvm")
CPUINFO = ("cat", "--", "/proc/cpuinfo")
LVS = ("lvs", "--noheadings", "-o", "lv_attr")
ZFS = ("zfs", "list", "-H", "-t", "filesystem", "-o", "name")
DOCKER = ("docker", "info", "--format", "{{.ServerVersion}}")

# A Linux node with KVM, nested virtualisation on Intel, btrfs, an LVM thin pool and Docker.
LINUX_NESTED = {
    ("uname", "-m"): (0, "x86_64\n", ""),
    ("uname", "-r"): (0, "6.8.0-40-generic\n", ""),
    ("cat", "--", "/etc/os-release"): (0, 'NAME="Ubuntu"\nPRETTY_NAME="Ubuntu 24.04.1 LTS"\nVERSION_ID="24.04"\n', ""),
    KVM_LS: (0, "crw-rw-rw- 1 root kvm 10, 232 /dev/kvm\n", ""),
    ("cat", "--", "/sys/module/kvm_intel/parameters/nested"): (0, "1\n", ""),
    ("cat", "--", "/proc/meminfo"): (0, "MemTotal:       16000000 kB\nMemFree:          123456 kB\nMemAvailable:    8123456 kB\n", ""),
    ("getconf", "_NPROCESSORS_ONLN"): (0, "32\n", ""),
    ("cat", "--", "/proc/filesystems"): (0, "nodev\ttmpfs\n\text4\n\tbtrfs\n", ""),
    LVS: (0, "  twi-a-tz-- pool0-data\n  -wi-a----- vg-root\n", ""),
    DOCKER: (0, "27.1.1\n", ""),
    ("firecracker", "--version"): (0, "Firecracker v1.7.0\n", ""),
    CPUINFO: (0, "processor\t: 0\nmodel name\t: " + CPU_MODEL + "\n", ""),
}
WITHOUT_CPUINFO = {key: value for key, value in LINUX_NESTED.items() if key != CPUINFO}
KVM_MISSING = (2, "", "ls: cannot access '/dev/kvm': No such file or directory\n")
KVM_DENIED = (1, "", "ls: cannot open directory '/dev/kvm': Permission denied\n")


class ScriptedRunner:
    """Answers fixed commands from a table, then `sh -c` scripts by a substring of the script."""

    def __init__(self, table=None, scripts=None, default=(127, "", "not found")):
        self.table, self.scripts, self.default = dict(table or {}), list(scripts or []), default
        self.calls = []

    def __call__(self, argv):
        self.calls.append(list(argv))
        if tuple(argv) in self.table:
            return self.table[tuple(argv)]
        if argv[:2] == ["sh", "-c"]:
            for needle, answer in self.scripts:
                if needle in argv[2]:
                    return answer
        return self.default


def with_tools(*names, reflink=None, zfs=None, lvs=None):
    """(table, scripts) for the tool probes: which binaries `command -v` finds, and what the tests return."""
    table = {}
    if zfs is not None:
        table[ZFS] = zfs
    if lvs is not None:
        table[LVS] = lvs
    scripts = [("command -v " + name, (0, "present\n", "")) for name in names]
    scripts.append(("command -v", (0, "absent\n", "")))  # every binary not named above
    if reflink is not None:
        scripts.insert(0, ("cp --reflink=always", reflink))
    return table, scripts


def runner(base_table, tools):
    table, scripts = tools
    return ScriptedRunner({**dict(base_table or {}), **table}, scripts)


def leaves_of(value, prefix=""):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from leaves_of(item, prefix + "." + str(key) if prefix else str(key))
    else:
        yield prefix, value


def assert_consistent(case, result):
    """Every key is present, and `unknown` lists exactly the None leaves."""
    case.assertEqual(sorted(ALL_KEYS), sorted(key for key, _ in leaves_of(result) if key != "unknown"))
    case.assertEqual(sorted(key for key, value in leaves_of(result) if value is None and key != "unknown"), result["unknown"])


class StructureTests(unittest.TestCase):
    def test_every_key_is_always_present_and_unknown_matches_the_none_leaves(self):
        for probe_runner in (ScriptedRunner(), runner(LINUX_NESTED, with_tools("docker", "firecracker", "lvs", reflink=(0, "", "")))):
            assert_consistent(self, probe_host(probe_runner))

    def test_a_runner_that_knows_nothing_yields_all_unknown_and_no_false_or_zero(self):
        result = probe_host(ScriptedRunner())
        assert_consistent(self, result)
        self.assertEqual(sorted(ALL_KEYS), result["unknown"])
        values = [value for key, value in leaves_of(result) if key != "unknown"]
        self.assertTrue(all(value is None for value in values), "unknown must not become False, 0 or ''")

    def test_a_runner_that_raises_or_returns_rubbish_is_unknown_not_a_crash(self):
        class Raising:
            def __call__(self, argv):
                raise OSError("ssh connection closed")

        assert_consistent(self, probe_host(Raising()))
        self.assertEqual(sorted(ALL_KEYS), probe_host(Raising())["unknown"])
        assert_consistent(self, probe_host(lambda argv: (True, None, None)))
        partial = ScriptedRunner({("uname", "-m"): (False, "x86_64", "")})
        self.assertIn("arch", probe_host(partial)["unknown"])


class DeterminedValuesTests(unittest.TestCase):
    def test_linux_host_with_nested_kvm_reports_everything(self):
        result = probe_host(runner(LINUX_NESTED, with_tools("docker", "firecracker", "lvs", reflink=(0, "", ""))))
        assert_consistent(self, result)
        self.assertEqual([], result["unknown"])
        self.assertEqual({"arch": "x86_64", "kernel": "6.8.0-40-generic", "os": "Ubuntu 24.04.1 LTS",
                          "kvm": {"present": True, "nested": True}, "memory_available_bytes": 8123456 * 1024, "cpu_cores": 32,
                          "filesystem_snapshot": {"reflink": True, "zfs": False, "btrfs": True, "lvm_thin": True},
                          "docker": True, "firecracker": True}, {k: v for k, v in result.items() if k != "unknown"})

    def test_host_without_dev_kvm_reports_absent_not_unknown_and_nested_false(self):
        result = probe_host(ScriptedRunner({**LINUX_NESTED, KVM_LS: KVM_MISSING}))
        self.assertIs(result["kvm"]["present"], False)
        self.assertIs(result["kvm"]["nested"], False, "no KVM at all means nested KVM is definitely unavailable")
        self.assertNotIn("kvm.present", result["unknown"])
        self.assertNotIn("kvm.nested", result["unknown"])
        assert_consistent(self, result)

    def test_nested_parameter_values(self):
        for raw, expected in (("Y\n", True), ("1\n", True), ("N\n", False), ("0\n", False), ("garbage\n", None)):
            table = {**LINUX_NESTED, ("cat", "--", "/sys/module/kvm_intel/parameters/nested"): (0, raw, "")}
            result = probe_host(ScriptedRunner(table))
            self.assertIs(expected, result["kvm"]["nested"], raw)
            self.assertEqual(expected is None, "kvm.nested" in result["unknown"], raw)

    def test_amd_nested_parameter_is_read_on_an_amd_host(self):
        table = {("uname", "-m"): (0, "aarch64\n", ""), KVM_LS: (0, "crw-rw-rw- 1 root kvm 10, 232 /dev/kvm\n", ""),
                 ("cat", "--", "/sys/module/kvm_amd/parameters/nested"): (0, "N\n", "")}
        self.assertIs(probe_host(ScriptedRunner(table))["kvm"]["nested"], False)

    def test_permission_denied_on_kvm_is_unknown_not_absent(self):
        result = probe_host(ScriptedRunner({**LINUX_NESTED, KVM_LS: KVM_DENIED}))
        self.assertIsNone(result["kvm"]["present"])
        self.assertIsNone(result["kvm"]["nested"])
        self.assertIn("kvm.present", result["unknown"])
        assert_consistent(self, result)

    def test_amd64_and_arm64_are_normalised(self):
        for raw, expected in (("amd64", "x86_64"), ("x86_64", "x86_64"), ("arm64", "aarch64"), ("aarch64", "aarch64"), ("riscv64", "riscv64")):
            self.assertEqual(expected, probe_host(ScriptedRunner({("uname", "-m"): (0, raw + "\n", "")}))["arch"])

    def test_memory_is_parsed_from_memavailable_in_bytes(self):
        table = {("cat", "--", "/proc/meminfo"): (0, "MemTotal: 100 kB\nMemFree: 1 kB\n", "")}
        self.assertIsNone(probe_host(ScriptedRunner(table))["memory_available_bytes"], "MemFree is not MemAvailable")
        self.assertEqual(8123456 * 1024, probe_host(ScriptedRunner(LINUX_NESTED))["memory_available_bytes"])

    def test_tools_absent_are_false_present_but_failing_are_false_and_undeterminable_are_unknown(self):
        absent = probe_host(runner(LINUX_NESTED, with_tools()))
        for key in ("docker", "firecracker"):
            self.assertIs(absent[key], False, key)
        self.assertIs(absent["filesystem_snapshot"]["zfs"], False)
        self.assertIs(absent["filesystem_snapshot"]["lvm_thin"], False)
        for key in ("docker", "firecracker", "filesystem_snapshot.zfs", "filesystem_snapshot.lvm_thin"):
            self.assertNotIn(key, absent["unknown"])

        failing = probe_host(runner({**LINUX_NESTED, DOCKER: (1, "", "Cannot connect to the Docker daemon")}, with_tools("docker")))
        self.assertIs(failing["docker"], False, "binary present, daemon unreachable")
        self.assertNotIn("docker", failing["unknown"])

        nosh = probe_host(ScriptedRunner({("sh", "-c", "anything"): (127, "", "")}, [("command -v", (127, "", ""))]))
        self.assertIsNone(nosh["docker"], "cannot even ask the shell")
        self.assertIn("docker", nosh["unknown"])
        assert_consistent(self, nosh)

    def test_storage_capabilities_distinguish_absent_failing_and_present(self):
        zfs_ok = probe_host(runner({}, with_tools("zfs", zfs=(0, "rpool/data\n", ""))))
        zfs_empty = probe_host(runner({}, with_tools("zfs", zfs=(0, "", ""))))
        zfs_denied = probe_host(runner({}, with_tools("zfs", zfs=(1, "", "Permission denied"))))
        self.assertIs(zfs_ok["filesystem_snapshot"]["zfs"], True)
        self.assertIs(zfs_empty["filesystem_snapshot"]["zfs"], False)
        self.assertIsNone(zfs_denied["filesystem_snapshot"]["zfs"])
        self.assertIn("filesystem_snapshot.zfs", zfs_denied["unknown"])

        no_pool = probe_host(runner({}, with_tools("lvs", lvs=(0, "  -wi-a----- vg-root\n", ""))))
        self.assertIs(no_pool["filesystem_snapshot"]["lvm_thin"], False, "lvs ran, there is no thin pool")
        lvs_denied = probe_host(runner({}, with_tools("lvs", lvs=(5, "", "Permission denied"))))
        self.assertIsNone(lvs_denied["filesystem_snapshot"]["lvm_thin"])

        ext4_only = probe_host(ScriptedRunner({("cat", "--", "/proc/filesystems"): (0, "\text4\n", "")}))
        self.assertIs(ext4_only["filesystem_snapshot"]["btrfs"], False)
        self.assertIsNone(probe_host(ScriptedRunner({("cat", "--", "/proc/filesystems"): (1, "", "denied")}))["filesystem_snapshot"]["btrfs"])

    def test_reflink_test_outcomes(self):
        def reflink(answer, **options):
            return probe_host(runner({}, with_tools("cp", reflink=answer)), **options)["filesystem_snapshot"]["reflink"]

        self.assertIs(reflink((0, "", "")), True)
        self.assertIs(reflink((1, "", "cp: failed to clone '...': Operation not supported\n")), False, "the filesystem refused")
        self.assertIsNone(reflink((1, "", "cp: illegal option -- -\nusage: cp ...\n")), "this cp cannot be asked")
        self.assertIsNone(reflink((1, "", "cp: /x/b: Permission denied\n")), "not a filesystem answer we understand")
        self.assertIsNone(reflink((127, "", "sh: not found\n")), "sh itself did not run")
        self.assertIsNone(reflink((125, "", "")), "no scratch directory")
        result = probe_host(runner({}, with_tools("cp", reflink=(125, "", ""))), reflink_dir="/nonexistent")
        self.assertIsNone(result["filesystem_snapshot"]["reflink"])
        self.assertIn("filesystem_snapshot.reflink", result["unknown"])

    def test_the_reflink_test_writes_only_inside_the_directory_it_was_given(self):
        seen = ScriptedRunner({}, with_tools("cp", reflink=(0, "", ""))[1])
        probe_host(seen, reflink_dir="/data/probe")
        scripts = [argv[2] for argv in seen.calls if argv[:2] == ["sh", "-c"] and "reflink" in argv[2]]
        self.assertEqual(1, len(scripts))
        self.assertIn("mktemp -d '/data/probe/rsi-reflink.XXXXXX'", scripts[0])
        self.assertIn("rm -rf", scripts[0], "the scratch directory is removed")

    def test_os_falls_back_to_uname_o_then_unknown(self):
        self.assertEqual("Fedora Linux 41", probe_host(ScriptedRunner({("cat", "--", "/etc/os-release"): (0, "PRETTY_NAME=Fedora Linux 41\n", "")}))["os"])
        self.assertEqual("GNU/Linux", probe_host(ScriptedRunner({("uname", "-o"): (0, "GNU/Linux\n", "")}))["os"])
        self.assertIsNone(probe_host(ScriptedRunner())["os"])


class IdentityTests(unittest.TestCase):
    def test_identity_has_the_three_facts_and_a_digest_over_them(self):
        identity = host_identity(ScriptedRunner(LINUX_NESTED))
        self.assertEqual({"arch": "x86_64", "kernel": "6.8.0-40-generic", "cpu_model": CPU_MODEL}, {k: identity[k] for k in ("arch", "kernel", "cpu_model")})
        self.assertEqual(64, len(identity["digest"]))
        other = host_identity(ScriptedRunner({**LINUX_NESTED, ("uname", "-r"): (0, "6.8.0-41-generic\n", "")}))
        self.assertNotEqual(identity["digest"], other["digest"], "a kernel update changes the identity")
        self.assertEqual(identity["digest"], host_identity(ScriptedRunner(LINUX_NESTED))["digest"], "the digest is deterministic")

    def test_unknown_parts_are_none_and_cannot_be_required(self):
        identity = host_identity(ScriptedRunner())
        self.assertEqual({"arch", "kernel", "cpu_model"}, {key for key in ("arch", "kernel", "cpu_model") if identity[key] is None})
        with self.assertRaisesRegex(SandboxError, r"identity unknown \(arch, kernel, cpu_model\)"):
            require_host_identity(identity)
        unreadable = host_identity(ScriptedRunner(WITHOUT_CPUINFO))
        self.assertIsNone(unreadable["cpu_model"])
        with self.assertRaisesRegex(SandboxError, r"snapshot host identity unknown \(cpu_model\)"):
            require_host_identity(unreadable, "snapshot host")
        complete = host_identity(ScriptedRunner(LINUX_NESTED))
        self.assertEqual(complete, require_host_identity(complete), "a complete identity is returned unchanged")

    def test_arm64_cpu_model_falls_back_to_implementer_and_part(self):
        cpuinfo = (0, "processor\t: 0\nCPU implementer\t: 0x41\nCPU part\t: 0xd0c\nCPU variant\t: 0x3\nCPU revision\t: 0\n", "")
        identity = host_identity(ScriptedRunner({CPUINFO: cpuinfo}))
        self.assertEqual("cpu implementer=0x41 cpu part=0xd0c cpu variant=0x3 cpu revision=0", identity["cpu_model"])

    def test_real_run_on_this_machine_keeps_the_invariants(self):
        # The only tests that execute real probe commands. They assert structure and honesty, not values:
        # this dev box is macOS without Docker or KVM, so most facts are unknown here.
        assert_consistent(self, probe_host())
        identity = host_identity()
        self.assertEqual({"arch", "kernel", "cpu_model", "digest"}, set(identity))
        self.assertEqual(64, len(identity["digest"]))
        self.assertEqual(0, inventory.default_runner(["sh", "-c", "exit 0"])[0])
        self.assertEqual(127, inventory.default_runner(["rsi-no-such-binary-xyz"])[0])


if __name__ == "__main__":
    unittest.main()
