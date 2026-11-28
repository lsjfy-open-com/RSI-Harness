#!/usr/bin/env python3
"""Candidate mutations: ordered file operations relative to the AgentBundle root.

Scope: structural validation, bundle-surface validation, pure application and
digesting of a mutation. Nothing here touches the filesystem.

Glob rule (documented contract, applied to `AgentBundle.evolvable` and
`AgentBundle.frozen`):
  * `*` matches any characters except `/`; `?` matches one character except `/`.
  * `**` matches across `/`. `a/**` matches everything under `a/` at any depth;
    `**/x` matches `x` anywhere, including at the root.
  * A pattern with a trailing `/` and no wildcard (`a/b/`) matches everything
    under that directory.
  * A pattern without wildcards matches exactly that path.
`frozen` always wins over `evolvable`.

Path namespace: mutation paths, `AgentBundle.files` keys and the glob patterns
share one namespace, relative to `AgentBundle.root`. Absolute paths, `..`, `.`,
empty segments, backslashes and NUL are refused.

Limitations: the bundle is a path->digest map, so symlink escapes inside a
materialised root cannot be seen here; the runner must materialise candidates
from the validated file map rather than from a live directory.
"""
from __future__ import annotations

from functools import lru_cache
import re

from rsi_harness.core import ContractError
from rsi_harness.core.io import digest, digest_bytes

OPS = ("write", "delete")


def check_relative_path(path) -> str:
    """Refuse anything that is not a clean relative path inside the bundle root."""
    if not isinstance(path, str) or not path:
        raise ContractError("mutation path must be a non-empty string")
    if "\x00" in path or "\\" in path:
        raise ContractError("mutation path contains a forbidden character: " + repr(path))
    if path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        raise ContractError("mutation path must be relative to the bundle root: " + repr(path))
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ContractError("mutation path escapes the root or is not normalised: " + repr(path))
    return path


@lru_cache(maxsize=1024)
def _compile(pattern: str):
    out = []
    i, n = 0, len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "*":
            if pattern.startswith("**/", i):
                out.append("(?:.*/)?")
                i += 3
            elif pattern.startswith("**", i):
                out.append(".*")
                i += 2
            else:
                out.append("[^/]*")
                i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        elif ch == "[":
            j = i + 1
            if j < n and pattern[j] == "!":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                out.append(re.escape(ch))
                i += 1
                continue
            body = pattern[i + 1:j].replace("\\", "\\\\")
            if body.startswith("!"):
                body = "^" + body[1:]
            out.append("[" + body + "]")
            i = j + 1
        else:
            out.append(re.escape(ch))
            i += 1
    if pattern.endswith("/"):
        out.append(".*")
    return re.compile("(?:" + "".join(out) + r")\Z")


def glob_match(pattern: str, path: str) -> bool:
    """fnmatch-style match with `**` crossing `/`; see the module docstring."""
    if not isinstance(pattern, str):
        raise ContractError("glob patterns must be strings")
    return _compile(pattern).match(path) is not None


def matches_any(patterns, path: str) -> bool:
    return any(glob_match(pattern, path) for pattern in patterns or ())


def normalize_mutation(mutation) -> list[dict]:
    """Structural validation; returns a fresh list of `{op, path, content}` dicts."""
    if not isinstance(mutation, (list, tuple)) or not mutation:
        raise ContractError("mutation must be a non-empty list of operations")
    ops, seen = [], set()
    for item in mutation:
        if not isinstance(item, dict):
            raise ContractError("mutation operation must be an object")
        unknown = set(item) - {"op", "path", "content"}
        if unknown:
            raise ContractError("mutation operation has unknown keys: " + ", ".join(sorted(map(str, unknown))))
        if item.get("op") not in OPS:
            raise ContractError("mutation op must be one of " + ", ".join(OPS))
        path = check_relative_path(item.get("path"))
        if path in seen:
            raise ContractError("mutation touches the same path twice: " + path)
        seen.add(path)
        content = item.get("content")
        if item["op"] == "write":
            if not isinstance(content, str):
                raise ContractError("write operation needs string content: " + path)
        elif content is not None:
            raise ContractError("delete operation must not carry content: " + path)
        ops.append({"op": item["op"], "path": path, "content": content if item["op"] == "write" else None})
    return ops


def validate_mutation(mutation, bundle) -> list[dict]:
    """Refuse mutations outside the evolvable surface. Returns the normalised operations.

    A path is refused when it is matched by `bundle.frozen` (frozen wins), when it
    is not matched by `bundle.evolvable`, or when a delete targets a file the
    bundle does not contain. Writes may create new files inside the surface.
    """
    ops = normalize_mutation(mutation)
    for op in ops:
        path = op["path"]
        if matches_any(bundle.frozen, path):
            raise ContractError("mutation touches a frozen path: " + path)
        if not matches_any(bundle.evolvable, path):
            raise ContractError("mutation touches a path outside the evolvable surface: " + path)
        if op["op"] == "delete" and path not in bundle.files:
            raise ContractError("delete targets a file the bundle does not contain: " + path)
    return ops


def apply_mutation(files: dict, mutation) -> dict:
    """Pure: return a new `{path: content}` map with the operations applied in order."""
    if not isinstance(files, dict):
        raise ContractError("files must map paths to contents")
    ops = normalize_mutation(mutation)
    result = dict(files)
    for op in ops:
        if op["op"] == "write":
            result[op["path"]] = op["content"]
        else:
            if op["path"] not in result:
                raise ContractError("delete targets a file the bundle does not contain: " + op["path"])
            del result[op["path"]]
    return result


def mutation_digest(mutation) -> str:
    """Digest over the normalised operations (order matters)."""
    return digest(normalize_mutation(mutation))


def content_digest(content) -> str:
    """sha256 of a file content (UTF-8 text or raw bytes)."""
    if isinstance(content, str):
        return digest_bytes(content.encode("utf-8"))
    if isinstance(content, (bytes, bytearray)):
        return digest_bytes(bytes(content))
    raise ContractError("file content must be text or bytes")


def child_artifacts(parent_artifacts: dict, mutation) -> dict:
    """Pure: the `{path: sha256}` map of a candidate after a validated mutation.

    Contents must be text: candidates are stored as JSON and have to stay
    canonical-serialisable.
    """
    if not isinstance(parent_artifacts, dict) or not parent_artifacts:
        raise ContractError("artifacts must be a non-empty path->sha256 map")
    result = dict(parent_artifacts)
    for op in normalize_mutation(mutation):
        if op["op"] == "write":
            result[op["path"]] = content_digest(op["content"])
        else:
            if op["path"] not in result:
                raise ContractError("delete targets a file the bundle does not contain: " + op["path"])
            del result[op["path"]]
    if not result:
        raise ContractError("mutation would leave the candidate without files")
    return result
