#!/usr/bin/env python3
"""Command line for the evolution platform.

    python -m rsi_harness.cli dataset     --out DIR [--seed 0] [--preset small]   build the synthetic telecom dataset
    python -m rsi_harness.cli smoke       --dataset DIR --run-dir DIR    end-to-end control-flow check, no model
    python -m rsi_harness.cli evolve      --dataset DIR --run-dir DIR --catalog models.json --model M  real model pool
    python -m rsi_harness.cli freeze      --run-dir DIR                  seal the winner for the test split
    python -m rsi_harness.cli final-test  --run-dir DIR --token T        spend the seal, once
    python -m rsi_harness.cli report      --run-dir DIR                  print a run's report

What each command is worth:
- `dataset`, `smoke`, `freeze`, `final-test`, `report` run in-process with stdlib only. `smoke`
  uses the scripted fixtures in `rsi_harness.scripted`: it proves control flow and nothing else.
- `evolve` with a real endpoint and `final-test` in that mode are STATE = "需节点验证": the HTTP
  client has never been run against a real model service, and no real evolution has been run.
- The test split is reached only by `final-test`, which needs a token from `freeze` (one seal,
  spent before the first rollout). `smoke` calls the same two steps itself.

Exit codes: 0 = the command did what was asked; 2 = refused or invalid input (nothing ran, or nothing
changed); 3 = the loop ran but NOT ONE candidate was evaluated (every child failed, typically the model
service was unreachable). Such a run has a report, but it is not a result, and `freeze` refuses it.

Under-powered runs are refused by default: with too few val tasks a real gain cannot be told
from noise (E3). `--allow-underpowered` overrides this and is recorded in the report.

Secrets: the model endpoint and key come from the environment (`RSI_MODEL_ENDPOINT`,
`RSI_MODEL_KEY`). Neither is ever written under the run directory.
"""
from __future__ import annotations

import argparse
import functools
import hashlib
import json
from pathlib import Path
import sys

from .core import ContractError, OptimPolicy, check_primary_metric, tasks_digest
from .core.bundles import AgentBundle, EvalBundle
from .core.io import atomic_json, digest_bytes, digest_file, read_json
from .core.records import Task

PRIMARY_METRIC = "score"
RUN_FILE = "run.json"
FROZEN_FILE = "frozen.json"


# ---- dataset and bundles --------------------------------------------------------------------------

