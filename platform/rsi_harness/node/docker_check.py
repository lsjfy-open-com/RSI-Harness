#!/usr/bin/env python3
"""Node check: the Docker provider against a real RSI-Infra v0.4.1 platform and a real Docker daemon.

STATE = "已在节点上验证 (Docker, 2026-11-30)": passed once on a GitHub-hosted x86 runner against the
real RSI-Infra v0.4.1 platform and Docker 29.4.2, with the blind fixture as the workload. Numbers in
STATUS.md and research/notes/cloud-test-resources.md §0.1. Not verified: a model, a VM, arm.

Each check runs on its own; one failing does not stop the others, and the report lists every one:
  lifecycle    acquire -> exec -> destroy. The platform must confirm the reclaim.
  probe_gate   a matching probe passes; a mismatching one fails with reason "probe_failed", and
               the sandbox it ran in is destroyed and confirmed.
  exec_limits  a command that overruns its timeout comes back as `timed_out`, not raised; output
               above the platform's 1 MiB cap comes back as `truncated`.
  isolation    a file written in one sandbox is not visible in another held at the same time.
  rollout      one telecom rollout through `runner.SandboxedWorkload`, with the guest image built
               from `recipes/guest/Dockerfile`. Its output and trace must equal what the same
               fixture produces in-process on the host.
  timing       N sequential cycles. The platform's creation time (`timings_s.total`) and one exec
               are reported as min / median / p90 / max, with the raw values.
  concurrency  M sandboxes held at once, each exec'd and destroyed; every reclaim must be confirmed.
  leftovers    independent of what the platform claims: `docker ps -a`, `docker volume ls` and the
               workspace directory must hold nothing named after the project.

What this does not measure: a model, a VM, a real harness. The creation time of a container is
not a "restore time": Docker has no snapshot, this provider is L1/L2 only. The numbers say how
long it takes to get a container from one small image on one hosted runner, nothing more.

It must run as root (effective uid 0), because the real platform refuses mutations otherwise.
`sudo` is acceptable here and only here: this is a verification job on a throwaway node. Nothing
in the evolution loop runs this way.

Usage (on the node, from platform/):
  sudo -E env PATH="$PATH" PYTHONPATH=. .venv/bin/python -m rsi_harness.node.docker_check \\
      --platform-dir <dir containing sandbox_platform/> --state-root /tmp/rsi-node \\
      --image rsi-node-telecom:local --dataset <dir with telecom.sqlite>
Exit status: 0 every check passed; 1 at least one failed (the report is on stdout); 2 refused.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time

from ..core.bundles import EnvBundle
from ..core.errors import SandboxError
from ..core.io import digest_bytes, digest_file
from ..runner.sandboxed import SandboxedWorkload
from ..runner.workload import public_task
from ..sandbox.docker import DockerProvider
from ..sandbox.provider import restore_and_probe
from ..workloads.telecom_nlq.workload import TelecomNlqWorkload
from .guest_runner import CLIENT_NAME, BlindClient
from .platform_config import SAFETY_FLOOR_BYTES, build_platform_config

STATE = "已在节点上验证 (Docker, 2026-11-30)"

PROJECT = "rsi-node"
GUEST_DB = "/opt/rsi/data/telecom.sqlite"
GUEST_WORKDIR = "/work"
GUEST_RUNNER_ARGV = ["python3", "-m", "rsi_harness.node.guest_runner", "--workspace", GUEST_WORKDIR, "--db", GUEST_DB]
DATABASE_NAME = "telecom.sqlite"

_OK_ARGV = ["sh", "-c", "echo ok"]
# The platform kills the container after an exec timeout, so this check never shares a sandbox.
_TIMEOUT_ARGV = ["sh", "-c", "sleep 60"]
_BIG_ARGV = ["sh", "-c", "head -c 3000000 /dev/zero | tr '\\0' x"]
_WRITE_ARGV = ["sh", "-c", "echo isolated > marker"]
_ABSENT_ARGV = ["sh", "-c", "test ! -e marker"]
_READ_ARGV = ["sh", "-c", "cat marker"]

CHECK_ORDER = ("lifecycle", "probe_gate", "exec_limits", "isolation", "rollout", "timing", "concurrency", "leftovers")


class _CheckFailed(Exception):
    """A check's own verdict. Anything else that escapes a check is reported with its type."""


