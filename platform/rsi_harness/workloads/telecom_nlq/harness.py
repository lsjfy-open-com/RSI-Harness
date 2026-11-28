#!/usr/bin/env python3
"""Evolvable agent harness: human-readable files (prompt, knowledge, skills, metrics, tools,
config) loaded into a typed ``Harness``.

Scope: ``baseline/`` is the initial AgentBundle root; ``load_harness`` validates types and
refuses malformed files; ``harness_digest`` content-addresses a set of files so a candidate
can be compared with its parent. ``bundle_manifest`` produces the core ``AgentBundle``
descriptor (file digests, evolvable surface).

Limitations: validation checks shape, not truth. A wrong glossary entry loads fine; only
downstream accuracy can reject it.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re

from rsi_harness.core import AgentBundle, ContractError
from rsi_harness.core.io import digest, digest_bytes

BASELINE_ID = "telecom-nlq-baseline"
REQUIRED_FILES = ("prompt.md", "knowledge/glossary.json", "skills/diagnose.md", "model/metrics.json",
                  "tools.json", "config.json")
OPTIONAL_DIRS = ("knowledge", "skills", "model")
KNOWN_TOOLS = ("schema", "query", "submit", "ask_user")
EVOLVABLE = ("prompt.md", "knowledge/**", "skills/**", "model/**", "tools.json", "config.json")
FROZEN = ("bundle.json",)
# The in-process API (agent.run_agent) is the real entrypoint; this argv only proves importability.
ENTRYPOINT = ("python3", "-c", "import rsi_harness.workloads.telecom_nlq.agent")


@dataclass(frozen=True)
class HarnessConfig:
    max_steps: int
    row_limit: int
    query_timeout_s: float


@dataclass(frozen=True)
class Harness:
    """Typed view of the harness files. ``files`` holds every text file by relative path."""

    root: str
    prompt: str
    glossary: dict
    skills: dict
    metrics: dict
    tools: tuple
    config: HarnessConfig
    files: dict
    digest: str


def _read_json(files: dict, rel: str):
    if rel not in files:
        raise ContractError("harness is missing " + rel)
    try:
        value = json.loads(files[rel])
    except ValueError as exc:
        raise ContractError(rel + " is not valid JSON: " + str(exc)) from exc
    if not isinstance(value, dict):
        raise ContractError(rel + " must contain a JSON object")
    return value


def _int(value, label, minimum):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ContractError(label + " must be an integer >= " + str(minimum))
    return value


def harness_digest(files: dict) -> str:
    """Content digest over {relative path: text or bytes}; independent of file order."""
    normalised = {}
    for path, content in files.items():
        if path == "bundle.json":
            continue  # the manifest describes the files; it is not part of their identity
        normalised[path] = content.decode("utf-8") if isinstance(content, bytes) else content
    return digest(normalised)


def read_harness_dir(root) -> dict:
    """Read every harness file under ``root`` into {relative path: text}."""
    root = Path(root)
    if not root.is_dir():
        raise ContractError("harness root is not a directory: " + str(root))
    files = {}
    for rel in REQUIRED_FILES:
        path = root / rel
        if not path.is_file():
            raise ContractError("harness is missing " + rel)
        files[rel] = path.read_text(encoding="utf-8")
    for folder in OPTIONAL_DIRS:
        base = root / folder
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file():
                rel = path.relative_to(root).as_posix()
                files.setdefault(rel, path.read_text(encoding="utf-8"))
    manifest = root / "bundle.json"
    if manifest.is_file():
        files["bundle.json"] = manifest.read_text(encoding="utf-8")
    return files


def parse_harness(files: dict, root: str = "") -> Harness:
    """Validate harness files and build the typed view. Raises ContractError on any violation."""
    missing = [rel for rel in REQUIRED_FILES if rel not in files]
    if missing:
        raise ContractError("harness is missing " + ", ".join(missing))
    for rel in REQUIRED_FILES:
        if not isinstance(files[rel], (str, bytes)):
            raise ContractError(rel + " must be text")
    text = {k: (v.decode("utf-8") if isinstance(v, bytes) else v) for k, v in files.items()}
    if not text["prompt.md"].strip():
        raise ContractError("prompt.md must not be empty")
    glossary = _read_json(text, "knowledge/glossary.json")
    terms = glossary.get("terms", glossary)
    if not isinstance(terms, dict) or not all(isinstance(v, dict) for v in terms.values()):
        raise ContractError("knowledge/glossary.json: every term must map to an object")
    skills = {}
    for rel, body in text.items():
        if rel.startswith("skills/") and rel.endswith(".md"):
            if not body.strip():
                raise ContractError(rel + " must not be empty")
            skills[Path(rel).stem] = body
    metrics_doc = _read_json(text, "model/metrics.json")
    metrics = metrics_doc.get("metrics", {})
    if not isinstance(metrics, dict):
        raise ContractError("model/metrics.json: metrics must be an object")
    for name, spec in metrics.items():
        if not isinstance(spec, dict) or not isinstance(spec.get("sql"), dict) \
                or not all(isinstance(v, str) and v.strip() for v in spec["sql"].values()):
            raise ContractError("model/metrics.json: " + str(name) + " needs sql: {vendor: expression}")
    tools_doc = _read_json(text, "tools.json")
    enabled = tools_doc.get("enabled")
    if not isinstance(enabled, list) or not all(isinstance(t, str) for t in enabled) or not set(enabled) <= set(KNOWN_TOOLS):
        raise ContractError("tools.json: enabled must be a subset of " + ", ".join(KNOWN_TOOLS))
    if "submit" not in enabled:
        raise ContractError("tools.json: the submit tool cannot be disabled")
    config_doc = _read_json(text, "config.json")
    config = HarnessConfig(
        max_steps=_int(config_doc.get("max_steps", 12), "config.max_steps", 1),
        row_limit=_int(config_doc.get("row_limit", 200), "config.row_limit", 1),
        query_timeout_s=float(config_doc.get("query_timeout_s", 5.0)))
    if not 0 < config.query_timeout_s <= 600:
        raise ContractError("config.query_timeout_s must be in (0, 600]")
    if "bundle.json" in text:
        _verify_manifest(text)
    return Harness(root=root, prompt=text["prompt.md"], glossary=terms, skills=skills, metrics=metrics,
                   tools=tuple(enabled), config=config, files=text, digest=harness_digest(text))


def _verify_manifest(text: dict):
    try:
        manifest = json.loads(text["bundle.json"])
    except ValueError as exc:
        raise ContractError("bundle.json is not valid JSON") from exc
    recorded = manifest.get("files") if isinstance(manifest, dict) else None
    if not isinstance(recorded, dict):
        raise ContractError("bundle.json needs a files map")
    for rel, sha in recorded.items():
        if rel not in text:
            raise ContractError("bundle.json lists a missing file: " + rel)
        if digest_bytes(text[rel].encode("utf-8")) != sha:
            raise ContractError("bundle.json digest mismatch for " + rel)


def load_harness(root) -> Harness:
    return parse_harness(read_harness_dir(root), root=str(root))


def bundle_manifest(files: dict, root: str = ".", bundle_id: str = BASELINE_ID, version: str = "0.1.0") -> dict:
    """Build the core AgentBundle descriptor for a set of harness files."""
    descriptor = AgentBundle(
        id=bundle_id, version=version, root=root, entrypoint=ENTRYPOINT,
        files={rel: digest_bytes((body.encode("utf-8") if isinstance(body, str) else body))
               for rel, body in sorted(files.items()) if rel != "bundle.json"},
        evolvable=EVOLVABLE, frozen=FROZEN,
        meta={"digest": harness_digest(files), "tools": list(KNOWN_TOOLS),
              "artifact_classes": {"prompt.md": "instructions", "knowledge/**": "knowledge", "skills/**": "skill",
                                   "model/**": "modeling", "tools.json": "routing", "config.json": "budget"}})
    return descriptor.to_dict()


def baseline_dir() -> Path:
    return Path(__file__).resolve().parent / "baseline"


def write_bundle_manifest(root) -> dict:
    """(Re)write bundle.json under ``root`` from the files currently on disk.

    The descriptor's `root` is "." (the bundle's own directory), never the absolute path: a
    checked-in manifest with one machine's path in it fails everywhere else.
    """
    files = read_harness_dir(root)
    manifest = bundle_manifest(files, root=".")
    path = Path(root) / "bundle.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return manifest


def matches(path: str, pattern: str) -> bool:
    """Glob match with ``**`` spanning directories (fnmatch would not)."""
    parts = re.escape(pattern).replace(r"\*\*/", "(?:.+/)?").replace(r"\*", "[^/]*").replace(r"\?", ".")
    return re.fullmatch(parts, path) is not None