def load_dataset(dataset_dir) -> tuple[list[Task], dict]:
    """Tasks from `tasks.jsonl`, after checking the database digest against the manifest."""
    dataset_dir = Path(dataset_dir)
    manifest = read_json(dataset_dir / "manifest.json")
    if manifest.get("db", {}).get("sha256") != digest_file(dataset_dir / manifest["db"]["path"]):
        raise ContractError("database does not match manifest.json (db sha256 differs)")
    tasks = [Task.from_dict(json.loads(line)) for line in (dataset_dir / "tasks.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    if len(tasks) != manifest["tasks_file"]["count"]:
        raise ContractError("tasks.jsonl does not match manifest.json (task count differs)")
    return tasks, manifest


def eval_bundle_for(tasks, eval_id: str) -> EvalBundle:
    return EvalBundle.from_dict({"schema_version": 1, "kind": "eval", "id": eval_id, "version": "1",
                                 "primary_metric": PRIMARY_METRIC, "tasks": [task.to_dict() for task in tasks],
                                 "scorer": {"kind": "telecom_nlq.evaluator"}})


def agent_bundle_for(run_dir, files: dict, evolvable, frozen, bundle_id="baseline", version="0.1.0") -> AgentBundle:
    """Write the baseline files under `run_dir/baseline` and return an AgentBundle rooted there."""
    root = Path(run_dir) / "baseline"
    for relative, content in sorted(files.items()):
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
    digests = {relative: digest_bytes((content.encode("utf-8") if isinstance(content, str) else content))
               for relative, content in sorted(files.items())}
    return AgentBundle.from_dict({"schema_version": 1, "kind": "agent", "id": bundle_id, "version": version, "root": str(root),
                                  "entrypoint": ["python3", "-c", "import rsi_harness.workloads.telecom_nlq.agent"],
                                  "files": digests, "evolvable": list(evolvable), "frozen": list(frozen)})


def _by_split(tasks) -> dict:
    return {split: [task for task in tasks if task.split == split] for split in ("train", "val", "regression", "test")}


# ---- power ----------------------------------------------------------------------------------------

def power_report(n_val: int, min_effect: float, k: int, alpha: float, base_pass_rate: float | None) -> dict:
    """What the val set can and cannot detect. Model calculation (E3), not a measurement."""
    from .eval.stats import min_detectable_effect, required_tasks

    report = {"n_val": n_val, "min_effect": min_effect, "k": k, "alpha": alpha,
              "required_tasks_at_base_rate_0_5": required_tasks(min_effect, 0.5, k=k, alpha=alpha)}
    if base_pass_rate is not None and 0.0 < base_pass_rate < 1.0:
        report["min_detectable_effect_at_observed_base_rate"] = min_detectable_effect(n_val, base_pass_rate, k=k, alpha=alpha)
    elif base_pass_rate is not None:
        report["min_detectable_effect_at_observed_base_rate"] = None
        report["note"] = "observed base rate is 0 or 1 on val; the power model does not apply, treat the run as under-powered"
    report["underpowered"] = n_val < report["required_tasks_at_base_rate_0_5"]
    return report


# ---- wiring ---------------------------------------------------------------------------------------

class Run:
    """Everything a run needs, rebuilt the same way by every command from `run.json`."""

    def __init__(self, run_dir):
        self.dir = Path(run_dir)
        self.spec = read_json(self.dir / RUN_FILE)
        if (not isinstance(self.spec, dict) or self.spec.get("schema_version") != 1 or not isinstance(self.spec.get("dataset"), str)
                or not isinstance(self.spec.get("policy"), dict) or not isinstance(self.spec.get("agent_bundle"), dict)):
            raise ContractError("not a run directory: " + str(self.dir / RUN_FILE) + " is missing or is not a run spec of this version")
        self.tasks, self.manifest = load_dataset(self.spec["dataset"])
        self.groups = _by_split(self.tasks)
        self.eval_bundle = eval_bundle_for(self.tasks, self.spec["eval_id"])
        self.policy = OptimPolicy.from_dict(self.spec["policy"])
        check_primary_metric(self.policy, self.eval_bundle)
        if self.spec["eval_digests"] != {s: d["digest"] for s, d in self.eval_bundle.public_view()["splits"].items()}:
            raise ContractError("the dataset changed since the run was started (split digests differ from run.json)")
        self.workload = self._workload()
        self.env = self.workload.env_identity()
        if self.spec["env"] != self.env:
            raise ContractError("the environment changed since the run was started (env identity differs from run.json)")
        from .eval.checks import available
        from .runner import RolloutContext

        entry = self.catalog.get(self.spec["model"])
        # `chat` forwards to the gateway, which is built on first use: `freeze` and `report` need the
        # catalog's model identity but never talk to a model, so they must not demand an endpoint.
        self.ctx = RolloutContext(lambda *args, **kwargs: self.gateway.chat(*args, **kwargs), self.spec["model"],
                                  model_identity={"name": entry.name, "fingerprint": entry.fingerprint}, env=self.env,
                                  dataset_digests=self.spec["eval_digests"], checks=available(),
                                  price_per_mtok=dict(entry.cost_per_mtok) if entry.cost_per_mtok else None)

    @functools.cached_property
    def catalog(self):
        from .model import Catalog

        return Catalog(read_json(self.spec["catalog_file"]) if self.spec.get("catalog_file") else self.spec["catalog"])

    @functools.cached_property
    def gateway(self):
        from .model import ModelGateway, TokenBudget

        if self.spec["mode"] == "smoke":
            from .scripted import SmokeClient

            client = _SmokeTransport(SmokeClient(self.tasks))
        else:
            from .model.gateway import HttpChatClient

            client = HttpChatClient.from_env()  # ContractError when RSI_MODEL_ENDPOINT is not set
        return ModelGateway(client, self.catalog, TokenBudget(max_total_tokens=self.policy.budgets.get("max_tokens")))

    def _workload(self):
        from .workloads import load_workload

        return load_workload(self.spec["workload"], Path(self.spec["dataset"]) / self.manifest["db"]["path"])

    def proposer(self):
        if self.spec["mode"] == "smoke":
            from .optimizer.proposer import ScriptedProposer
            from .scripted import smoke_mutations

            prompt = (self.dir / "baseline" / "prompt.md").read_text(encoding="utf-8")
            return ScriptedProposer(smoke_mutations(prompt))
        from .optimizer.proposer import ReflectiveProposer

        return ReflectiveProposer(self.gateway, self.spec["proposer_model"], evolvable=self.spec["evolvable"],
                                  frozen=self.spec["frozen"], seed=self.spec.get("proposer_seed", 0))

    def rollout_fn(self, seal, token=None):
        """`rollout_fn(candidate_view, tasks, k, seed)`: open splits through `run_suite`, the test split
        through `run_final_test` with the seal token."""
        from .runner import final_test_rollout, suite_rollout

        open_splits = suite_rollout(self.workload, self.ctx, self.spec.get("max_workers", 1))
        sealed = final_test_rollout(seal, token, self.workload, self.ctx, self.spec.get("max_workers", 1)) if token else None
        seen = {}

        def rollout(candidate_view, tasks, k, seed):
            seen[candidate_view["digest"]] = dict(candidate_view["files"])
            if tasks and tasks[0].split == "test":
                if sealed is None:
                    raise ContractError("the test split needs a frozen_token: run `freeze`, then `final-test --token`")
                return sealed(candidate_view, tasks, k, seed)
            return open_splits(candidate_view, tasks, k, seed)

        rollout.seen = seen
        return rollout


class _SmokeTransport:
    """Adapts `scripted.SmokeClient` to the gateway's `complete()` so the smoke run goes through
    the gateway (parsing, budgets, served-model identity) like a real run would."""

    def __init__(self, client):
        self.client = client

    def complete(self, provider_name, messages, tools=None, seed=0, temperature=None, timeout_s=None):
        reply = self.client.chat(provider_name, messages, tools, seed, temperature)
        message = {"role": "assistant", "content": reply.content}
        if reply.tool_calls:
            message["tool_calls"] = [{"id": call.get("id") or "call", "type": "function",
                                      "function": {"name": call["name"], "arguments": json.dumps(call["arguments"], ensure_ascii=False)}}
                                     for call in reply.tool_calls]
        return {"choices": [{"message": message, "finish_reason": "tool_calls" if reply.tool_calls else "stop"}],
                "model": "smoke-scripted", "usage": dict(reply.usage)}


def _write_spec(run_dir, dataset, policy, mode, model, catalog, catalog_file, proposer_model, trace_mode, allow_underpowered, **extra):
    run_dir = Path(run_dir)
    if (run_dir / RUN_FILE).exists():
        raise ContractError("run directory already holds a run: " + str(run_dir / RUN_FILE) + " (use a new directory)")
    tasks, manifest = load_dataset(dataset)
    eval_bundle = eval_bundle_for(tasks, run_dir.name)
    check_primary_metric(policy, eval_bundle)
    from .workloads import load_workload
    from .workloads.telecom_nlq.harness import BASELINE_ID, EVOLVABLE, FROZEN
    from .workloads.telecom_nlq.workload import TelecomNlqWorkload

    files = TelecomNlqWorkload.baseline_files()
    bundle = agent_bundle_for(run_dir, files, EVOLVABLE, FROZEN, bundle_id=BASELINE_ID)
    n_val = sum(1 for task in tasks if task.split == "val")
    power = power_report(n_val, policy.min_effect, policy.trials, policy.alpha, None)
    if power["underpowered"] and not allow_underpowered:
        raise ContractError("under-powered: val has {} tasks, detecting an effect of {} at alpha {} needs about {}. "
                            "Pass --allow-underpowered to run anyway (the report will say so).".format(
                                n_val, policy.min_effect, policy.alpha, power["required_tasks_at_base_rate_0_5"]))
    spec = {"schema_version": 1, "dataset": str(Path(dataset).resolve()), "db_sha256": manifest["db"]["sha256"],
            "eval_id": eval_bundle.id, "eval_digests": {s: d["digest"] for s, d in eval_bundle.public_view()["splits"].items()},
            "policy": policy.to_dict(), "mode": mode, "model": model, "catalog": catalog, "catalog_file": str(Path(catalog_file).resolve()) if catalog_file else None,
            "proposer_model": proposer_model, "trace_mode": trace_mode, "workload": "telecom_nlq",
            "agent_bundle": bundle.to_dict(), "baseline_digest": bundle.digest, "evolvable": list(bundle.evolvable), "frozen": list(bundle.frozen),
            "power": power, "allow_underpowered": bool(allow_underpowered)}
    spec.update(extra)
    spec["env"] = load_workload("telecom_nlq", Path(dataset) / manifest["db"]["path"]).env_identity()
    run_dir.mkdir(parents=True, exist_ok=True)
    atomic_json(run_dir / RUN_FILE, spec)
    try:
        return Run(run_dir)
    except BaseException:
        # `Run` rebuilds everything from the spec (dataset, catalog, model client, environment). If that
        # fails, the directory must not keep a run.json: the next attempt would be refused as a reuse.
        (run_dir / RUN_FILE).unlink(missing_ok=True)
        raise


# ---- commands -------------------------------------------------------------------------------------

PRESETS = {"default": {}, "small": {"days": 4, "cities": 3, "sites_per_city": 2, "cells_per_site": 4}}


def cmd_dataset(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="rsi dataset")
    parser.add_argument("--out", required=True)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--task-seed", type=int, default=0)
    parser.add_argument("--preset", choices=sorted(PRESETS), default="default",
                        help="'small' builds in about a second with every split non-empty (tests, demos); it is even more under-powered")
    args = parser.parse_args(argv)
    from .workloads.telecom_nlq.workload import build_dataset

    manifest = build_dataset(args.out, seed=args.seed, task_seed=args.task_seed, **PRESETS[args.preset])
    print(json.dumps({"out": str(args.out), "db_sha256": manifest["db"]["sha256"], "bytes": manifest["db"]["bytes"],
                      "tasks": manifest["tasks_file"]["count"],
                      "splits": {s: v["tasks"] for s, v in manifest["splits"].items()}}, ensure_ascii=False, indent=1))
    return 0


def _policy_from(argv_parser, argv) -> tuple[OptimPolicy, argparse.Namespace]:
    args = argv_parser.parse_args(argv)
    policy = OptimPolicy.from_dict(read_json(args.policy)) if args.policy else OptimPolicy.from_dict(
        {"schema_version": 1, "kind": "policy", "min_effect": args.min_effect, "trials": args.trials, "alpha": args.alpha,
         "population": args.population, "train_minibatch": args.train_minibatch, "objectives": ["score"],
         "budgets": {"max_rollouts": args.max_rollouts}})
    return policy, args


def _loop_arguments(parser):
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--generations", type=int, default=2)
    parser.add_argument("--policy", help="policy JSON; overrides the individual options below")
    parser.add_argument("--min-effect", type=float, default=0.1, help="absolute fraction: 0.1 means 10 percentage points")
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--alpha", type=float, default=0.05)
    parser.add_argument("--population", type=int, default=1)
    parser.add_argument("--train-minibatch", type=int, default=8)
    parser.add_argument("--max-rollouts", type=int, default=4000)
    parser.add_argument("--max-workers", type=int, default=1)
    parser.add_argument("--trace-mode", choices=("full", "sanitized"), default="full")
    parser.add_argument("--allow-underpowered", action="store_true")
    parser.add_argument("--rng-seed", type=int, default=0)


def cmd_smoke(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="rsi smoke")
    _loop_arguments(parser)
    parser.add_argument("--evolve-only", action="store_true",
                        help="stop after the loop; run `freeze` and `final-test` as separate commands")
    policy, args = _policy_from(parser, argv)
    run = _write_spec(args.run_dir, args.dataset, policy, "smoke", "smoke", {"smoke": {"fingerprint": "scripted"}}, None, "smoke",
                      args.trace_mode, args.allow_underpowered, max_workers=args.max_workers, generations=args.generations)
    report = run_loop(run, args.generations, args.rng_seed)
    if args.evolve_only:
        print(json.dumps({"mode": "smoke", "what_this_proves": "control flow only; the improvement is scripted into the fixture",
                          "improved": report["summary"]["improved"], "accepted": report["summary"]["accepted"], "test_split": "untouched",
                          "run_dir": str(run.dir), "next": "freeze --run-dir, then final-test --token"}, ensure_ascii=False, indent=1))
        return 0
    token = do_freeze(run)["token"]
    final = do_final_test(run, token)
    print(json.dumps({"mode": "smoke", "what_this_proves": "control flow only; the improvement is scripted into the fixture",
                      "improved": report["summary"]["improved"], "accepted": report["summary"]["accepted"],
                      "winner": report["winner"]["source"], "test": final["summary"], "run_dir": str(run.dir)}, ensure_ascii=False, indent=1))
    return 0


def cmd_evolve(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="rsi evolve")
    _loop_arguments(parser)
    parser.add_argument("--catalog", required=True, help="model catalog JSON: name -> {fingerprint, provider_name, served_names?, cost_per_mtok?}")
    parser.add_argument("--model", required=True)
    parser.add_argument("--proposer-model", default=None)
    parser.add_argument("--proposer-seed", type=int, default=0)
    policy, args = _policy_from(parser, argv)
    run = _write_spec(args.run_dir, args.dataset, policy, "http", args.model, None, args.catalog, args.proposer_model or args.model,
                      args.trace_mode, args.allow_underpowered, max_workers=args.max_workers, generations=args.generations,
                      proposer_seed=args.proposer_seed)
    report = run_loop(run, args.generations, args.rng_seed)
    print(json.dumps({"mode": "http", "improved": report["summary"]["improved"], "summary": report["summary"],
                      "winner": report["winner"], **verdict(report),
                      "next": "review the report, then `freeze --run-dir {}`".format(args.run_dir)}, ensure_ascii=False, indent=1))
    return EXIT_NOTHING_EVALUATED if nothing_evaluated(report) else 0


def run_loop(run: Run, generations: int, rng_seed: int) -> dict:
    from .optimizer import Archive, EvolutionLoop
    from .runner import TestSeal

    seal = TestSeal(run.dir / "seals")
    archive = Archive(run.dir / "archive")
    rollout = run.rollout_fn(seal)
    loop = EvolutionLoop(run.policy, AgentBundle.from_dict(run.spec["agent_bundle"]), archive, run.proposer(), rollout,
                         files=None, base_dir=None, report_path=run.dir / "report.json", trace_mode=run.spec["trace_mode"])
    report = loop.run(generations, rng_seed=rng_seed, train_tasks=run.groups["train"], val_tasks=run.groups["val"],
                      regression_tasks=run.groups["regression"])
    # The loop writes report.json itself; add what only this layer knows.
    winner = report.get("winner") or {}
    files = rollout.seen.get(winner.get("digest"))
    summary = {"winner_files_written": False}
    if files is not None:
        out = run.dir / "winner"
        for relative, content in sorted(files.items()):
            target = out / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
        atomic_json(out / "winner.json", {"digest": winner["digest"], "source": winner.get("source"),
                                          "files": {k: hashlib.sha256(v.encode("utf-8")).hexdigest() for k, v in sorted(files.items()) if isinstance(v, str)}})
        summary["winner_files_written"] = True
    report = loop.report
    report["gateway_usage"] = run.gateway.usage()
    report["power"] = run.spec["power"]
    report["mode"] = run.spec["mode"]
    atomic_json(run.dir / "report.json", report)
    return report


def do_freeze(run: Run) -> dict:
    from .runner import TestSeal

    if (run.dir / FROZEN_FILE).exists():
        raise ContractError("this run is already frozen; a seal is created once")
    report = read_json(run.dir / "report.json")
    winner = report.get("winner") or {}
    if not winner.get("digest"):
        raise ContractError("the run has no winner to freeze")
    if report.get("status") != "passed" and report.get("status") != "budget_exhausted":
        raise ContractError("the run did not finish (status " + str(report.get("status")) + ")")
    if nothing_evaluated(report):
        raise ContractError("nothing was evaluated: every candidate failed before it was judged, so sealing the baseline would "
                            "spend the test seal on an unmeasured run (see `report`)")
    seal = TestSeal(run.dir / "seals")
    token = seal.seal(winner["digest"], run.spec["eval_digests"]["test"], run.ctx.model_identity, run.env)
    frozen = {"token": token, "candidate_digest": winner["digest"], "winner_source": winner.get("source"),
              "eval_digest": run.spec["eval_digests"]["test"], "model": run.ctx.model_identity, "env": run.env,
              "note": "the token permits ONE evaluation on the test split; anyone holding it can spend it"}
    atomic_json(run.dir / FROZEN_FILE, frozen)
    return frozen


def do_final_test(run: Run, token: str, k: int | None = None) -> dict:
    from .optimizer import Archive, EvolutionLoop
    from .runner import TestSeal, seal_verifier

    seal = TestSeal(run.dir / "seals")
    frozen = read_json(run.dir / FROZEN_FILE)
    if frozen.get("token") != token:
        raise ContractError("token does not belong to this run's seal")
    archive = Archive(run.dir / "archive")
    if hasattr(archive, "reload"):
        archive.reload()
    rollout = run.rollout_fn(seal, token)
    # No report_path on purpose: a loop built here starts with an empty report, and letting it
    # write would replace the evolution report (generations, power, usage) with "initialized".
    loop = EvolutionLoop(run.policy, AgentBundle.from_dict(run.spec["agent_bundle"]), archive, run.proposer(), rollout,
                         trace_mode=run.spec["trace_mode"])
    result = loop.final_test(frozen["candidate_digest"], run.groups["test"], token, k=k, seed=0,
                             verify_token=seal_verifier(seal, run.ctx.model_identity, run.env))
    trials = result.get("trials", [])
    scored = [t for t in trials if not t.infra_failed]
    summary = {"n_tasks": len(run.groups["test"]), "n_trials": len(trials), "k": k or run.policy.trials,
               "infra_failed": len(trials) - len(scored), "metrics": result.get("metrics"),
               "primary_mean": _mean([t.score(PRIMARY_METRIC) for t in scored]), "seal_used": seal.used(token),
               "candidate_digest": frozen["candidate_digest"], "winner_source": frozen.get("winner_source"),
               "what_this_is": "one measurement from the seal's single spend; nothing is compared with it and it selects nothing"}
    atomic_json(run.dir / "final-test.json", {"token_fingerprint": hashlib.sha256(token.encode()).hexdigest()[:16], "summary": summary})
    report = read_json(run.dir / "report.json")
    report["holdout_used"] = True
    report["final_test"] = summary
    atomic_json(run.dir / "report.json", report)
    return {"summary": summary}


EXIT_NOTHING_EVALUATED = 3


def nothing_evaluated(report: dict) -> bool:
    """True when every child of the run failed before it could be judged.

    The loop reports such a run as status 'passed' (it did run every generation), names the
    baseline as winner and records zero rollouts. That is accurate and easy to misread, so the
    commands turn it into an exit code and a sentence instead of leaving it to the reader.
    """
    summary = (report or {}).get("summary") or {}
    children = summary.get("children") or 0
    return children > 0 and summary.get("failed") == children


def verdict(report: dict) -> dict:
    summary = report.get("summary") or {}
    usage = report.get("gateway_usage") or {}
    if nothing_evaluated(report):
        return {"verdict": "nothing_evaluated",
                "detail": "every candidate ({}) failed before it was judged; {} rollout(s) ran; the model gateway completed {} call(s) "
                          "after {} retried attempt(s). This is not a result: find the cause in the children's "
                          "reason / error_type, then start a new run.".format(
                              summary.get("failed"), (report.get("budget_used") or {}).get("rollouts"),
                              usage.get("calls"), usage.get("retries"))}
    return {"verdict": "evaluated", "detail": "{} candidate(s) judged, {} accepted, {} rejected, {} failed for other reasons".format(
        summary.get("children"), summary.get("accepted"), summary.get("rejected"), summary.get("failed"))}


def _mean(values):
    values = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return sum(values) / len(values) if values else None


def cmd_freeze(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="rsi freeze")
    parser.add_argument("--run-dir", required=True)
    args = parser.parse_args(argv)
    frozen = do_freeze(Run(args.run_dir))
    print(json.dumps({"frozen": str(Path(args.run_dir) / FROZEN_FILE), "candidate_digest": frozen["candidate_digest"],
                      "winner_source": frozen["winner_source"]}, ensure_ascii=False, indent=1))
    return 0


def cmd_final_test(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="rsi final-test")
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--token", required=True)
    parser.add_argument("--k", type=int, default=None)
    args = parser.parse_args(argv)
    result = do_final_test(Run(args.run_dir), args.token, args.k)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


def cmd_report(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="rsi report")
    parser.add_argument("--run-dir", required=True)
    args = parser.parse_args(argv)
    report = read_json(Path(args.run_dir) / "report.json")
    view = {key: report.get(key) for key in ("status", "mode", "summary", "winner", "budget_used", "power", "gateway_usage", "holdout_used",
                                             "final_test")}
    view["underpowered"] = (report.get("power") or {}).get("underpowered")
    view.update(verdict(report))
    print(json.dumps(view, ensure_ascii=False, indent=1))
    return 0


COMMANDS = {"dataset": cmd_dataset, "smoke": cmd_smoke, "evolve": cmd_evolve, "freeze": cmd_freeze, "final-test": cmd_final_test,
            "report": cmd_report}


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    command = COMMANDS.get(argv[0])
    if command is None:
        print("unknown command: " + argv[0] + "\n" + __doc__, file=sys.stderr)
        return 2
    try:
        return command(argv[1:])
    except ContractError as exc:
        print("error: " + str(exc), file=sys.stderr)
        return 2
    except OSError as exc:
        print("error: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
