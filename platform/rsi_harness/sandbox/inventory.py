#!/usr/bin/env python3
"""Probe what the host can do: KVM, nested virtualisation, architecture, storage snapshots.

Scope: facts a sandbox scheduler and the Firecracker provider need before they
trust a node. `probe_host()` returns one JSON-serialisable dict; `host_identity()`
returns the three facts a Firecracker snapshot is tied to.

Honesty rule for this module: every value the probe could not determine is None
and its dotted key is listed under `unknown`. Unknown is never turned into False
or 0. False means the probe ran and got a definite negative.

What counts as determined:
- A tool that `command -v` reports absent is False for "is it available". If `sh`
  itself cannot run, or answers something unexpected, that is None.
- A capability test (reflink, zfs datasets, thin pools, docker daemon) is True
  when it succeeds, False when the tool exists and the test definitely fails,
  None when the tool errors in a way that does not prove absence (permissions,
  unparseable output).
- `/dev/kvm` is False only for "No such file"; a permission error is None.

Limitations: `runner` is injectable `(argv) -> (rc, stdout, stderr)` so the same
code can be pointed at a remote node over SSH. Only the default local runner has
been executed, on macOS without Docker or KVM, where it mostly reports unknown.
On this box reflink is None: macOS `cp` has no `--reflink`, so the question
cannot be asked. That says nothing either way about APFS clone support.
"""
from __future__ import annotations

import re
import subprocess
import tempfile

from ..core.errors import SandboxError
from ..core.io import digest
from .reasons import ACQUIRE_FAILED

PROBE_TIMEOUT_S = 10.0
_KVM_DEVICE = "/dev/kvm"
_NESTED_PARAMS = ("/sys/module/kvm_intel/parameters/nested", "/sys/module/kvm_amd/parameters/nested")


def default_runner(argv, timeout_s: float = PROBE_TIMEOUT_S):
    """Run locally without a shell. Returns (returncode, stdout, stderr) as text."""
    try:
        done = subprocess.run([str(item) for item in argv], capture_output=True, timeout=timeout_s, check=False)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return 127, "", type(exc).__name__
    return done.returncode, done.stdout.decode("utf-8", errors="replace"), done.stderr.decode("utf-8", errors="replace")


def _run(runner, argv) -> tuple[bool, int, str, str]:
    try:
        rc, out, err = runner(list(argv))
    except Exception:
        return False, 127, "", ""
    if isinstance(rc, bool) or not isinstance(rc, int):
        return False, 127, "", ""
    return True, rc, out if isinstance(out, str) else "", err if isinstance(err, str) else ""


def _read(runner, path: str) -> str | None:
    ran, rc, out, _ = _run(runner, ["cat", "--", path])
    return out if ran and rc == 0 else None


def _present(runner, name: str) -> bool | None:
    script = "command -v " + name + " >/dev/null 2>&1 && echo present || echo absent"
    ran, rc, out, _ = _run(runner, ["sh", "-c", script])
    answer = out.strip()
    if not ran or rc != 0 or answer not in ("present", "absent"):
        return None
    return answer == "present"


def _normalise_arch(machine: str) -> str:
    return {"amd64": "x86_64", "arm64": "aarch64"}.get(machine.lower(), machine.lower())


def _kvm_present(runner) -> bool | None:
    ran, rc, _, err = _run(runner, ["ls", "-l", _KVM_DEVICE])
    if not ran:
        return None
    if rc == 0:
        return True
    # `ls` exits 2 when the file does not exist, 1 for other problems (e.g. permission).
    return False if rc == 2 and "no such file" in err.lower() else None


def _nested(runner, kvm_present) -> bool | None:
    if kvm_present is False:
        return False  # no KVM at all, so nested KVM is definitely unavailable
    if kvm_present is None:
        return None
    for path in _NESTED_PARAMS:
        value = _read(runner, path)
        if value is None:
            continue
        value = value.strip().lower()
        if value in ("y", "1"):
            return True
        if value in ("n", "0"):
            return False
    return None  # e.g. arm64 hosts expose no such parameter


def _memory_available(runner) -> int | None:
    info = _read(runner, "/proc/meminfo")
    if info is None:
        return None
    match = re.search(r"^MemAvailable:\s+(\d+)\s+kB", info, re.MULTILINE)
    return int(match.group(1)) * 1024 if match else None


def _cpu_cores(runner) -> int | None:
    ran, rc, out, _ = _run(runner, ["getconf", "_NPROCESSORS_ONLN"])
    if not ran or rc != 0 or not out.strip().isdigit() or int(out.strip()) < 1:
        return None
    return int(out.strip())


def _os_name(runner) -> str | None:
    release = _read(runner, "/etc/os-release")
    if release is not None:
        match = re.search(r'^PRETTY_NAME="?([^"\n]+)"?', release, re.MULTILINE)
        if match:
            return match.group(1).strip()
    ran, rc, out, _ = _run(runner, ["uname", "-o"])
    return out.strip() if ran and rc == 0 and out.strip() else None


