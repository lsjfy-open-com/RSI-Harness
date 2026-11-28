#!/usr/bin/env python3
"""The four contracts a customer (or we) hand to the platform.

AgentBundle   what the agent is, and which parts may evolve
EnvBundle     how to build and restore the execution environment
EvalBundle    tasks, splits, scorer and deterministic checks
OptimPolicy   budgets, objectives, acceptance thresholds, human gates

Validation is deliberately strict: an invalid bundle must be refused before any
sandbox is created or any model is called.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import posixpath
import re

from .errors import ContractError
from .io import digest, digest_bytes
from .records import Task

SCHEMA_VERSION = 1
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")
# Recovery levels, lowest (cheapest) first. A task declares the minimum it needs.
RECOVERY_LEVELS = ("L0", "L1", "L2", "L3", "L4", "L5")
# "qemu" is reserved for the high-fidelity tier and has no implementation yet.
PROVIDERS = ("fake", "docker", "firecracker", "qemu")
OBJECTIVES = ("score", "consistency", "silent_error", "cost", "latency", "safety")
# "external" is not offered: no provider can honour it, and a value the contract accepts but
# every provider refuses only fails at acquire time.
NETWORKS = ("none", "internal")
# What a writable data entry means. "empty": a fresh, empty writable space for every rollout,
# nothing is restored (the env's own recovery_level applies). "seeded": the data directory is
# seeded and its state is restored for every rollout, which needs at least L3.
DATA_MODES = ("empty", "seeded")
# Template keys that change how a provider materialises the environment. A provider must honour
# each of these or refuse; any other template key is descriptive and may be ignored.
TEMPLATE_BEHAVIOURAL_KEYS = ("image", "base_manifest", "toolkits", "workspace", "architecture", "machine_config")


def _require_mapping(value, label):
    if not isinstance(value, dict):
        raise ContractError(label + " must be an object")
    return value


def _require_number(value, label, minimum=0.0, allow_zero=True):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or value in (float("inf"), float("-inf")):
        raise ContractError(label + " must be a finite number")
    if value < minimum or (value == minimum and not allow_zero):
        raise ContractError(label + " is below its minimum")
    return value


def _require_identifier(value, label):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ContractError(label + " must match " + IDENTIFIER.pattern)
    return value


def _ref(value, label):
    """A content-addressed reference: {"path": ..., "sha256": 64 hex}."""
    value = _require_mapping(value, label)
    path = value.get("path")
    sha = value.get("sha256")
    if not isinstance(path, str) or not path or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise ContractError(label + " needs a path and a 64-hex sha256")
    return {"path": path, "sha256": sha}


def _guest_path_or_none(value, label):
    if value is None:
        return None
    if (not isinstance(value, str) or not value.startswith("/") or value == "/" or ".." in value.split("/")
            or "\x00" in value):
        raise ContractError(label + " must be an absolute guest path without '..'")
    return value


def writable_mode(item: dict, label="env data entry"):
    """Normalise a data entry's `writable`: False (read-only), "empty" or "seeded"."""
    value = item.get("writable", False)
    if value is None:
        value = False
    if value is True:
        value = "empty"
    if value is False:
        return False
    if value not in DATA_MODES:
        raise ContractError(label + " writable must be false, true, \"empty\" or \"seeded\"")
    return value


def guest_location(entry: dict):
    """Where a data entry appears inside the guest, or None when it is not placed there.

    `guest_path` wins. Otherwise `mount` (a directory) plus the basename of the asset
    `path`. An entry with neither is part of the environment identity but no provider
    places it in the guest.
    """
    explicit = _guest_path_or_none(entry.get("guest_path"), "env data entry guest_path")
    if explicit is not None:
        return explicit
    mount = _guest_path_or_none(entry.get("mount"), "env data entry mount")
    if mount is None:
        return None
    return mount + "/" + posixpath.basename(str(entry["path"]))