def _expect(condition, message: str) -> None:
    if not condition:
        raise _CheckFailed(message)


def _describe(exc: BaseException) -> str:
    text = type(exc).__name__ + ": " + str(exc)
    if isinstance(exc, SandboxError):
        text = "SandboxError[reason=" + str(exc.reason) + ", detail=" + json.dumps(exc.detail, sort_keys=True) + "] " + str(exc)
    return text


def summarize(values) -> dict:
    """min / median / p90 / max / mean over the numbers in `values`; None means "not measured"."""
    numbers = sorted(float(value) for value in values if isinstance(value, (int, float)) and not isinstance(value, bool)
                     and math.isfinite(value))
    if not numbers:
        return {"n": 0, "min": None, "median": None, "p90": None, "max": None, "mean": None}
    p90 = numbers[max(0, math.ceil(0.9 * len(numbers)) - 1)]
    return {"n": len(numbers), "min": round(numbers[0], 6), "median": round(statistics_median(numbers), 6),
            "p90": round(p90, 6), "max": round(numbers[-1], 6),
            "mean": round(sum(numbers) / len(numbers), 6)}


def statistics_median(numbers):
    middle, odd = divmod(len(numbers), 2)
    return float(numbers[middle]) if odd else (numbers[middle - 1] + numbers[middle]) / 2


def strip_latency(trace: list) -> list:
    """A trace without the fields that differ between two runs of the same rollout."""
    return [{key: value for key, value in event.items() if key not in ("latency_s",)} for event in trace]


# ---- environment ------------------------------------------------------------------------------------
def guest_env(image: str, image_digest: str, db_sha256: str) -> EnvBundle:
    """The EnvBundle for the guest image. Its probe is the digest of the baked database: an image
    built without the data, or with a different one, fails the gate instead of reaching a rollout."""
    probe_argv = ["python3", "-c", "import hashlib; print(hashlib.sha256(open(" + repr(GUEST_DB) + ", 'rb').read()).hexdigest())"]
    return EnvBundle.from_dict({
        "schema_version": 1, "kind": "env", "id": "telecom-node", "version": "1", "provider": "docker",
        "template": {"kind": "image", "digest": image_digest, "image": image},
        "recovery_level": "L2", "data": [],
        "probe": [{"argv": probe_argv, "stdout_sha256": digest_bytes((db_sha256 + "\n").encode("ascii"))}],
        "resources": {"cpu_cores": 1, "memory_bytes": 268435456}, "network": "none", "ttl_s": 1800,
        "meta": {"workdir": GUEST_WORKDIR}})


def docker_cli(argv: list[str], timeout_s: float = 60) -> str:
    """Run the `docker` CLI directly, bypassing the platform: what the independent checks rely on."""
    done = subprocess.run(["docker", *argv], capture_output=True, text=True, timeout=timeout_s, check=False)
    if done.returncode != 0:
        raise RuntimeError("docker " + " ".join(argv) + " failed: " + done.stderr.strip()[:400])
    return done.stdout


def leftovers(project: str, workspace_root, run=None) -> dict:
    """What is named after `project` on the daemon, and what is left in the workspace root."""
    run = run or docker_cli
    prefix = project + "-"
    containers = [name for name in run(["ps", "-a", "--format", "{{.Names}}"]).split() if name.startswith(prefix)]
    volumes = [name for name in run(["volume", "ls", "--format", "{{.Name}}"]).split() if name.startswith(prefix)]
    root = Path(workspace_root)
    workspaces = sorted(entry.name for entry in root.iterdir()) if root.is_dir() else []
    return {"containers": containers, "volumes": volumes, "workspaces": workspaces}


# ---- the checks -------------------------------------------------------------------------------------
def _timings(provider, sandbox) -> dict | None:
    """The platform's own breakdown for this sandbox, if it reports one."""
    info = provider.inspect(sandbox)
    timings = info.get("timings_s") if isinstance(info, dict) else None
    return {key: round(value, 6) for key, value in timings.items() if isinstance(value, (int, float))} if isinstance(timings, dict) else None


def _cycle(provider, env, argv, timeout_s):
    """acquire -> exec -> destroy. Returns the facts; raises whatever the provider raised."""
    sandbox = provider.acquire(env)
    started = time.monotonic()
    try:
        result = sandbox.exec(argv, timeout_s=timeout_s)
        timings = _timings(provider, sandbox)
    finally:
        cleanup = sandbox.destroy()
    return {"sandbox": sandbox, "result": result, "timings": timings, "cleanup": cleanup,
            "destroy_s": round(time.monotonic() - started, 6)}