def _reflink(runner, directory) -> bool | None:
    """Actually clone a file with `cp --reflink=always`; never falls back to a plain copy.

    True only when the clone succeeded. False only when `cp` ran and the clone was
    refused for a filesystem reason. None for every other outcome: the scratch
    directory could not be made (125), `sh` or `cp` itself could not run (126,
    127), this `cp` has no `--reflink` option, or the message is not understood.
    """
    directory = str(directory) if directory else tempfile.gettempdir()
    base = "d=$(mktemp -d '" + directory.rstrip("/") + "/rsi-reflink.XXXXXX') || exit 125\n"
    # cp's stdout is redirected to stderr so that the message always arrives in `err`.
    script = (base + "echo x > \"$d/a\" || exit 125\n" + "cp --reflink=always \"$d/a\" \"$d/b\" 1>&2\n"
              "rc=$?\nrm -rf \"$d\"\nexit $rc\n")
    ran, rc, out, err = _run(runner, ["sh", "-c", script])
    if not ran:
        return None
    if rc == 0:
        return True
    if rc in (125, 126, 127):
        return None
    lowered = (err + out).lower()
    # An unrecognised option means this `cp` cannot be asked, not that the filesystem refused.
    if "illegal option" in lowered or "unrecognized option" in lowered or "invalid option" in lowered or "usage:" in lowered:
        return None
    if "not supported" in lowered or "invalid argument" in lowered or "cross-device" in lowered:
        return False
    return None


def _zfs(runner) -> bool | None:
    if _present(runner, "zfs") is False:
        return False
    ran, rc, out, _ = _run(runner, ["zfs", "list", "-H", "-t", "filesystem", "-o", "name"])
    if not ran or rc != 0:
        return None
    return any(line.strip() for line in out.splitlines())


def _btrfs(runner) -> bool | None:
    filesystems = _read(runner, "/proc/filesystems")
    return None if filesystems is None else bool(re.search(r"^\s*btrfs\s*$", filesystems, re.MULTILINE))


def _lvm_thin(runner) -> bool | None:
    if _present(runner, "lvs") is False:
        return False
    ran, rc, out, _ = _run(runner, ["lvs", "--noheadings", "-o", "lv_attr"])
    if not ran or rc != 0:
        return None
    return any(line.strip().startswith("t") and line.strip()[1:2] == "w" for line in out.splitlines())


def _tool_works(runner, name: str, argv) -> bool | None:
    present = _present(runner, name)
    if present is not None and not present:
        return False
    if present is None:
        return None
    ran, rc, _, _ = _run(runner, argv)
    return None if not ran else rc == 0


def _cpu_model(runner) -> str | None:
    info = _read(runner, "/proc/cpuinfo")
    if info is None:
        return None
    fields: dict[str, str] = {}
    for line in info.splitlines():
        key, sep, value = line.partition(":")
        key, value = key.strip().lower(), value.strip()
        if sep and value and key not in fields:
            fields[key] = value
    if "model name" in fields:
        return fields["model name"]
    parts = [key + "=" + fields[key] for key in ("cpu implementer", "cpu part", "cpu variant", "cpu revision") if key in fields]
    return " ".join(parts) or None


def _mark_unknown(value, prefix: str, unknown: list[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            _mark_unknown(item, prefix + "." + str(key) if prefix else str(key), unknown)
    elif value is None:
        unknown.append(prefix)


def host_identity(runner=None) -> dict:
    """The host facts a snapshot may only be restored on: arch, kernel, cpu_model, plus their digest.

    Any of the three may be None when it could not be read; the digest then covers
    the None and a provider must treat the identity as unusable, never as a match.
    """
    runner = runner or default_runner
    ran, rc, out, _ = _run(runner, ["uname", "-m"])
    arch = _normalise_arch(out.strip()) if ran and rc == 0 and out.strip() else None
    ran, rc, out, _ = _run(runner, ["uname", "-r"])
    kernel = out.strip() if ran and rc == 0 and out.strip() else None
    identity = {"arch": arch, "kernel": kernel, "cpu_model": _cpu_model(runner)}
    return {**identity, "digest": digest(identity)}


def probe_host(runner=None, reflink_dir=None) -> dict:
    """Probe the host. `runner` defaults to local subprocess; `reflink_dir` is where the clone test runs."""
    runner = runner or default_runner
    result: dict = {"arch": None, "kernel": None, "os": None}
    ran, rc, out, _ = _run(runner, ["uname", "-m"])
    if ran and rc == 0 and out.strip():
        result["arch"] = _normalise_arch(out.strip())
    ran, rc, out, _ = _run(runner, ["uname", "-r"])
    if ran and rc == 0 and out.strip():
        result["kernel"] = out.strip()
    result["os"] = _os_name(runner)
    kvm = _kvm_present(runner)
    result["kvm"] = {"present": kvm, "nested": _nested(runner, kvm)}
    result["memory_available_bytes"] = _memory_available(runner)
    result["cpu_cores"] = _cpu_cores(runner)
    result["filesystem_snapshot"] = {"reflink": _reflink(runner, reflink_dir), "zfs": _zfs(runner),
                                     "btrfs": _btrfs(runner), "lvm_thin": _lvm_thin(runner)}
    result["docker"] = _tool_works(runner, "docker", ["docker", "info", "--format", "{{.ServerVersion}}"])
    result["firecracker"] = _tool_works(runner, "firecracker", ["firecracker", "--version"])
    unknown: list[str] = []
    _mark_unknown(result, "", unknown)
    result["unknown"] = sorted(unknown)
    return result


def require_host_identity(identity: dict, label: str = "host") -> dict:
    """Refuse an identity that has an unknown part; snapshots must not rest on guesses."""
    missing = [key for key in ("arch", "kernel", "cpu_model") if not identity.get(key)]
    if missing:
        raise SandboxError(label + " identity unknown (" + ", ".join(missing) + "); cannot judge snapshot compatibility",
                           ACQUIRE_FAILED)
    return identity