def tasks_digest(tasks) -> str:
    """Order-independent digest of a collection of tasks: what a split digest and a seal are made of.

    The same tasks in a different order are the same task set. Duplicate tasks are counted,
    so a split with a repeated task is not the same split.
    """
    return digest(sorted(digest(task.to_dict()) for task in tasks))


def check_primary_metric(policy: "OptimPolicy", eval_bundle: "EvalBundle") -> str:
    """The one primary metric of a run, or ContractError when the policy and the eval bundle disagree.

    Both declare it; neither wins silently. Call this before wiring a loop.
    """
    if policy.primary_metric != eval_bundle.primary_metric:
        raise ContractError("primary_metric disagrees: policy says " + repr(policy.primary_metric)
                            + ", eval bundle " + repr(eval_bundle.id) + " says " + repr(eval_bundle.primary_metric))
    return policy.primary_metric


def template_digest(template: dict) -> str:
    """Digest of a template's behavioural keys.

    `template["digest"]` should equal this. The platform does not enforce it: like a model
    fingerprint it is a declaration made by whoever built the template (the L4 build
    pipeline, not implemented), and a provider may add host-local materialisation keys
    after the fact. The build pipeline must emit it.
    """
    behavioural = {key: template[key] for key in TEMPLATE_BEHAVIOURAL_KEYS if key in template}
    return digest(behavioural)


@dataclass(frozen=True)
class AgentBundle:
    """The agent's software and its evolvable surface.

    `evolvable` and `frozen` are glob patterns relative to `root`. A candidate
    may only touch paths matched by `evolvable` and never paths matched by
    `frozen`; `frozen` wins when both match.

    `root` is a filesystem path to the directory that holds the files listed in
    `files` (absolute, or relative to a base dir supplied to `load_files`).
    `files` maps relative paths to the sha256 of the file's bytes; content is
    read with `load_files`, never ad hoc.
    """

    id: str
    version: str
    root: str
    entrypoint: tuple[str, ...]
    files: dict
    evolvable: tuple[str, ...]
    frozen: tuple[str, ...]
    artifacts: dict = field(default_factory=dict)
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"schema_version": SCHEMA_VERSION, "kind": "agent", "id": self.id, "version": self.version, "root": self.root,
                "entrypoint": list(self.entrypoint), "files": self.files, "evolvable": list(self.evolvable),
                "frozen": list(self.frozen), "artifacts": self.artifacts, "meta": self.meta}

    @classmethod
    def from_dict(cls, value) -> "AgentBundle":
        value = _require_mapping(value, "agent bundle")
        if value.get("schema_version") != SCHEMA_VERSION or value.get("kind") != "agent":
            raise ContractError("agent bundle needs schema_version 1 and kind agent")
        entrypoint = value.get("entrypoint")
        if not isinstance(entrypoint, list) or not entrypoint or not all(isinstance(item, str) for item in entrypoint):
            raise ContractError("agent entrypoint must be a non-empty argv list")
        root = value.get("root")
        if not isinstance(root, str) or not root:
            raise ContractError("agent root must be a path string")
        files = _require_mapping(value.get("files"), "agent files")
        for path, sha in files.items():
            if not isinstance(path, str) or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
                raise ContractError("agent files must map relative paths to 64-hex digests")
        return cls(_require_identifier(value.get("id"), "agent id"), _require_identifier(value.get("version"), "agent version"),
                   root, tuple(entrypoint), files, tuple(value.get("evolvable", ())), tuple(value.get("frozen", ())),
                   _require_mapping(value.get("artifacts", {}), "agent artifacts"),
                   _require_mapping(value.get("meta", {}), "agent meta"))

    @property
    def digest(self) -> str:
        return digest(self.to_dict())


