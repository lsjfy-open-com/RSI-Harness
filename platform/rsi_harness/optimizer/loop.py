#!/usr/bin/env python3
"""Generation-based evolution loop with promotion gates.

Scope: one `EvolutionLoop.run` per experiment. Per generation and per child:
select a parent from the archive (Pareto coverage over the latest val objective
vectors; the baseline in the first generation), draw a train minibatch
(curriculum or uniform), read the parent's train traces, propose one mutation,
validate it against the bundle surface, screen it on the same train minibatch,
then compare parent and child on all val tasks plus the regression tasks.

Gates (fixed by the project's hard rules; not configurable, `OptimPolicy` has no
`gates` field). All must hold to accept:
  * train screen: on the same train minibatch, every trial of both parent and
    child has the primary metric measured, and the child mean is >= parent mean
    minus `regression_slack[primary]` (0 when absent);
  * val primary metric: `compare_fn` significant, gain > 0 and gain >= min_effect
    (gain is sign-normalised: lower is better for the metrics named in
    `policy.lower_is_better`, default silent_error, cost, latency). That list
    REPLACES the default, it does not merge with it: a policy that names only
    `cost` makes `silent_error` and `latency` higher-is-better again (D26);
  * every metric in `regression_slack`: measured on every trial of both sides,
    and no regression beyond its slack on val or on the regression tasks
    (regressions need no significance to reject);
  * no canary from the sealed splits in the candidate's files.
Missing, unpaired or inconsistent evidence marks the child `failed`; it never
promotes. `None` scores are never treated as zero or as a pass: a metric that is
`None` on any trial of a comparison is unmeasured evidence, not a clean result.

Multiple comparisons (E3's G4), simplest defensible option: every promotion
decision in one run is compared against the same val tasks, so decision number n
of a run is tested at `alpha / n`, where n counts every child that reached the
val stage (accepted, rejected or failed). This is a Bonferroni-style correction:
conservative, and it assumes nothing about the order of the decisions. It is
recorded per child (`p`, `alpha`, `alpha_corrected`, `n_decisions`) in the report
and in the archive's eval record. The proper fix is a sequential design
(always-valid confidence sequences or e-values); it is NOT implemented. Note the
floor: a bootstrap p cannot go below 2 / (n_resamples + 1), so once
`alpha / n` falls below that floor (about 50 decisions at alpha 0.05 with the
default 2000 resamples) no candidate can be promoted in that run. That is the
val set being used up: start a new run on fresh val tasks rather than raising
the budget of comparisons.

Data digest is a convention: the runner writes `trial.meta["dataset_digest"]` on
every trial. The loop enforces it itself for every comparison it makes,
including the train screen (which does not call `compare_fn`): when any trial of
a comparison carries a digest, all of them must carry the same one, else
`EvidenceError`.

Canaries are a contract: `task.meta["canary"]` (a string) or
`task.meta["canaries"]` (a list of strings) on val / regression tasks, plus any
passed explicitly as `canaries=`. The sealed `test` split is reached only
through `final_test`; its docstring holds the seal rules (D27): a `verify_token`
callback is a pre-check that never consumes the seal, and the test evaluation
itself must go through `rsi_harness.runner.run_final_test`.

The loop takes task lists, not an `EvalBundle`, so it cannot see the bundle's
primary metric. The caller must run `rsi_harness.core.check_primary_metric(policy,
eval_bundle)` before wiring the loop (D26); it raises `ContractError` when the
policy and the bundle disagree. The loop does not repeat that check.

One archive per run. A candidate that is already in the archive with anything
but a `failed` verdict is not evaluated again (`already_archived`), and the
Bonferroni counter restarts with every `run`. Two runs that share an archive
(two arms, or two seeds of one arm) would therefore not see the same evidence
for the same candidate. Every run gets its own archive directory.

Coverage and parent selection use per-task val means, not train means: every
candidate that passed the train screen was run on ALL val tasks, so their
per-task vectors are comparable, while train minibatches differ per generation.
Coverage is held in memory for the run only; it is not written to the archive.

Within a generation each child's parent is drawn from the latest val vectors,
which include earlier children of the same generation once they are accepted.

Hard rules:
  * the `test` split is refused everywhere except `final_test`, which needs a
    `frozen_token`;
  * the proposer only ever receives train trials; val and regression evidence
    enters the archive and the report as per-metric aggregates, never as traces;
  * model and environment identity must be identical for every trial of a run;
  * every candidate, including rejected and failed ones, stays in the archive.

Budgets (`policy.budgets`): rollouts are refused before launch when the next
batch would exceed `max_rollouts`; tokens, sandbox seconds and wall clock are
checked after each batch. On exhaustion the loop checkpoints a report with
`status: "budget_exhausted"`, keeps the last verified winner and raises
`BudgetError`.

Limitations: `rollout_fn`, `compare_fn` and the proposer are injected; this
module has only been exercised with fakes. `status: "passed"` means the loop
ran, not that anything improved.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import random
import time

from rsi_harness.core import BudgetError, ContractError, EvidenceError, HarnessError, OptimPolicy, Task, Trial, load_files, tasks_digest
from rsi_harness.core.io import atomic_json, digest
from rsi_harness.core.records import now

from .archive import Archive
from .feedback import TRACE_POLICIES, build_feedback, canary_report
from .mutation import apply_mutation, child_artifacts, content_digest, matches_any, validate_mutation
from .proposer import CandidateView

TRACE_KEYS = ("trace", "traces")
MULTIPLE_COMPARISONS = "bonferroni"
REPORT_NOTES = [
    "status 'passed' means the loop ran every requested generation within budget; it does not mean any candidate improved. See 'improved'.",
    "val and regression evidence is stored as per-metric aggregates only; traces are never written to the archive or this report.",
    "the winner is the accepted candidate with the best (sign-normalised) val mean of the primary metric, or the baseline when nothing was accepted; "
    "it is a local experiment winner, not a deployment. The loop itself never touches the test split (see holdout_used).",
    "the n-th promotion decision of a run is tested at alpha / n (Bonferroni over decisions against the same val set); "
    "'p' is the raw p-value and 'alpha_corrected' the threshold it had to beat. Conservative; no sequential method.",
    "all control flow here has only been verified with injected fakes; evolution effectiveness is unverified (E1, E2).",
]


def default_compare(trials_a, trials_b, metric, alpha=0.05, n_resamples=2000, seed=0, k=1):
    """`rsi_harness.eval.stats.compare`, imported lazily so this module loads without it."""
    from rsi_harness.eval.stats import compare

    return compare(trials_a, trials_b, metric, alpha=alpha, n_resamples=n_resamples, seed=seed, k=k)


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and value not in (float("inf"), float("-inf"))


def _mean(values):
    measured = [float(value) for value in values if _is_number(value)]
    return sum(measured) / len(measured) if measured else None


def _no_traces(value, path="eval") -> None:
    """Safety net: refuse to put a trace anywhere into evidence."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in TRACE_KEYS:
                raise ContractError(path + " must not contain traces")
            _no_traces(item, path + "." + str(key))
    elif isinstance(value, (list, tuple)):
        for item in value:
            _no_traces(item, path)