def check_lifecycle(provider, env) -> dict:
    cycle = _cycle(provider, env, _OK_ARGV, 30)
    result, cleanup = cycle["result"], cycle["cleanup"]
    _expect(result.returncode == 0 and result.stdout == "ok\n" and not result.timed_out and not result.truncated,
            "exec did not return ok: returncode=" + str(result.returncode) + " timed_out=" + str(result.timed_out)
            + " truncated=" + str(result.truncated) + " stderr=" + result.stderr[:200])
    _expect(cleanup.get("cleanup_verified") is True, "the platform did not confirm the reclaim: " + json.dumps(cleanup))
    return {"restore_s": cycle["sandbox"].restore_s, "exec_duration_s": result.duration_s, "destroy_wall_s": cycle["destroy_s"],
            "platform_timings_s": cycle["timings"], "cleanup": cleanup, "level": cycle["sandbox"].level.code}


def check_probe_gate(provider, env) -> dict:
    passed = restore_and_probe(provider, env, probe_timeout_s=60)
    try:
        _expect(len(passed.checks) == len(env.probe) and all(check["passed"] for check in passed.checks),
                "the gate returned a sandbox whose probe checks did not all pass")
        accepted = passed.to_dict()
    finally:
        accepted_cleanup = passed.sandbox.destroy()
    _expect(accepted_cleanup.get("cleanup_verified") is True, "reclaim after a passing probe was not confirmed")

    # `echo ok` cannot print "not-ok": this probe matches only if the gate compares nothing.
    wrong = EnvBundle.from_dict({**env.to_dict(), "probe": [{"argv": _OK_ARGV, "stdout_sha256": digest_bytes(b"not-ok\n")}]})
    held, refused = None, None
    try:
        held = restore_and_probe(provider, wrong, probe_timeout_s=60)
    except SandboxError as exc:
        refused = {"reason": exc.reason,
                   "cleanup_verified": exc.detail.get("cleanup_verified") if isinstance(exc.detail, dict) else None,
                   "message": str(exc)[:300]}
    if held is not None:
        held.sandbox.destroy()
        raise _CheckFailed("a probe whose stdout digest cannot match was accepted")
    _expect(refused["reason"] == "probe_failed", "a mismatching probe failed with reason " + str(refused["reason"]))
    _expect(refused["cleanup_verified"] is True, "the sandbox that failed its probe was not confirmed destroyed")
    return {"accepted": accepted, "refused": refused}


def check_exec_limits(provider, env) -> dict:
    slow = _cycle(provider, env, _TIMEOUT_ARGV, 2)
    _expect(slow["result"].timed_out, "a command that overran its timeout was not reported as timed_out (returncode="
            + str(slow["result"].returncode) + ")")
    big = _cycle(provider, env, _BIG_ARGV, 60)
    _expect(big["result"].truncated, "output above the platform's cap was not reported as truncated ("
            + str(len(big["result"].stdout)) + " bytes came back)")
    return {"timeout": {"timed_out": slow["result"].timed_out, "returncode": slow["result"].returncode,
                        "exec_duration_s": slow["result"].duration_s, "cleanup": slow["cleanup"]},
            "truncation": {"truncated": big["result"].truncated, "returncode": big["result"].returncode,
                           "stdout_bytes": len(big["result"].stdout), "stderr_bytes": len(big["result"].stderr),
                           "cleanup": big["cleanup"]}}


def check_isolation(provider, env) -> dict:
    first, second, cleanups = provider.acquire(env), None, []
    try:
        second = provider.acquire(env)
        written = first.exec(_WRITE_ARGV, timeout_s=30)
        _expect(written.returncode == 0, "could not write a marker in the first sandbox: " + written.stderr[:200])
        own = first.exec(_READ_ARGV, timeout_s=30)
        _expect(own.stdout == "isolated\n", "the marker is not readable in the sandbox that wrote it")
        other = second.exec(_ABSENT_ARGV, timeout_s=30)
        _expect(other.returncode == 0, "a file written in one sandbox is visible in another (returncode=" + str(other.returncode) + ")")
    finally:
        for sandbox in (first, second):
            if sandbox is not None:
                cleanups.append(sandbox.destroy())
    _expect(all(cleanup.get("cleanup_verified") is True for cleanup in cleanups), "a reclaim was not confirmed")
    return {"sandboxes": 2, "marker_visible_in_the_other": False, "cleanups_verified": True}