@dataclass(frozen=True)
class EnvBundle:
    """How to materialise and restore an environment.

    `template` is a built, content-addressed golden image or snapshot produced by
    the build pipeline (level L4); rollouts only restore from it. Its behavioural keys
    are `TEMPLATE_BEHAVIOURAL_KEYS`: a provider honours them or refuses the env. Every
    other key is descriptive and may be ignored.
    `recovery_level` is the minimum level a rollout of this environment needs.
    `data` entries name a content-addressed asset (`path`, `sha256`) and say where it
    appears in the guest: `guest_path` (full path) or `mount` (directory, the file is
    named after the asset). An entry with neither is not placed in the guest.
    `writable` is False (read-only), "empty" (a fresh empty space per rollout) or
    "seeded" (a seeded data directory whose state is restored; forces at least L3 and
    needs a location).
    `probe` commands run after every restore; the environment is not handed to a
    rollout until every probe's stdout digest matches. A probe may set `workdir` and
    `timeout_s`.
    """

    id: str
    version: str
    provider: str
    template: dict
    recovery_level: str
    data: tuple[dict, ...]
    probe: tuple[dict, ...]
    resources: dict
    network: str
    ttl_s: int
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"schema_version": SCHEMA_VERSION, "kind": "env", "id": self.id, "version": self.version,
                "provider": self.provider, "template": self.template, "recovery_level": self.recovery_level,
                "data": [dict(item) for item in self.data], "probe": [dict(item) for item in self.probe],
                "resources": self.resources, "network": self.network, "ttl_s": self.ttl_s, "meta": self.meta}

    @classmethod
    def from_dict(cls, value) -> "EnvBundle":
        value = _require_mapping(value, "env bundle")
        if value.get("schema_version") != SCHEMA_VERSION or value.get("kind") != "env":
            raise ContractError("env bundle needs schema_version 1 and kind env")
        provider = value.get("provider")
        if provider not in PROVIDERS:
            raise ContractError("env provider must be one of " + ", ".join(PROVIDERS))
        template = _require_mapping(value.get("template"), "env template")
        if "digest" not in template:
            raise ContractError("env template needs a digest")
        level = value.get("recovery_level", "L2")
        if level not in RECOVERY_LEVELS:
            raise ContractError("env recovery_level must be one of " + ", ".join(RECOVERY_LEVELS))
        data = []
        for item in value.get("data", []):
            item = dict(_require_mapping(item, "env data entry"))
            _ref(item, "env data entry")
            item["writable"] = writable_mode(item)
            placed = guest_location(item) is not None
            if item["writable"] == "seeded" and not placed:
                raise ContractError("env data entry with writable seeded needs a mount or guest_path")
            if item["writable"] == "seeded":
                level = _at_least(level, "L3")
            data.append(item)
        probe = []
        for item in value.get("probe", []):
            item = _require_mapping(item, "env probe")
            argv = item.get("argv")
            expected = item.get("stdout_sha256")
            if not isinstance(argv, list) or not argv or not all(isinstance(part, str) for part in argv):
                raise ContractError("env probe argv must be a non-empty argv list")
            if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
                raise ContractError("env probe needs a 64-hex stdout_sha256")
            item = dict(item)
            if item.get("workdir") is not None:
                item["workdir"] = _guest_path_or_none(item["workdir"], "env probe workdir")
            if item.get("timeout_s") is not None:
                _require_number(item["timeout_s"], "env probe timeout_s", 0.0, allow_zero=False)
            probe.append(item)
        network = value.get("network", "none")
        if network not in NETWORKS:
            raise ContractError("env network must be none or internal")
        ttl = _require_number(value.get("ttl_s", 3600), "env ttl_s", 1)
        return cls(_require_identifier(value.get("id"), "env id"), _require_identifier(value.get("version"), "env version"),
                   provider, template, level, tuple(data), tuple(probe),
                   _require_mapping(value.get("resources", {}), "env resources"), network, int(ttl),
                   _require_mapping(value.get("meta", {}), "env meta"))

    @property
    def digest(self) -> str:
        return digest(self.to_dict())

    @property
    def identity(self) -> dict:
        """What goes into a Trial's `env` field: what actually ran, not names or tags."""
        # A data entry's location and mode are part of what ran: the same bytes mounted
        # elsewhere, or writable when they were read-only, is a different environment.
        return {"id": self.id, "version": self.version, "provider": self.provider, "template": self.template.get("digest"),
                "data": [{"sha256": item["sha256"], "writable": writable_mode(item), "guest": guest_location(item)}
                         for item in self.data],
                "resources": self.resources}