class EvolutionLoop:
    def __init__(self, policy: OptimPolicy, bundle, archive: Archive, proposer, rollout_fn, compare_fn=None, curriculum=None,
                 clock=None, *, files: dict | None = None, base_dir=None, report_path=None, canaries=None, redact=None,
                 trace_mode: str = "full"):
        """`files=` overrides reading the bundle from disk (for tests; still digest-checked).

        Otherwise the baseline is read with `rsi_harness.core.load_files(bundle, base_dir)`, the
        sanctioned reader: `bundle.root` is absolute, or relative to `base_dir`.
        """
        if not isinstance(policy, OptimPolicy):
            raise ContractError("policy must be an OptimPolicy")
        if not isinstance(archive, Archive):
            raise ContractError("archive must be an Archive")
        for name, item in (("proposer.propose", getattr(proposer, "propose", None)), ("rollout_fn", rollout_fn), ("compare_fn", compare_fn),
                           ("clock", clock), ("redact", redact)):
            if item is not None and not callable(item):
                raise ContractError(name + " must be callable")
        if curriculum is not None and not (callable(getattr(curriculum, "select", None)) and callable(getattr(curriculum, "update", None))):
            raise ContractError("curriculum must expose select(available_tags) and update(tag, reward)")
        if base_dir is not None and not isinstance(base_dir, (str, Path)):
            raise ContractError("base_dir must be a path")
        if files is not None and base_dir is not None:
            raise ContractError("pass either files= or base_dir=, not both")
        self.policy, self.bundle, self.archive, self.proposer = policy, bundle, archive, proposer
        self.rollout_fn, self.compare_fn, self.curriculum = rollout_fn, compare_fn or default_compare, curriculum
        self._clock = clock or time.monotonic
        self._given_files = dict(files) if files is not None else None
        self._base_dir = base_dir
        self._report_path = Path(report_path) if report_path else None
        self._extra_canaries = [item for item in (canaries or ()) if isinstance(item, str) and item]
        self.redact = redact
        if trace_mode not in TRACE_POLICIES:
            raise ContractError("trace_mode must be one of " + ", ".join(TRACE_POLICIES))
        self.trace_mode = trace_mode  # "sanitized" is the control arm of E1: tool names and outcome codes only
        # The settings that decide promotion are policy fields (core validates them); nothing is read from policy.meta.
        self.lower_is_better = tuple(policy.lower_is_better)
        self.primary = policy.primary_metric
        self.train_minibatch = policy.train_minibatch
        self.k = policy.trials
        self._rng = random.Random(0)
        self._rng_seed = 0
        self._notes = set()
        if len(policy.objectives) == 1:
            self._notes.add("single objective: the Pareto front is the set of ties on the best val mean, so parent selection reduces to hill climbing")
        if self.primary not in policy.objectives:
            self._notes.add("primary_metric is not among the policy objectives; it still decides promotion, the objectives only select parents")
        self._reset()

    # -- state, budgets, checkpoints -----------------------------------------------------------

    def _reset(self):
        self._used = {"rollouts": 0, "tokens": 0, "sandbox_s": 0.0}
        self._unmeasured = {"token_trials": 0, "wall_trials": 0, "proposer_calls_without_usage": 0}
        self._decisions = 0  # promotion decisions that reached the val stage in this run; decision n is tested at alpha / n
        self._started = self._clock()
        self._identity = None
        self._val_vectors, self._val_task_scores, self._accepted = {}, {}, {}
        self._materialised = {}
        self._baseline, self._winner = None, None
        self._canaries = list(self._extra_canaries)
        self._report = {"schema_version": 1, "status": "initialized", "generations": [], "winner": None, "budget_used": {},
                        "holdout_used": False, "notes": list(REPORT_NOTES) + sorted(self._notes), "identity": None,
                        "policy": {"digest": self.policy.digest, "objectives": list(self.policy.objectives), "primary_metric": self.primary,
                                   "population": self.policy.population, "trials": self.policy.trials, "alpha": self.policy.alpha,
                                   "min_effect": self.policy.min_effect, "regression_slack": dict(self.policy.regression_slack),
                                   "budgets": dict(self.policy.budgets), "trace_mode": self.trace_mode,
                                   "train_minibatch": self.train_minibatch, "lower_is_better": list(self.lower_is_better),
                                   "multiple_comparisons": MULTIPLE_COMPARISONS}
                        }

    @property
    def report(self) -> dict:
        import copy

        return copy.deepcopy(self._report)

    def _budget_used(self) -> dict:
        return {"rollouts": self._used["rollouts"], "tokens": self._used["tokens"], "sandbox_s": round(self._used["sandbox_s"], 3),
                "wall_s": round(self._clock() - self._started, 3), "unmeasured": dict(self._unmeasured),
                "limits": dict(self.policy.budgets)}

    def _check_budget(self):
        limits = self.policy.budgets
        if "max_rollouts" in limits and self._used["rollouts"] > limits["max_rollouts"]:
            raise BudgetError("rollout budget exhausted")
        if "max_tokens" in limits and self._used["tokens"] > limits["max_tokens"]:
            raise BudgetError("token budget exhausted")
        if "max_sandbox_s" in limits and self._used["sandbox_s"] > limits["max_sandbox_s"]:
            raise BudgetError("sandbox time budget exhausted")
        if "max_wall_s" in limits and self._clock() - self._started > limits["max_wall_s"]:
            raise BudgetError("wall clock budget exhausted")

    def _save(self):
        self._report["budget_used"] = self._budget_used()
        if self._report_path is not None:
            atomic_json(self._report_path, self._report)

    def _note(self, text):
        if text not in self._notes:
            self._notes.add(text)
            self._report["notes"].append(text)

    # -- candidates ----------------------------------------------------------------------------

    def _direction(self, metric: str) -> float:
        return -1.0 if metric in self.lower_is_better else 1.0

    def _baseline_files(self, artifacts: dict) -> dict:
        if self._given_files is not None:
            files = dict(self._given_files)
        else:
            files = load_files(self.bundle, self._base_dir)  # the sanctioned reader: verifies every sha256
        if set(files) != set(artifacts):
            raise ContractError("baseline files do not cover exactly the agent bundle")
        for path, content in files.items():
            if content_digest(content) != artifacts[path]:
                raise ContractError("baseline content does not match the bundle digest for " + path)
        return files

    def _register_baseline(self) -> str:
        artifacts = dict(self.bundle.files)
        candidate = digest(artifacts)
        files = self._baseline_files(artifacts)
        leaked = canary_report(files, self._canaries)["leaked"]
        if leaked:
            raise ContractError("the baseline agent already contains a sealed-split canary")
        self.archive.add({"digest": candidate, "parent": None, "generation": 0, "created_at": now(), "artifacts": artifacts,
                          "mutation": None, "mutation_summary": {"kind": "baseline", "rationale": "agent bundle baseline", "target": None},
                          "proposer_usage": None})
        if self.archive.get(candidate)["status"] == "proposed":
            self.archive.set_status(candidate, "archived")
        self._materialised[candidate] = {"digest": candidate, "files": files, "artifacts": artifacts}
        return candidate

    def _materialize(self, candidate: str) -> dict:
        cached = self._materialised.get(candidate)
        if cached is not None:
            return cached
        record = self.archive.get(candidate)
        files = None
        for ancestor in self.archive.lineage(candidate) + [record]:
            mutation = ancestor.get("mutation")
            if mutation is None:
                if ancestor.get("parent") is not None:
                    raise ContractError("non-baseline candidate without a stored mutation: " + ancestor["digest"])
                files = self._baseline_files(ancestor["artifacts"])
            else:
                files = apply_mutation(files, mutation)
                if child_artifacts(self.archive.get(ancestor["parent"])["artifacts"], mutation) != ancestor["artifacts"]:
                    raise ContractError("stored artifacts do not match the stored mutation for " + ancestor["digest"])
        built = {"digest": candidate, "files": files, "artifacts": dict(record["artifacts"])}
        self._materialised[candidate] = built
        return built

    def _is_evolvable(self, path: str) -> bool:
        return matches_any(self.bundle.evolvable, path) and not matches_any(self.bundle.frozen, path)

    def _view(self, parent: dict) -> CandidateView:
        files = {path: content for path, content in parent["files"].items() if self._is_evolvable(path)}
        artifacts = {path: sha for path, sha in parent["artifacts"].items() if self._is_evolvable(path)}
        lessons = []
        for ancestor in self.archive.lineage(parent["digest"]):
            summary = ancestor.get("mutation_summary") or {}
            decision = (ancestor.get("eval") or {}).get("decision") or {}
            lessons.append({"digest": ancestor["digest"], "generation": ancestor["generation"], "rationale": summary.get("rationale"),
                            "target": summary.get("target"), "outcome": ancestor["status"], "reason": decision.get("reason")})
        return CandidateView(parent["digest"], files, artifacts, tuple(lessons))

    # -- tasks and rollouts ----------------------------------------------------------------------

    @staticmethod
    def _prepare_tasks(train_tasks, val_tasks, regression_tasks) -> dict:
        groups, seen = {}, {}
        for name, items, split in (("train_tasks", train_tasks, "train"), ("val_tasks", val_tasks, "val"),
                                   ("regression_tasks", regression_tasks, "regression")):
            tasks = []
            for item in items or ():
                task = item if isinstance(item, Task) else Task.from_dict(item)
                if task.split == "test":
                    raise ContractError("the test split is sealed: pass it only to final_test with a frozen_token")
                if task.split != split:
                    raise ContractError(name + " must only hold " + split + " tasks; " + task.task_id + " is " + task.split)
                if task.task_id in seen:
                    raise ContractError("task id appears in more than one place: " + task.task_id)
                seen[task.task_id] = split
                tasks.append(task)
            groups[name] = tasks
        if not groups["train_tasks"]:
            raise ContractError("evolution needs at least one train task")
        if not groups["val_tasks"]:
            raise ContractError("promotion needs at least one val task")
        return groups

    def _collect_canaries(self, tasks) -> list:
        for task in tasks:
            value = task.meta.get("canary", task.meta.get("canaries"))
            for item in (value if isinstance(value, (list, tuple)) else [value]):
                if isinstance(item, str) and item and item not in self._canaries:
                    self._canaries.append(item)
        return self._canaries

    def _charge(self, trials):
        self._used["rollouts"] += len(trials)
        for trial in trials:
            total = (trial.tokens or {}).get("total_tokens")
            if isinstance(total, int) and not isinstance(total, bool):
                self._used["tokens"] += total
            else:
                self._unmeasured["token_trials"] += 1
            if _is_number(trial.wall_s):
                self._used["sandbox_s"] += float(trial.wall_s)
            else:
                self._unmeasured["wall_trials"] += 1

    def _check_identity(self, trials):
        for trial in trials:
            identity = {"model": digest(trial.model), "env": digest(trial.env)}
            if self._identity is None:
                self._identity = identity
                self._report["identity"] = dict(identity)
            elif self._identity != identity:
                raise EvidenceError("model or environment identity differs from the rest of the run")

    def _rollout(self, candidate: dict, tasks: list, k: int, seed: int, split: str, *, allow_test: bool = False) -> list:
        if split == "test" and not allow_test:
            raise ContractError("the loop never requests the test split")
        for task in tasks:
            if task.split != split or (task.split == "test" and not allow_test):
                raise ContractError("refusing to roll out a task on split " + task.split)
        expected = len(tasks) * k
        self._check_budget()
        limit = self.policy.budgets.get("max_rollouts")
        if limit is not None and self._used["rollouts"] + expected > limit:
            raise BudgetError("rollout budget exhausted before a " + split + " batch")
        raw = self.rollout_fn({"digest": candidate["digest"], "files": dict(candidate["files"])}, list(tasks), k, seed)
        if not isinstance(raw, (list, tuple)):
            raise EvidenceError("rollout did not return a list of trials")
        trials = [item if isinstance(item, Trial) else Trial.from_dict(item) for item in raw]
        ids = {task.task_id for task in tasks}
        counts = Counter(trial.task_id for trial in trials)
        if len(trials) != expected or any(counts[task_id] != k for task_id in ids) or set(counts) != ids:
            raise EvidenceError("rollout did not return exactly k trials for every " + split + " task")
        for trial in trials:
            if trial.split != split or trial.candidate != candidate["digest"]:
                raise EvidenceError("trial split or candidate does not match the requested rollout")
            if trial.infra_failed:
                raise EvidenceError("trial " + trial.rollout_id + " failed on infrastructure; evidence is incomplete")
        self._charge(trials)
        self._check_identity(trials)
        self._check_budget()
        return trials

    # -- selection ------------------------------------------------------------------------------

    def _pick_minibatch(self, train_tasks: list):
        size = self.train_minibatch
        size = min(size, len(train_tasks))
        tags = sorted({tag for task in train_tasks for tag in task.tags})
        tag = None
        if self.curriculum is not None:
            if tags:
                tag = self.curriculum.select(list(tags))
                if not isinstance(tag, str) or tag not in tags:
                    raise ContractError("curriculum returned a tag that no train task carries")
                tagged = [task for task in train_tasks if tag in task.tags]
                rest = [task for task in train_tasks if tag not in task.tags]
                self._rng.shuffle(tagged)
                self._rng.shuffle(rest)
                batch = tagged + rest
            else:
                self._note("curriculum given but train tasks carry no tags; sampling uniformly")
                batch = list(train_tasks)
                self._rng.shuffle(batch)
        else:
            batch = list(train_tasks)
            self._rng.shuffle(batch)
        return tag, batch[:size]

    def _select_parent(self, index: int) -> str:
        if index == 1 or not self._val_vectors:
            return self._baseline
        vectors = {candidate: {objective: None if value is None else self._direction(objective) * value
                               for objective, value in vector.items()} for candidate, vector in self._val_vectors.items()}
        chosen = self.archive.select_parent(vectors, self._rng, task_scores=self._val_task_scores)
        if chosen is None:
            self._note("no candidate has a complete val objective vector; falling back to the baseline as parent")
            return self._baseline
        return chosen

    def _record_val(self, candidate: str, trials: list):
        self._val_vectors[candidate] = {objective: _mean([trial.score(objective) for trial in trials]) for objective in self.policy.objectives}
        task_ids = sorted({trial.task_id for trial in trials})
        self._val_task_scores[candidate] = {task_id: _mean([trial.score(self.primary) for trial in trials if trial.task_id == task_id])
                                            for task_id in task_ids}

    # -- evidence -------------------------------------------------------------------------------

    def _aggregates(self, trials: list) -> dict:
        metrics = sorted({metric for trial in trials for metric in trial.scores})
        return {"n_trials": len(trials), "metrics": {metric: _mean([trial.scores.get(metric) for trial in trials]) for metric in metrics}}

    def _compare(self, trials_a, trials_b, metric: str, alpha=None) -> dict:
        result = self.compare_fn(trials_a, trials_b, metric, alpha=self.policy.alpha if alpha is None else alpha, k=self.k)
        if not isinstance(result, dict) or not _is_number(result.get("delta")) or "significant" not in result:
            raise EvidenceError("compare_fn returned an incomplete result for " + metric)
        return result

    @staticmethod
    def _complete(trials: list, metric: str) -> bool:
        """True only when the metric is measured on every trial. A `None` anywhere is unmeasured evidence."""
        return bool(trials) and all(trial.score(metric) is not None for trial in trials)

    @staticmethod
    def _any_measured(trials: list, metric: str) -> bool:
        return any(trial.score(metric) is not None for trial in trials)

    @staticmethod
    def _check_dataset(*sides) -> None:
        """Data digest is a convention (`trial.meta["dataset_digest"]`, written by the runner).

        Within one comparison, when any trial carries a digest every trial must carry the same
        one. Absent everywhere means the runner did not write it: nothing to check, and the loop
        does not pretend it did.
        """
        seen = [trial.meta.get("dataset_digest") for trials in sides for trial in trials if "dataset_digest" in trial.meta]
        total = sum(len(trials) for trials in sides)
        if seen and (len(seen) != total or any(not isinstance(item, str) for item in seen) or len(set(seen)) != 1):
            raise EvidenceError("trials of one comparison do not agree on meta dataset_digest; comparison refused")

    def _decide(self, parent_val, child_val, parent_reg, child_reg) -> dict:
        self._decisions += 1
        corrected = self.policy.alpha / self._decisions
        self._check_dataset(parent_val, child_val)
        if child_reg:
            self._check_dataset(parent_reg, child_reg)
        primary = self._compare(parent_val, child_val, self.primary, alpha=corrected)
        delta = float(primary["delta"])
        gain = self._direction(self.primary) * delta
        significant = primary.get("significant") is True and primary.get("paired_complete", True) is True
        decision = {"delta": delta, "p": primary.get("p"), "significant": significant, "reason": None, "regressions": {},
                    "alpha": self.policy.alpha, "alpha_corrected": corrected, "n_decisions": self._decisions,
                    "correction": MULTIPLE_COMPARISONS}
        if not significant:
            decision["reason"] = "not_significant"
        elif gain <= 0:
            decision["reason"] = "primary_not_improved"
        elif gain < self.policy.min_effect:
            decision["reason"] = "effect_below_min"
        for metric, slack in sorted(self.policy.regression_slack.items()):
            for split, (before, after) in (("val", (parent_val, child_val)), ("regression", (parent_reg, child_reg))):
                if not before:
                    continue
                label = split + ":" + metric
                if not (self._any_measured(before, metric) or self._any_measured(after, metric)):
                    decision["regressions"][label] = None
                    if decision["reason"] is None:
                        decision["reason"] = "regression_unmeasured"
                    continue
                if not (self._complete(before, metric) and self._complete(after, metric)):
                    # measured on some trials only: that is missing evidence, never a pass
                    decision["regressions"][label] = None
                    if decision["reason"] is None:
                        decision["reason"] = "regression_evidence_incomplete"
                    continue
                result = self._compare(before, after, metric)
                change = float(result["delta"])
                decision["regressions"][label] = change
                if result.get("paired_complete", True) is not True:
                    if decision["reason"] is None:
                        decision["reason"] = "regression_evidence_incomplete"
                elif self._direction(metric) * change < -slack and decision["reason"] is None:
                    decision["reason"] = "regression_" + split + "_" + metric
        return decision

    def _update_winner(self):
        best = None
        for candidate, value in self._accepted.items():
            if value is None:
                continue
            key = self._direction(self.primary) * value  # sign-normalised: for a lower-is-better primary the cheapest wins
            if best is None or key > best[2]:
                best = (candidate, value, key)
        if best is None:
            self._winner = {"digest": self._baseline, "source": "baseline", "val_primary_mean": None}
        else:
            self._winner = {"digest": best[0], "source": "candidate", "val_primary_mean": best[1]}

    # -- one child ------------------------------------------------------------------------------

    def _fail(self, entry: dict, reason: str, error: BaseException) -> dict:
        candidate = entry.get("digest")
        if candidate and candidate in self.archive:
            status = self.archive.get(candidate)["status"]
            if status == "proposed" or (status == "failed" and entry.get("status") != "failed"):
                self.archive.set_status(candidate, "failed")
        entry.update(status="failed", reason=reason, error_type=type(error).__name__)
        return entry

    def _evolve_child(self, entry: dict, index: int, batch: list, tag, groups: dict, caches: dict) -> dict:
        parent_digest = self._select_parent(index)
        parent = self._materialize(parent_digest)
        entry["parent"] = parent_digest
        seed_train, seed_val, seed_reg = ((self._rng_seed + index * 7919 + offset) % (2 ** 31) for offset in (1, 2, 3))
        try:
            if parent_digest not in caches["train"]:
                caches["train"][parent_digest] = self._rollout(parent, batch, self.k, seed_train, "train")
            parent_train = caches["train"][parent_digest]
            feedback = build_feedback(parent_train, tasks=batch, redact=self.redact, trace_mode=self.trace_mode)
            self._unmeasured["proposer_calls_without_usage"] += 1
            try:
                mutation = self.proposer.propose(self._view(parent), feedback, index)
            except Exception as exc:  # a broken proposal is a failed child, never a repaired one
                entry.update(status="failed", reason="proposer_error", error_type=type(exc).__name__)
                return entry
            usage = self.proposer.last_usage
            total = usage.get("total_tokens") if isinstance(usage, dict) else None
            if isinstance(total, int) and not isinstance(total, bool):
                self._used["tokens"] += total
                self._unmeasured["proposer_calls_without_usage"] -= 1
            self._check_budget()
            ops = validate_mutation(mutation, self.bundle)
            artifacts = child_artifacts(parent["artifacts"], ops)
            child_digest = digest(artifacts)
            entry["digest"] = child_digest
            if child_digest in self.archive:
                existing = self.archive.get(child_digest)
                if child_digest == parent_digest:
                    entry.update(status=existing["status"], reason="no_op_mutation")
                    return entry
                if existing["status"] != "failed":
                    entry.update(status=existing["status"], reason="already_archived")
                    return entry
                entry["status"] = "failed"  # its evaluation never completed: evaluate it again, keep the original record
            child_files = apply_mutation(parent["files"], ops)
            summary = {"rationale": getattr(self.proposer, "last_rationale", None), "target": getattr(self.proposer, "last_target", None),
                       "tag": tag, "mutation_digest": digest(ops)}
            if child_digest not in self.archive:
                self.archive.add({"digest": child_digest, "parent": parent_digest, "generation": index, "created_at": now(), "artifacts": artifacts,
                                  "mutation": ops, "mutation_summary": summary, "proposer_usage": dict(usage) if isinstance(usage, dict) else None})
                entry["status"] = "proposed"
            child = {"digest": child_digest, "files": child_files, "artifacts": artifacts}
            self._materialised[child_digest] = child
            if canary_report(child_files, self._canaries)["leaked"]:
                self.archive.set_status(child_digest, "rejected", eval={"decision": {"reason": "canary_leak"}})
                entry.update(status="rejected", reason="canary_leak")
                return entry
            child_train = self._rollout(child, batch, self.k, seed_train, "train")
            self._check_dataset(parent_train, child_train)  # the train screen does not call compare_fn, so the loop checks itself
            train_eval = {"parent": self._aggregates(parent_train), "child": self._aggregates(child_train)}
            on_tag = {task.task_id for task in batch if tag is None or tag in task.tags}
            parent_side = [trial for trial in parent_train if trial.task_id in on_tag]
            child_side = [trial for trial in child_train if trial.task_id in on_tag]
            if not (self._complete(parent_side, self.primary) and self._complete(child_side, self.primary)):
                self.archive.set_status(child_digest, "failed")  # failures carry no eval: a later retry must be able to write it
                entry.update(status="failed", reason="unmeasured_train_score")
                return entry
            parent_mean = _mean([trial.score(self.primary) for trial in parent_side])
            child_mean = _mean([trial.score(self.primary) for trial in child_side])
            entry["train_delta"] = child_mean - parent_mean
            # sign-normalised, so a lower-is-better primary metric (e.g. cost) is screened in the right direction
            if self._direction(self.primary) * (child_mean - parent_mean) < -self.policy.regression_slack.get(self.primary, 0.0):
                self.archive.set_status(child_digest, "rejected", eval={"train": train_eval, "decision": {"reason": "train_regression", "train_delta": entry["train_delta"]}})
                entry.update(status="rejected", reason="train_regression")
                return entry
            if parent_digest not in caches["val"]:
                caches["val"][parent_digest] = self._rollout(parent, groups["val_tasks"], self.k, seed_val, "val")
            parent_val = caches["val"][parent_digest]
            child_val = self._rollout(child, groups["val_tasks"], self.k, seed_val, "val")
            parent_reg, child_reg = [], []
            if groups["regression_tasks"]:
                if parent_digest not in caches["regression"]:
                    caches["regression"][parent_digest] = self._rollout(parent, groups["regression_tasks"], self.k, seed_reg, "regression")
                parent_reg = caches["regression"][parent_digest]
                child_reg = self._rollout(child, groups["regression_tasks"], self.k, seed_reg, "regression")
            self._record_val(parent_digest, parent_val)
            self._record_val(child_digest, child_val)
            decision = self._decide(parent_val, child_val, parent_reg, child_reg)
            accepted = decision["reason"] is None
            evidence = {"train": train_eval, "val": {"parent": self._aggregates(parent_val), "child": self._aggregates(child_val)},
                        "regression": {"parent": self._aggregates(parent_reg), "child": self._aggregates(child_reg)} if child_reg else None,
                        "decision": decision}
            _no_traces(evidence)
            self.archive.set_status(child_digest, "accepted" if accepted else "rejected", eval=evidence)
            entry.update(status="accepted" if accepted else "rejected", reason="accepted" if accepted else decision["reason"],
                         delta=decision["delta"], p=decision["p"], alpha_corrected=decision["alpha_corrected"],
                         n_decisions=decision["n_decisions"], regressions=decision["regressions"])
            if accepted:
                self._accepted[child_digest] = self._val_vectors[child_digest][self.primary]
            self._update_winner()
            return entry
        except BudgetError:
            entry["reason"] = "budget_exhausted"
            raise
        except EvidenceError as exc:
            return self._fail(entry, "evidence_error", exc)
        except ContractError as exc:
            return self._fail(entry, "contract_error", exc)
        except HarnessError as exc:
            return self._fail(entry, "harness_error", exc)

    # -- generations ----------------------------------------------------------------------------

    def _run_generation(self, index: int, groups: dict):
        tag, batch = self._pick_minibatch(groups["train_tasks"])
        entry = {"index": index, "tag": tag, "train_task_ids": [task.task_id for task in batch], "children": []}
        self._report["generations"].append(entry)
        self._save()
        caches = {"train": {}, "val": {}, "regression": {}}
        for _ in range(self.policy.population):
            child = {"digest": None, "parent": None, "status": "failed", "reason": None, "delta": None, "p": None,
                     "alpha_corrected": None, "n_decisions": None}
            entry["children"].append(child)  # attached before any work so a checkpoint always shows the child in flight
            self._save()
            self._evolve_child(child, index, batch, tag, groups, caches)
            self._save()
        if self.curriculum is not None and tag is not None:
            rewards = [child["train_delta"] for child in entry["children"] if _is_number(child.get("train_delta"))]
            if rewards:
                self.curriculum.update(tag, sum(rewards) / len(rewards))

    def _finalize(self):
        statuses = Counter(child["status"] for generation in self._report["generations"] for child in generation["children"])
        self._report["winner"] = dict(self._winner) if self._winner else None
        self._report["summary"] = {"children": sum(statuses.values()), "accepted": statuses.get("accepted", 0),
                                   "rejected": statuses.get("rejected", 0), "failed": statuses.get("failed", 0),
                                   "proposed": statuses.get("proposed", 0), "archived": statuses.get("archived", 0),
                                   "promotion_decisions": self._decisions,
                                   "improved": bool(self._winner and self._winner["source"] == "candidate")}
        self._report["canaries_checked"] = len(self._canaries)
        self._save()

    def run(self, generations: int, rng_seed: int = 0, train_tasks=(), val_tasks=(), regression_tasks=()) -> dict:
        """Run `generations` rounds of `policy.population` children. See the module docstring."""
        if isinstance(generations, bool) or not isinstance(generations, int) or generations < 1:
            raise ContractError("generations must be a positive integer")
        if isinstance(rng_seed, bool) or not isinstance(rng_seed, int):
            raise ContractError("rng_seed must be an integer")
        groups = self._prepare_tasks(train_tasks, val_tasks, regression_tasks)
        self._rng = random.Random(rng_seed)
        self._rng_seed = rng_seed
        self._reset()
        self._collect_canaries(groups["val_tasks"] + groups["regression_tasks"])
        self._baseline = self._register_baseline()
        self._winner = {"digest": self._baseline, "source": "baseline", "val_primary_mean": None}
        # Per task set, `core.tasks_digest`: the same order-independent value as EvalBundle.public_view()["splits"][...]["digest"],
        # so a report can be matched against the eval bundle it ran on.
        self._report.update(status="running", dataset={name: tasks_digest(tasks) for name, tasks in groups.items()})
        self._save()
        try:
            for index in range(1, generations + 1):
                self._check_budget()
                self._run_generation(index, groups)
            self._report["status"] = "passed"
        except BudgetError:
            self._report["status"] = "budget_exhausted"
            self._finalize()
            raise
        except BaseException:
            self._report["status"] = "failed"
            self._finalize()
            raise
        self._finalize()
        return self.report

    def final_test(self, candidate, tasks, frozen_token: str, *, k: int = None, seed: int = 0, verify_token=None) -> dict:
        """Run a frozen candidate on the test split. The only place `test` is allowed.

        The token is required but never stored. Trials are returned to the caller;
        only aggregates are checkpointed into the report.

        `verify_token`, when given, is a PRE-CHECK. It is called as
        `verify_token(frozen_token, candidate_digest, eval_digest)` before any
        rollout, and if it raises nothing runs and the report is untouched. It
        never consumes the seal (D27), so passing it does not by itself make
        this a sanctioned test evaluation: the test rollouts must go through
        `rsi_harness.runner.run_final_test`, which verifies the seal again and
        consumes it before the first rollout. `rsi_harness.runner.seal_verifier(seal,
        model, env)` is the ready-made callback. This method launches its rollouts
        through the injected `rollout_fn` and cannot check that `rollout_fn` did
        go through `run_final_test`: wire the test-split `rollout_fn` as an
        adapter that calls `run_final_test` with the token closed over.

        `eval_digest` is `rsi_harness.core.tasks_digest(tasks)` (D25):
        order-independent, so the same tasks in another order give the same
        digest, and equal to `EvalBundle.public_view()["splits"]["test"]["digest"]`
        and to what `TestSeal.seal` / `run_final_test` compare against. Seal
        that value; an order-dependent digest can never match a seal.

        When `verify_token` is None the loop only checks that the token is
        non-empty: THE CALLER MUST THEN VERIFY THE TOKEN (e.g. `TestSeal.verify`)
        BEFORE CALLING THIS.
        """
        if not isinstance(frozen_token, str) or not frozen_token.strip():
            raise ContractError("the test split requires an explicit frozen_token")
        prepared = []
        for item in tasks or ():
            task = item if isinstance(item, Task) else Task.from_dict(item)
            if task.split != "test":
                raise ContractError("final_test only accepts test tasks; " + task.task_id + " is " + task.split)
            prepared.append(task)
        if not prepared:
            raise ContractError("final_test needs at least one test task")
        trials_k = self.k if k is None else k
        if isinstance(trials_k, bool) or not isinstance(trials_k, int) or trials_k < 1:
            raise ContractError("k must be a positive integer")
        if isinstance(candidate, str):
            candidate = self._materialize(candidate)
        elif isinstance(candidate, dict) and isinstance(candidate.get("files"), dict):
            artifacts = {path: content_digest(content) for path, content in candidate["files"].items()}
            candidate = {"digest": candidate.get("digest") or digest(artifacts), "files": dict(candidate["files"]), "artifacts": artifacts}
            if candidate["digest"] != digest(artifacts):
                raise ContractError("candidate digest does not match its files")
        else:
            raise ContractError("candidate must be a digest or {digest, files}")
        if verify_token is not None:
            if not callable(verify_token):
                raise ContractError("verify_token must be callable")
            eval_digest = tasks_digest(prepared)  # order-independent (D25): the same value a seal is made of
            verify_token(frozen_token, candidate["digest"], eval_digest)  # raises => nothing runs
        if self._report.get("status") == "initialized":
            self._reset()
        try:
            trials = self._rollout(candidate, prepared, trials_k, seed, "test", allow_test=True)
        except BudgetError:
            self._report["status"] = "budget_exhausted"
            self._save()
            raise
        self._report["holdout_used"] = True
        self._report["final_test"] = {"digest": candidate["digest"], "n_trials": len(trials), "metrics": self._aggregates(trials)}
        self._save()
        return {"digest": candidate["digest"], "metrics": self._aggregates(trials), "trials": trials}