def check_rollout(provider, env, workload, runner_argv) -> dict:
    task = workload.tasks()[0]
    files = workload.baseline_files()
    reference_trace, reference_output = workload.run(public_task(task), files, BlindClient(), CLIENT_NAME, 0)
    sandboxed = SandboxedWorkload(workload, provider, env, runner_argv, exec_timeout_s=180)
    started = time.monotonic()
    trace, output = sandboxed.run(task, files, None, CLIENT_NAME, 0)
    wall_s = time.monotonic() - started
    info = sandboxed.pop_cleanup() or {}
    _expect(output == reference_output, "the sandboxed output differs from the in-process output")
    _expect(strip_latency(trace) == strip_latency(reference_trace), "the sandboxed trace differs from the in-process trace")
    _expect(info.get("cleanup_verified") is True, "the rollout's sandbox was not confirmed destroyed: " + json.dumps(info, default=str)[:400])
    probe = info.get("probe") or {}
    return {"task_id": task.task_id, "trace_events": len(trace), "wall_s": round(wall_s, 3),
            "restore_s": info.get("restore_s"), "probe_checks": len(probe.get("checks", [])) if isinstance(probe, dict) else None,
            "probe_gate": info.get("probe_gate"), "cleanup_verified": info.get("cleanup_verified"),
            "output_equal_to_in_process": True, "scores": workload.evaluate_task(task, output)}


def check_timing(provider, env, repeat: int) -> dict:
    restore, exec_s, breakdown = [], [], {}
    for _ in range(repeat):
        cycle = _cycle(provider, env, _OK_ARGV, 30)
        _expect(cycle["result"].returncode == 0, "exec failed during the timing loop")
        _expect(cycle["cleanup"].get("cleanup_verified") is True, "a reclaim was not confirmed during the timing loop")
        restore.append(cycle["sandbox"].restore_s)
        exec_s.append(cycle["result"].duration_s)
        for key, value in (cycle["timings"] or {}).items():
            breakdown.setdefault(key, []).append(value)
    return {"cycles": repeat, "create_s": summarize(restore), "exec_s": summarize(exec_s), "raw_create_s": restore,
            "raw_exec_s": exec_s, "platform_breakdown_median_s": {key: round(statistics_median(values), 6) for key, values in sorted(breakdown.items())}}


def check_concurrency(provider, env, concurrency: int) -> dict:
    def one(_index):
        try:
            cycle = _cycle(provider, env, _OK_ARGV, 60)
            return {"ok": cycle["result"].returncode == 0 and cycle["cleanup"].get("cleanup_verified") is True,
                    "restore_s": cycle["sandbox"].restore_s, "error": None}
        except Exception as exc:  # every thread reports; nothing is swallowed
            return {"ok": False, "restore_s": None, "error": _describe(exc)}
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        outcomes = list(pool.map(one, range(concurrency)))
    wall_s = time.monotonic() - started
    errors = [outcome["error"] for outcome in outcomes if outcome["error"]]
    _expect(not errors, str(len(errors)) + " of " + str(concurrency) + " concurrent cycles failed; first: " + (errors[0] if errors else ""))
    _expect(all(outcome["ok"] for outcome in outcomes), "a concurrent cycle did not exec or did not confirm its reclaim")
    return {"sandboxes": concurrency, "wall_s": round(wall_s, 3), "create_s": summarize(outcome["restore_s"] for outcome in outcomes)}


