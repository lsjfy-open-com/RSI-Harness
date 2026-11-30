#!/usr/bin/env python3
"""An RSI-Infra v0.4.1 node config, built from one state root.

STATE = "已在节点上验证 (2026-11-30)": `node.docker_check` ran on a real node with a config made here,
and the real `load_config` accepted it.
The shape is what `sandbox_platform.common.load_config` accepts (v0.4.1, `common.py`): five
disjoint absolute directories, a project identifier, a Docker endpoint and a resource budget.
This module only builds and validates the dictionary; it does not import `sandbox_platform`, so
it cannot drift into depending on a package that is not in this repository. The real validator
runs on the node when the platform is constructed.

Rules kept here on purpose:
- Every path is a sibling under `state_root`, so they are disjoint by construction and a whole
  node's state can be removed by removing one directory.
- `allow_pull` defaults to False: the image has to be on the node already. Pulling a moving tag
  during a run would make two runs use different environments.
- The budget is what the caller says, not what the host has. Sizing it from the host is a
  deployment decision; `node.docker_check` passes its own concurrency.
"""
from __future__ import annotations

import re

from ..core.errors import ContractError

PROJECT = re.compile(r"[a-z][a-z0-9-]{0,39}\Z")
_PATH_NAMES = {"state_dir": "state", "cache_dir": "cache", "workspace_dir": "workspaces",
               "artifact_dir": "artifacts", "reports_dir": "reports"}
_DOCKER_ENDPOINT = "unix:///var/run/docker.sock"
# The platform refuses a new reservation when the host has less free memory or disk than this.
# 1 GiB: a floor that stops a node from being driven into swap, without sizing it for the customer.
SAFETY_FLOOR_BYTES = 1024 ** 3


def _positive_int(value, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ContractError(name + " must be an integer >= 1")
    return value


def build_platform_config(state_root: str, *, project: str, cpu_cores: float, memory_bytes: int, disk_bytes: int,
                          containers: int, allow_pull: bool = False, docker_endpoint: str = _DOCKER_ENDPOINT) -> dict:
    """Return the config dictionary for one node. `cpu_cores` may be fractional (e.g. 4.5)."""
    if not isinstance(state_root, str) or not state_root.startswith("/") or ".." in state_root.split("/") or "\x00" in state_root:
        raise ContractError("state_root must be an absolute path without '..'")
    if state_root == "/":
        raise ContractError("state_root cannot be the filesystem root")
    if not isinstance(project, str) or not PROJECT.fullmatch(project):
        raise ContractError("project must be 1-40 lowercase letters, digits or hyphens, starting with a letter")
    if isinstance(cpu_cores, bool) or not isinstance(cpu_cores, (int, float)) or not cpu_cores > 0:
        raise ContractError("cpu_cores must be a number > 0")
    if not isinstance(allow_pull, bool):
        raise ContractError("allow_pull must be a bool")
    if not isinstance(docker_endpoint, str) or not re.fullmatch(r"unix://(/[^\x00\r\n?#]+)", docker_endpoint):
        raise ContractError("docker_endpoint must be a unix:/// path on the node")
    for name, value in (("memory_bytes", memory_bytes), ("disk_bytes", disk_bytes), ("containers", containers)):
        _positive_int(value, name)
    root = state_root.rstrip("/")
    return {
        "schema_version": 1,
        "project": project,
        "paths": {key: root + "/" + folder for key, folder in _PATH_NAMES.items()},
        "docker": {"endpoint": docker_endpoint, "build_timeout_s": 600},
        "budget": {"cpu_cores": cpu_cores, "memory_bytes": memory_bytes, "disk_bytes": disk_bytes,
                   "containers": containers, "min_host_available_bytes": SAFETY_FLOOR_BYTES,
                   "min_disk_available_bytes": SAFETY_FLOOR_BYTES},
        "lease_ttl_s": 3600,
        "storage": {"workspace_mode": "copy", "allow_overlay_mount": False},
        "network": {"subnet_pool": "172.29.0.0/16", "prefix_length": 28},
        "assets": {"allow_pull": allow_pull},
    }
