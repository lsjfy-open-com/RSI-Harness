#!/usr/bin/env python3
"""Content-addressed archive of evolution candidates.

Scope: a local directory holding every candidate a run ever produced, including
rejected and failed ones, with its lineage and its evaluation aggregates.

Layout under `root_dir`, one shard per two hex prefixes:
  candidates/<xx>/<digest>.json                     identity record (write-once)
  candidates/<xx>/<digest>.eval.json                evaluation aggregates (write-once)
  candidates/<xx>/<digest>.status.<seq>.json        status transitions (append-only)
There is no mutable index: `Archive()` rebuilds its view by scanning these
files, and every mutating method re-scans under a lock before writing.

A candidate digest is `digest(artifacts)` over the full `{path: sha256}` file
map, so identical software reached from different parents is one candidate.

Status transitions (the only allowed ones):
  proposed -> accepted | rejected | failed | archived
  accepted -> archived
  failed   -> accepted | rejected | failed
  rejected and archived are terminal.
`failed` means "the evaluation could not complete" (missing or inconsistent
evidence, infrastructure), which says nothing about the candidate, so a failed
candidate may be evaluated again. `rejected` is a verdict and is final.
`archived` means "kept for its lineage, not promoted": the baseline, or an
accepted candidate that a caller has explicitly retired. Rejected and failed
candidates are never removed.

Limitations: local POSIX filesystem only; `eval` is whatever aggregates the
caller writes (the loop never writes traces there) and is not validated here.
Failed candidates carry no `eval`; the reason for a failure lives in the loop
report, not in the archive.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import re
import time

from rsi_harness.core import ContractError
from rsi_harness.core.io import digest, file_lock, immutable_json, read_json

STATUSES = ("proposed", "accepted", "rejected", "failed", "archived")
TRANSITIONS = {"proposed": ("accepted", "rejected", "failed", "archived"), "accepted": ("archived",),
               "failed": ("accepted", "rejected", "failed"), "rejected": (), "archived": ()}
REQUIRED = ("digest", "parent", "generation", "created_at", "artifacts", "mutation_summary", "proposer_usage")
_RECORD = re.compile(r"([0-9a-f]{64})\.json")
_EVAL = re.compile(r"([0-9a-f]{64})\.eval\.json")
_STATUS = re.compile(r"([0-9a-f]{64})\.status\.(\d{4})\.([a-z]+)\.json")
_SHA = re.compile(r"[0-9a-f]{64}")


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and value not in (float("inf"), float("-inf"))


def _objective_vector(vector) -> dict | None:
    """Return `{objective: float}` or None when any objective is unmeasured (None)."""
    if not isinstance(vector, dict) or not vector:
        raise ContractError("objective vector must be a non-empty object")
    out = {}
    for name, value in vector.items():
        if value is None:
            return None
        if not _is_number(value):
            raise ContractError("objective " + str(name) + " is not a finite number")
        out[name] = float(value)
    return out


def dominates(a: dict, b: dict) -> bool:
    """True when `a` is at least as good as `b` on every objective and better on one."""
    return all(a[k] >= b[k] for k in a) and any(a[k] > b[k] for k in a)


class Archive:
    def __init__(self, root_dir):
        self.root = Path(root_dir)
        self._records = {}
        self._history = {}
        self._evals = {}
        self.reload()

    # -- loading -----------------------------------------------------------------------------

    def reload(self) -> "Archive":
        """Rebuild the in-memory view from disk. The files are the only truth."""
        records, history, evals = {}, {}, {}
        if self.root.exists():
            for path in sorted(self.root.glob("candidates/*/*.json")):
                name = path.name
                shard = path.parent.name
                if path.parent.parent.name != "candidates":
                    raise ContractError("unexpected directory in archive: " + str(path.parent))
                status_match = _STATUS.fullmatch(name)
                if status_match:
                    candidate, seq, status = status_match.groups()
                    if shard != candidate[:2] or status not in STATUSES:
                        raise ContractError("corrupt status file in archive: " + str(path))
                    data = read_json(path)
                    if data.get("digest") != candidate or data.get("to") != status or int(seq) != data.get("seq"):
                        raise ContractError("status file does not match its name: " + str(path))
                    history.setdefault(candidate, []).append((int(seq), status, data.get("at"), data.get("from")))
                    continue
                eval_match = _EVAL.fullmatch(name)
                if eval_match:
                    candidate = eval_match.group(1)
                    data = read_json(path)
                    if shard != candidate[:2] or data.get("digest") != candidate or not isinstance(data.get("eval"), dict):
                        raise ContractError("corrupt eval file in archive: " + str(path))
                    evals[candidate] = data["eval"]
                    continue
                record_match = _RECORD.fullmatch(name)
                if record_match:
                    candidate = record_match.group(1)
                    if shard != candidate[:2]:
                        raise ContractError("candidate stored under the wrong shard: " + str(path))
                    data = read_json(path)
                    if data.get("digest") != candidate:
                        raise ContractError("candidate digest does not match its file: " + str(path))
                    records[candidate] = data
                    continue
                if not name.startswith("."):
                    raise ContractError("unrecognised file in archive: " + str(path))
        for candidate, entries in history.items():
            entries.sort()
            if candidate not in records:
                raise ContractError("status transitions without a candidate record: " + candidate)
            previous = "proposed"
            for _, status, _, from_status in entries:
                if from_status != previous or status not in TRANSITIONS[previous]:
                    raise ContractError("illegal status transition in archive for " + candidate)
                previous = status
        self._records, self._history, self._evals = records, history, evals
        return self

    @contextmanager
    def _locked(self):
        with file_lock(self.root / ".lock"):
            self.reload()
            yield

    # -- writing -----------------------------------------------------------------------------

    def _validate_record(self, record) -> dict:
        if not isinstance(record, dict):
            raise ContractError("candidate record must be an object")
        missing = [key for key in REQUIRED if key not in record]
        if missing:
            raise ContractError("candidate record is missing " + ", ".join(missing))
        candidate = record["digest"]
        if not isinstance(candidate, str) or not _SHA.fullmatch(candidate):
            raise ContractError("candidate digest must be 64 hex characters")
        parent = record["parent"]
        if parent is not None and (not isinstance(parent, str) or not parent):
            raise ContractError("candidate parent must be a digest or null")
        generation = record["generation"]
        if isinstance(generation, bool) or not isinstance(generation, int) or generation < 0:
            raise ContractError("candidate generation must be a non-negative integer")
        if not _is_number(record["created_at"]):
            raise ContractError("candidate created_at must be a finite number")
        artifacts = record["artifacts"]
        if not isinstance(artifacts, dict) or not artifacts:
            raise ContractError("candidate artifacts must be a non-empty path->sha256 map")
        for path, sha in artifacts.items():
            if not isinstance(path, str) or not path or not isinstance(sha, str) or not _SHA.fullmatch(sha):
                raise ContractError("candidate artifacts must map paths to 64-hex digests")
        if digest(artifacts) != candidate:
            raise ContractError("candidate digest is not digest(artifacts)")
        for key in ("mutation_summary", "proposer_usage"):
            if record[key] is not None and not isinstance(record[key], dict):
                raise ContractError("candidate " + key + " must be an object or null")
        if record.get("status", "proposed") != "proposed":
            raise ContractError("a candidate enters the archive as proposed; use set_status")
        if record.get("eval") is not None:
            raise ContractError("a candidate enters the archive without eval; use set_status")
        stored = {key: value for key, value in record.items() if key not in ("status", "eval")}
        return stored

    def _path(self, candidate: str, suffix: str) -> Path:
        return self.root / "candidates" / candidate[:2] / (candidate + suffix + ".json")

    def add(self, record: dict) -> str:
        """Write a candidate once.

        Re-adding a candidate with the same parent, artifacts, mutation summary
        and usage is a no-op (the first `created_at` is kept); anything else
        under an existing digest is refused.
        """
        stored = self._validate_record(record)
        candidate = stored["digest"]

        def same(left, right):
            return {key: item for key, item in left.items() if key != "created_at"} == {key: item for key, item in right.items() if key != "created_at"}

        with self._locked():
            existing = self._records.get(candidate)
            if existing is not None:
                if not same(existing, stored):
                    raise ContractError("candidate already archived with a different record: " + candidate)
                return candidate
            immutable_json(self._path(candidate, ""), stored)
            self._records[candidate] = stored
        return candidate

    def set_status(self, digest: str, status: str, eval: dict | None = None) -> dict:
        """Append a transition. Only the transitions listed in the module docstring are allowed.

        `eval` may be supplied once, together with the terminal transition; it is
        merged with anything already stored and then frozen (write-once).
        """
        if status not in STATUSES:
            raise ContractError("unknown candidate status: " + str(status))
        if eval is not None and not isinstance(eval, dict):
            raise ContractError("eval must be an object")
        with self._locked():
            if digest not in self._records:
                raise KeyError("unknown candidate: " + str(digest))
            current = self._history.get(digest, [])[-1][1] if self._history.get(digest) else "proposed"
            if status not in TRANSITIONS[current]:
                raise ContractError("illegal status transition " + current + " -> " + status + " for " + digest)
            if eval is not None:
                merged = {**(self._evals.get(digest) or {}), **eval}
                immutable_json(self._path(digest, ".eval"), {"digest": digest, "eval": merged})
                self._evals[digest] = merged
            history = self._history.setdefault(digest, [])
            entry = {"digest": digest, "seq": len(history), "from": current, "to": status, "at": time.time()}
            immutable_json(self._path(digest, ".status." + str(len(history)).zfill(4) + "." + status), entry)
            history.append((len(history), status, entry["at"], current))
            return self.get(digest)

    # -- reading -----------------------------------------------------------------------------

    def get(self, digest: str) -> dict:
        """The record with its current status and eval. Raises KeyError for unknown digests."""
        record = self._records.get(digest)
        if record is None:
            raise KeyError("unknown candidate: " + str(digest))
        history = self._history.get(digest, [])
        status = history[-1][1] if history else "proposed"
        view = dict(record)
        view["status"] = status
        view["eval"] = self._evals.get(digest)
        view["history"] = [{"status": "proposed", "at": record["created_at"]}] + [
            {"status": item[1], "at": item[2], "from": item[3]} for item in history]
        return view

    def __contains__(self, digest: str) -> bool:
        return digest in self._records

    def __len__(self) -> int:
        return len(self._records)

    def children(self, digest: str) -> list[str]:
        return sorted(item for item, record in self._records.items() if record["parent"] == digest)

    def lineage(self, digest: str) -> list[dict]:
        """Ancestors from the root down to the parent (the candidate itself excluded)."""
        chain, seen, current = [], {digest}, digest
        while True:
            record = self._records.get(current)
            if record is None:
                raise ContractError("lineage references an unarchived candidate: " + str(current))
            parent = record["parent"]
            if parent is None:
                break
            if parent in seen:
                raise ContractError("lineage cycle at " + str(parent))
            seen.add(parent)
            chain.append(self.get(parent))
            current = parent
        chain.reverse()
        return chain

    def all(self) -> list[dict]:
        order = sorted(self._records, key=lambda item: (self._records[item]["generation"], item))
        return [self.get(item) for item in order]

    def by_status(self, status: str) -> list[dict]:
        if status not in STATUSES:
            raise ContractError("unknown candidate status: " + str(status))
        return [item for item in self.all() if item["status"] == status]

    # -- selection ---------------------------------------------------------------------------

    def pareto_front(self, objective_vectors: dict) -> list[str]:
        """Digests of the non-dominated candidates, maximising every objective.

        The caller normalises signs (pass `-cost`, not `cost`). `a` dominates `b`
        when `a >= b` on every objective and `a > b` on at least one; candidates
        with identical vectors therefore both stay on the front. A candidate with
        an unmeasured (`None`) objective is not eligible: missing evidence never
        counts as a pass. The result is sorted by digest.
        """
        vectors = {}
        for candidate, vector in objective_vectors.items():
            parsed = _objective_vector(vector)
            if parsed is not None:
                if vectors and set(parsed) != set(next(iter(vectors.values()))):
                    raise ContractError("objective vectors must all name the same objectives")
                vectors[candidate] = parsed
        return sorted(candidate for candidate, vector in vectors.items()
                      if not any(dominates(other, vector) for other in vectors.values()))

    def select_parent(self, objective_vectors: dict, rng, strategy: str = "pareto_coverage", *,
                      task_scores: dict | None = None, explore: float = 0.2) -> str | None:
        """Sample a parent from the Pareto front (GEPA-style coverage, not a reproduction).

        With probability `1 - explore` the draw is proportional to how many tasks
        each front member is best on: every task hands out one unit, split
        evenly among the tied best. With probability `explore` the draw is
        proportional to `1 / (1 + children)`, so under-explored lineages keep a
        floor probability of being revisited. Without `task_scores`
        (`{digest: {task_id: score}}`) coverage is uniform.

        Returns None when no candidate has a complete objective vector.
        """
        if strategy != "pareto_coverage":
            raise ContractError("unknown parent selection strategy: " + str(strategy))
        if not _is_number(explore) or not 0 <= explore <= 1:
            raise ContractError("explore must be a number between 0 and 1")
        front = self.pareto_front(objective_vectors)
        if not front:
            return None
        coverage = {candidate: 0.0 for candidate in front}
        if task_scores:
            tasks = sorted({task for candidate in front for task in task_scores.get(candidate, {})})
            for task in tasks:
                measured = {}
                for candidate in front:
                    value = task_scores.get(candidate, {}).get(task)
                    if value is not None and _is_number(value):
                        measured[candidate] = float(value)
                if not measured:
                    continue
                best = max(measured.values())
                winners = [candidate for candidate, value in measured.items() if value == best]
                for candidate in winners:
                    coverage[candidate] += 1.0 / len(winners)
        lineage = {candidate: 1.0 / (1 + len(self.children(candidate))) for candidate in front}
        weights = {}
        for candidate in front:
            weights[candidate] = ((1 - explore) * coverage[candidate] / (sum(coverage.values()) or 1)
                                  + explore * lineage[candidate] / sum(lineage.values()))
        return _weighted(rng, weights)


def _weighted(rng, weights: dict):
    total = sum(weights.values())
    if total <= 0:
        return rng.choice(sorted(weights))
    point = rng.random() * total
    running = 0.0
    for candidate in sorted(weights):
        running += weights[candidate]
        if point < running:
            return candidate
    return sorted(weights)[-1]