def run_checks(provider, env, *, repeat: int = 30, concurrency: int = 8, rollout=None, leftovers_after=None) -> dict:
    """Run every check and return `{"passed": bool, "checks": {name: {...}}}`.

    `rollout` is `(workload, runner_argv)` or None (then the rollout check is reported as skipped,
    which counts as not passed). `leftovers_after` is a callable returning `{kind: [names]}`; it is
    meant to be `leftovers()` bound to the project and the workspace root, i.e. independent of the
    platform. A check that raises records the error and the next one still runs.
    """
    results: dict[str, dict] = {}
    checks = {
        "lifecycle": lambda: check_lifecycle(provider, env),
        "probe_gate": lambda: check_probe_gate(provider, env),
        "exec_limits": lambda: check_exec_limits(provider, env),
        "isolation": lambda: check_isolation(provider, env),
        "rollout": (lambda: check_rollout(provider, env, rollout[0], rollout[1])) if rollout else None,
        "timing": lambda: check_timing(provider, env, repeat),
        "concurrency": lambda: check_concurrency(provider, env, concurrency),
        "leftovers": None,
    }
    for name in CHECK_ORDER:
        started = time.monotonic()
        entry: dict = {"passed": False, "error": None, "measurements": {}}
        try:
            if name == "leftovers":
                if leftovers_after is None:
                    raise _CheckFailed("skipped: no independent leftovers check was given")
                found = leftovers_after()
                entry["measurements"] = found
                remaining = {kind: names for kind, names in found.items() if names}
                _expect(not remaining, "left behind: " + json.dumps(remaining)[:600])
            else:
                function = checks[name]
                if function is None:
                    raise _CheckFailed("skipped: no rollout was given")
                entry["measurements"] = function() or {}
            entry["passed"] = True
        except _CheckFailed as exc:
            entry["error"] = str(exc)
        except BaseException as exc:  # recorded with its type so a provider bug is visible as what it is
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            entry["error"] = _describe(exc)
        entry["wall_s"] = round(time.monotonic() - started, 3)
        results[name] = entry
    return {"passed": all(results[name]["passed"] for name in CHECK_ORDER), "checks": results}


# ---- report rendering -------------------------------------------------------------------------------
def _measured(name: str, measurements: dict) -> str:
    """One line saying what a passing check measured; raw numbers, no adjectives."""
    try:
        if name == "timing":
            stats = measurements["create_s"]
            return "create_s median {median}, p90 {p90}, max {max} over {n} cycles".format(**stats)
        if name == "concurrency":
            stats = measurements["create_s"]
            return "{0} sandboxes at once in {1} s; create_s median {2}, max {3}".format(
                measurements["sandboxes"], measurements["wall_s"], stats["median"], stats["max"])
        if name == "rollout":
            return "one rollout in {wall_s} s, {trace_events} trace events, output equal to in-process".format(**measurements)
        if name == "lifecycle":
            return "create_s {restore_s}, exec_s {exec_duration_s}".format(**measurements)
        if name == "probe_gate":
            return "matching probe accepted; mismatching one refused with reason " + str(measurements["refused"]["reason"])
        if name == "exec_limits":
            return "timed_out {0}, truncated {1}".format(measurements["timeout"]["timed_out"], measurements["truncation"]["truncated"])
        if name == "isolation":
            return "2 sandboxes; marker not visible in the other"
    except (KeyError, TypeError, IndexError):  # a measurement is missing: say so rather than crash the summary
        return "measurements incomplete"
    return ", ".join(str(key) for key in measurements)


def render_summary(report: dict) -> str:
    """The report as a short Markdown table (one row per check). For job summaries."""
    lines = ["### Docker provider on a real node: " + ("PASSED" if report.get("passed") else "FAILED"), ""]
    host, setup = report.get("host", {}), report.get("setup", {})
    if host:
        lines.append("host: kernel {kernel}, {machine}, {cpu_count} cpus, docker {docker}, python {python}".format(**host))
        lines.append("")
    if setup:
        lines.append("image `{image}`, repeat {repeat}, concurrency {concurrency}".format(**setup))
        lines.append("")
    lines += ["| check | result | wall s | what was measured |", "|---|---|---|---|"]
    for name, entry in report.get("checks", {}).items():
        note = entry["error"].replace("|", "/").replace("\n", " ")[:200] if entry.get("error") else _measured(name, entry.get("measurements") or {})
        lines.append("| {} | {} | {} | {} |".format(name, "passed" if entry.get("passed") else "FAILED", entry.get("wall_s"), note))
    return "\n".join(lines) + "\n"


