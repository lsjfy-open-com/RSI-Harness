"""Shared fixtures for the sandbox tests. Nothing here starts a process, a container or a socket."""
from __future__ import annotations

import hashlib

from rsi_harness.core.bundles import EnvBundle
from rsi_harness.sandbox.fake import content_for

SHA = "a" * 64


def digest_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def env_bundle(**changes) -> EnvBundle:
    """A validated EnvBundle for the fake provider, probing the seeded data file."""
    value = {"schema_version": 1, "kind": "env", "id": "nlq-env", "version": "1", "provider": "fake",
             "template": {"kind": "snapshot", "digest": SHA},
             "recovery_level": "L2",
             "data": [{"path": "data.db", "sha256": SHA, "mount": "/data"}],
             "probe": [{"argv": ["cat", "/data/data.db"], "stdout_sha256": digest_text(content_for(SHA))}],
             "resources": {}, "network": "none", "ttl_s": 3600}
    value.update(changes)
    return EnvBundle.from_dict(value)


def docker_env(**changes) -> EnvBundle:
    """A validated EnvBundle shaped for the Docker adapter (image template, declared resources)."""
    value = {"schema_version": 1, "kind": "env", "id": "nlq-env", "version": "1", "provider": "docker",
             "template": {"kind": "image", "digest": SHA, "image": "python:3.12-slim"},
             "recovery_level": "L2", "data": [],
             "probe": [{"argv": ["true"], "stdout_sha256": digest_text("")}],
             "resources": {"cpu_cores": 1.0, "memory_bytes": 268435456}, "network": "none", "ttl_s": 1800}
    value.update(changes)
    return EnvBundle.from_dict(value)