@dataclass(frozen=True)
class EvalBundle:
    """Tasks, their splits, the scorer and the deterministic checks to run.

    Splits are stored per task. `frozen_token` must be supplied by a run to touch
    the `test` split; evolution never supplies it.
    """

    id: str
    version: str
    tasks: tuple[Task, ...]
    scorer: dict
    checks: tuple[str, ...]
    primary_metric: str
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"schema_version": SCHEMA_VERSION, "kind": "eval", "id": self.id, "version": self.version,
                "tasks": [task.to_dict() for task in self.tasks], "scorer": self.scorer, "checks": list(self.checks),
                "primary_metric": self.primary_metric, "meta": self.meta}

    @classmethod
    def from_dict(cls, value) -> "EvalBundle":
        value = _require_mapping(value, "eval bundle")
        if value.get("schema_version") != SCHEMA_VERSION or value.get("kind") != "eval":
            raise ContractError("eval bundle needs schema_version 1 and kind eval")
        raw_tasks = value.get("tasks")
        if not isinstance(raw_tasks, list) or not raw_tasks:
            raise ContractError("eval bundle needs at least one task")
        tasks = tuple(Task.from_dict(item) for item in raw_tasks)
        ids = [task.task_id for task in tasks]
        if len(set(ids)) != len(ids):
            raise ContractError("eval task ids must be unique")
        return cls(_require_identifier(value.get("id"), "eval id"), _require_identifier(value.get("version"), "eval version"),
                   tasks, _require_mapping(value.get("scorer"), "eval scorer"),
                   tuple(value.get("checks", ())), value.get("primary_metric", "score"),
                   _require_mapping(value.get("meta", {}), "eval meta"))

    @property
    def digest(self) -> str:
        return digest(self.to_dict())

    def by_split(self, split: str) -> list[Task]:
        return [task for task in self.tasks if task.split == split]

    def public_view(self) -> dict:
        """Digest per split without gold answers, safe for reports."""
        return {"id": self.id, "version": self.version, "primary_metric": self.primary_metric,
                "splits": {split: {"count": len(self.by_split(split)), "digest": tasks_digest(self.by_split(split))}
                           for split in ("train", "val", "test", "regression")}}


LOWER_IS_BETTER = ("silent_error", "cost", "latency")