# ---- entry point ------------------------------------------------------------------------------------
def _refuse(message: str) -> int:
    print("docker_check: " + message, file=sys.stderr)
    return 2


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="rsi_harness.node.docker_check")
    parser.add_argument("--platform-dir", help="directory that contains sandbox_platform/ (RSI-Infra v0.4.1)")
    parser.add_argument("--state-root", help="directory for the platform's state, workspaces and the kept specs")
    parser.add_argument("--image", help="guest image tag, built from recipes/guest/Dockerfile")
    parser.add_argument("--dataset", help="directory holding " + DATABASE_NAME + ", the same file the image was built with")
    parser.add_argument("--repeat", type=int, default=30, help="sequential cycles for the timing check")
    parser.add_argument("--concurrency", type=int, default=8, help="sandboxes held at once")
    parser.add_argument("--output", help="also write the JSON report here")
    parser.add_argument("--summary", metavar="REPORT", help="do not run anything: print a report as a Markdown table")
    args = parser.parse_args(argv)
    if args.summary:
        report = json.loads(Path(args.summary).read_text(encoding="utf-8"))
        print(render_summary(report), end="")
        return 0 if report.get("passed") else 1
    if sys.platform != "linux":
        return _refuse("needs a Linux node with Docker (this is " + sys.platform + ")")
    if os.geteuid() != 0:
        return _refuse("must run as root (effective uid 0): the RSI-Infra platform refuses mutations otherwise. "
                       "On a throwaway node: sudo -E env PATH=\"$PATH\" PYTHONPATH=. <python> -m rsi_harness.node.docker_check ...")
    for name in ("platform_dir", "state_root", "image", "dataset"):
        if not getattr(args, name):
            return _refuse("--" + name.replace("_", "-") + " is required")
    if args.repeat < 1 or args.concurrency < 1:
        return _refuse("--repeat and --concurrency must be >= 1")
    platform_dir, state_root, dataset = Path(args.platform_dir), Path(args.state_root), Path(args.dataset)
    if not (platform_dir / "sandbox_platform" / "__init__.py").is_file():
        return _refuse("no sandbox_platform package under " + str(platform_dir))
    database = dataset / DATABASE_NAME
    if not database.is_file():
        return _refuse("no " + DATABASE_NAME + " under " + str(dataset))
    sys.path.insert(0, str(platform_dir))
    try:
        from sandbox_platform.common import PlatformError, load_config
        from sandbox_platform.runtime import Platform
    except ImportError as exc:
        return _refuse("could not import the RSI-Infra platform from " + str(platform_dir) + ": " + str(exc))
    try:
        image_id = docker_cli(["image", "inspect", "--format", "{{.Id}}", args.image]).strip()
        daemon = docker_cli(["info", "--format", "{{.ServerVersion}} {{.Architecture}} {{.OperatingSystem}}"]).strip()
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        return _refuse("Docker is not usable: " + str(exc))
    if not image_id.startswith("sha256:"):
        return _refuse("unexpected image id from Docker: " + image_id[:80])

    db_sha256 = digest_file(database)
    config = build_platform_config(str(state_root), project=PROJECT, cpu_cores=args.concurrency + 1,
                                   memory_bytes=SAFETY_FLOOR_BYTES + args.concurrency * 268435456, disk_bytes=20 * 2 ** 30,
                                   containers=args.concurrency + 2)
    state_root.mkdir(parents=True, exist_ok=True)
    config_path = state_root / "node-config.json"
    config_path.write_text(json.dumps(config, indent=1), encoding="utf-8")
    try:
        platform = Platform(load_config(str(config_path)))
    except PlatformError as exc:
        return _refuse("the platform refused the node config: " + str(exc))
    provider = DockerProvider(platform, PROJECT, spec_dir=state_root / "specs")
    env = guest_env(args.image, image_id[len("sha256:"):], db_sha256)
    workload = TelecomNlqWorkload(database)
    report = run_checks(provider, env, repeat=args.repeat, concurrency=args.concurrency,
                        rollout=(workload, GUEST_RUNNER_ARGV),
                        leftovers_after=lambda: leftovers(PROJECT, config["paths"]["workspace_dir"]))
    report.update({
        "state": STATE, "ran_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "host": {"kernel": os.uname().release, "machine": os.uname().machine, "cpu_count": os.cpu_count(),
                 "docker": daemon, "python": sys.version.split()[0], "euid": os.geteuid()},
        "setup": {"image": args.image, "image_id": image_id, "database_sha256": db_sha256, "env_digest": env.digest,
                  "repeat": args.repeat, "concurrency": args.concurrency, "platform_dir": str(platform_dir),
                  "budget": config["budget"], "rsi_infra_package": getattr(sys.modules.get("sandbox_platform"), "__version__", None)},
    })
    text = json.dumps(report, indent=1, ensure_ascii=False, default=str)
    print(text)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
