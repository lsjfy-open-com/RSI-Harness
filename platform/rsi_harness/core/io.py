#!/usr/bin/env python3
"""Content addressing and crash-safe JSON files.

Scope: local POSIX filesystems. This is not a distributed lock or a database.
"""
from __future__ import annotations

from contextlib import contextmanager
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile

from .errors import ContractError

_CHUNK = 1 << 20


def canonical_bytes(value) -> bytes:
    """Deterministic UTF-8 encoding used for every digest in the platform."""
    try:
        text = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ContractError("value is not canonical JSON: " + type(exc).__name__) from exc
    return text.encode("utf-8")


def digest(value) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def digest_file(path) -> str:
    hasher = hashlib.sha256()
    with open(path, "rb") as stream:
        while True:
            chunk = stream.read(_CHUNK)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def read_json(path):
    with open(path, "r", encoding="utf-8") as stream:
        return json.load(stream)


def _write_private(path: Path, data: bytes, mode: int):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_json(path, value, mode=0o600) -> Path:
    """Replace `path` with `value`; readers see either the old or the new complete file."""
    path = Path(path)
    _write_private(path, json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False).encode("utf-8") + b"\n", mode)
    return path


def immutable_json(path, value, mode=0o444) -> str:
    """Write once. Re-writing identical content is a no-op; different content is refused.

    Returns the sha256 of the canonical value (not of the pretty-printed file).
    """
    path = Path(path)
    value_digest = digest(value)
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False).encode("utf-8") + b"\n"
    if path.exists():
        if path.read_bytes() == data:
            return value_digest
        raise ContractError("immutable file already exists with different content: " + str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp, mode)
        try:
            os.link(tmp, path)
        except OSError as exc:
            if exc.errno != errno.EEXIST:
                raise
            if path.read_bytes() != data:
                raise ContractError("immutable file already exists with different content: " + str(path)) from exc
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return value_digest


@contextmanager
def file_lock(path, timeout_s=60.0):
    """Advisory lock on a lock file. Blocks up to `timeout_s`; raises HarnessError-derived TimeoutError."""
    import time

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as stream:
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("timed out waiting for lock: " + str(path)) from None
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def write_atomic(path, data: bytes, mode=0o600) -> Path:
    _write_private(Path(path), data, mode)
    return Path(path)