@dataclass(frozen=True)
class OptimPolicy:
    """Budgets and acceptance rules for one evolution run.

    The promotion gate set is fixed by the project's hard rules (statistical significance,
    minimum effect, no regression, canary check, train screen) and lives in the optimizer's
    loop docstring. It is deliberately not configurable here: a policy field that is
    serialised but does not change behaviour invites false confidence.

    `primary_metric` is the Trial.scores key that decides promotion. It must equal the
    eval bundle's (`check_primary_metric`). `lower_is_better` names score keys for which
    a smaller value is better (they are sign-flipped in objective vectors); it REPLACES
    the default list, it does not add to it. `train_minibatch` is how many train tasks
    one child is proposed and screened on.
    """

    budgets: dict
    trials: int
    alpha: float
    min_effect: float
    objectives: tuple[str, ...]
    regression_slack: dict
    population: int
    primary_metric: str = "score"
    train_minibatch: int = 8
    lower_is_better: tuple[str, ...] = LOWER_IS_BETTER
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"schema_version": SCHEMA_VERSION, "kind": "policy", "budgets": self.budgets, "trials": self.trials,
                "alpha": self.alpha, "min_effect": self.min_effect, "objectives": list(self.objectives),
                "regression_slack": self.regression_slack, "population": self.population,
                "primary_metric": self.primary_metric, "train_minibatch": self.train_minibatch,
                "lower_is_better": list(self.lower_is_better), "meta": self.meta}

    @classmethod
    def from_dict(cls, value) -> "OptimPolicy":
        value = _require_mapping(value, "policy")
        if value.get("schema_version") != SCHEMA_VERSION or value.get("kind") != "policy":
            raise ContractError("policy needs schema_version 1 and kind policy")
        if "gates" in value:
            raise ContractError("policy gates was removed: the promotion gate set is fixed and not configurable")
        budgets = _require_mapping(value.get("budgets", {}), "policy budgets")
        for name in ("max_rollouts", "max_tokens", "max_sandbox_s", "max_wall_s"):
            if name in budgets:
                _require_number(budgets[name], "budget " + name, 1)
        trials = value.get("trials", 1)
        if isinstance(trials, bool) or not isinstance(trials, int) or trials < 1:
            raise ContractError("policy trials must be a positive integer")
        alpha = _require_number(value.get("alpha", 0.05), "policy alpha", 0.0)
        if not 0 < alpha < 1:
            raise ContractError("policy alpha must be between 0 and 1")
        objectives = tuple(value.get("objectives", ("score",)))
        if not objectives or not set(objectives) <= set(OBJECTIVES):
            raise ContractError("policy objectives must be a non-empty subset of " + ", ".join(OBJECTIVES))
        slack = _require_mapping(value.get("regression_slack", {}), "policy regression_slack")
        for metric, allowed in slack.items():
            _require_number(allowed, "regression_slack " + metric, 0.0)
        population = value.get("population", 1)
        if isinstance(population, bool) or not isinstance(population, int) or population < 1:
            raise ContractError("policy population must be a positive integer")
        primary = value.get("primary_metric", "score")
        if not isinstance(primary, str) or not primary:
            raise ContractError("policy primary_metric must be a non-empty score name")
        minibatch = value.get("train_minibatch", 8)
        if isinstance(minibatch, bool) or not isinstance(minibatch, int) or minibatch < 1:
            raise ContractError("policy train_minibatch must be a positive integer")
        lower = value.get("lower_is_better", LOWER_IS_BETTER)
        if isinstance(lower, str) or not isinstance(lower, (list, tuple)) or not all(isinstance(m, str) for m in lower):
            raise ContractError("policy lower_is_better must be a list of score names")
        meta = _require_mapping(value.get("meta", {}), "policy meta")
        for moved in ("primary_metric", "train_minibatch", "lower_is_better"):
            if moved in meta:
                raise ContractError("policy meta." + moved + " moved to a top-level field: " + moved)
        return cls(budgets, trials, alpha, _require_number(value.get("min_effect", 0.0), "policy min_effect", 0.0),
                   objectives, slack, population, primary, minibatch, tuple(lower), meta)

    @property
    def digest(self) -> str:
        return digest(self.to_dict())


def load_files(bundle: AgentBundle, base_dir=None) -> dict:
    """Read the bundle's files from disk: `{relative path: utf-8 text}`.

    `bundle.root` is a filesystem path: absolute, or relative to `base_dir` (default: the
    current working directory). Every file's sha256 is checked against `bundle.files`; a
    missing or differing file is a ContractError. This is the only sanctioned way to turn
    an AgentBundle into the content the optimizer works on.
    """
    root = Path(bundle.root)
    if not root.is_absolute() and base_dir is not None:
        root = Path(base_dir) / root
    files = {}
    for relative, expected in sorted(bundle.files.items()):
        path = root / relative
        if not path.is_file():
            raise ContractError("agent bundle file is missing: " + str(path))
        data = path.read_bytes()
        if digest_bytes(data) != expected:
            raise ContractError("agent bundle file does not match its digest: " + relative)
        files[relative] = data.decode("utf-8")
    return files


def _at_least(level: str, floor: str) -> str:
    return level if RECOVERY_LEVELS.index(level) >= RECOVERY_LEVELS.index(floor) else floor
