#!/usr/bin/env python3
"""CLI: probe the host and write the inventory as JSON.

    python -m rsi_harness.sandbox.probe --output inventory.json

Scope: a thin wrapper over `inventory.probe_host()` and `inventory.host_identity()`
that writes with `core.io.atomic_json`. Values the probe could not determine are
null and listed under "unknown"; the script never fills them in.

Limitations: run on the node itself. There is no remote mode here; to probe a
remote node, drive it over SSH or use `scripts/probe_node.sh`. On this macOS box
the real run mostly reports unknown (no /proc, no KVM, no Docker).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

from ..core.errors import SandboxError
from ..core.io import atomic_json
from . import inventory

SCHEMA_VERSION = 1


def collect(reflink_dir=None) -> dict:
    return {"schema_version": SCHEMA_VERSION, "probed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "host": inventory.probe_host(reflink_dir=reflink_dir), "identity": inventory.host_identity()}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m rsi_harness.sandbox.probe", description="Probe host capabilities for the sandbox layer.")
    parser.add_argument("--output", type=Path, default=None, help="write the inventory JSON here (atomic); omit to print to stdout")
    parser.add_argument("--reflink-dir", type=Path, default=None, help="directory in which to run the reflink clone test")
    args = parser.parse_args(argv)
    try:
        report = collect(args.reflink_dir)
        if args.output is None:
            json.dump(report, sys.stdout, indent=2, sort_keys=True, ensure_ascii=False)
            sys.stdout.write("\n")
        else:
            path = atomic_json(args.output, report, mode=0o644)
            print(str(path))
    except SandboxError as exc:
        print("probe failed: " + str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
