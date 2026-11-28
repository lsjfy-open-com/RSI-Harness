from __future__ import annotations

import base64
import json
from pathlib import Path
import posixpath
import shutil
import tempfile
import unittest

from rsi_harness.core import ContractError, EnvBundle, EvidenceError, ModelError, SandboxError, Task
from rsi_harness.core.io import digest
from rsi_harness.model import Catalog, ModelGateway, ModelResponse
from rsi_harness.sandbox.fake import FakeProvider
from rsi_harness.core import tasks_digest
from rsi_harness.runner import (Candidate, RolloutContext, SandboxedWorkload, TestSeal, pop_cleanup, public_task, run_final_test,
                                run_suite, run_trial, seal_verifier, suite_rollout, final_test_rollout,
                                trial_seed)

MODEL = {"name": "m", "fingerprint": "fp1"}
ENV = {"db": "sha-of-db"}


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class ScriptedChat:
    """Replays a list of behaviours; advances the clock by `step_s` per call."""

    def __init__(self, behaviours, clock=None, step_s=1.0, served="m-1"):
        self.behaviours = list(behaviours)
        self.clock = clock
        self.step_s = step_s
        self.served = served
        self.calls = 0

    def chat(self, model, messages, tools=None, seed=0, temperature=None):
        self.calls += 1
        if self.clock is not None:
            self.clock.t += self.step_s
        behaviour = self.behaviours.pop(0)
        if isinstance(behaviour, Exception):
            raise behaviour
        return ModelResponse(behaviour, [], {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
                             {"name": "m", "fingerprint": "fp1", "served": self.served}, 0.1)


class EchoWorkload:
    """Answers with the first model reply; asks once or several times."""

    name = "echo"

    def __init__(self, calls=1):
        self.calls = calls
        self.seen = []
        self.scores_override = None

    def run(self, task, harness_files, chat, model, seed):
        self.seen.append((task, harness_files))
        reply = None
        for _ in range(self.calls):
            reply = chat(model, [{"role": "user", "content": task.input["q"]}], seed=seed)
        return [{"step": 1, "kind": "model"}], {"answer": reply.content, "abstained": False}

    def evaluate_task(self, task, output):
        if self.scores_override is not None:
            return self.scores_override
        return {"score": 1.0 if output.get("answer") == task.gold["a"] else 0.0, "ex_match": None}

    def failure_tags(self, task, output, trace):
        return [] if output.get("answer") == task.gold["a"] else ["wrong_answer"]

    def env_identity(self):
        return dict(ENV)


def task(split="train", task_id="t1", **extra):
    return Task(task_id, split, {"q": "what?"}, {"a": "42"}, ("scope",), {"expected": {"unit": "count"}, **extra})


def ctx(chat, clock=None, **options):
    options.setdefault("model_identity", MODEL)
    options.setdefault("env", ENV)
    return RolloutContext(chat, "m", clock=clock or Clock(), **options)


def candidate(files=None):
    return Candidate("c" * 64, files or {"prompt.md": "you are an agent"}, parent=None)


class RunTrialTests(unittest.TestCase):
    def test_workload_never_sees_gold_tags_or_meta_and_scores_use_the_full_task(self):
        workload = EchoWorkload()
        trial = run_trial(task(), candidate({"prompt.md": "x"}), workload, ctx(ScriptedChat(["42"])), seed=3)
        seen_task, seen_files = workload.seen[0]
        self.assertIsNone(seen_task.gold)
        self.assertEqual((), seen_task.tags)
        self.assertEqual({}, seen_task.meta)
        self.assertEqual("t1", seen_task.task_id)
        self.assertEqual({"prompt.md": "x"}, seen_files)
        self.assertEqual(1.0, trial.scores["score"])
        self.assertIsNone(trial.scores["ex_match"])

    def test_trial_record_fields(self):
        clock = Clock()
        trial = run_trial(task(), candidate(), EchoWorkload(), ctx(ScriptedChat(["42"], clock), clock), seed=3, k_index=2)
        self.assertEqual("t1", trial.task_id)
        self.assertEqual("c" * 64, trial.candidate)
        self.assertEqual(MODEL, trial.model)
        self.assertEqual(ENV, trial.env)
        self.assertEqual(3, trial.seed)
        self.assertEqual({"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}, trial.tokens)
        self.assertEqual(1.0, trial.wall_s)
        self.assertFalse(trial.infra_failed)
        self.assertFalse(trial.cleanup_verified)
        self.assertEqual(2, trial.meta["k_index"])
        self.assertEqual(1, trial.meta["model_calls"])
        self.assertEqual("m-1", trial.meta["served_model"])
        self.assertTrue(trial.started_at > 0)

    def test_rollout_id_is_deterministic_and_sensitive_to_inputs(self):
        first = run_trial(task(), candidate(), EchoWorkload(), ctx(ScriptedChat(["42"])), seed=3)
        again = run_trial(task(), candidate(), EchoWorkload(), ctx(ScriptedChat(["42"])), seed=3)
        other = run_trial(task(), candidate(), EchoWorkload(), ctx(ScriptedChat(["42"])), seed=4)
        other_k = run_trial(task(), candidate(), EchoWorkload(), ctx(ScriptedChat(["42"])), seed=3, k_index=1)
        other_env = run_trial(task(), candidate(), EchoWorkload(), ctx(ScriptedChat(["42"]), env={"db": "other"}), seed=3)
        self.assertEqual(first.rollout_id, again.rollout_id)
        self.assertEqual(4, len({first.rollout_id, other.rollout_id, other_k.rollout_id, other_env.rollout_id}))

    def test_model_and_sandbox_transport_failures_are_infra_failures_not_scores(self):
        for error in (ModelError("down", retryable=True), SandboxError("restore failed")):
            workload = EchoWorkload()
            trial = run_trial(task(), candidate(), workload, ctx(ScriptedChat([error])), seed=1)
            self.assertTrue(trial.infra_failed)
            self.assertEqual({}, trial.scores)
            self.assertIsNone(trial.score("score"))
            self.assertIn(type(error).__name__, trial.output["error"])
            self.assertIn("infra_error", trial.meta)
            self.assertNotIn("failure_tags", trial.meta)

    def test_model_identity_change_inside_a_rollout_is_an_infra_failure(self):
        class Flip(ScriptedChat):
            def chat(self, *args, **kwargs):
                self.served = "m-2" if self.calls == 1 else "m-1"
                return super().chat(*args, **kwargs)

        chat = Flip(["a", "b"])
        trial = run_trial(task(), candidate(), EchoWorkload(calls=2), ctx(chat), seed=1)
        self.assertTrue(trial.infra_failed)
        self.assertIn("model identity changed", trial.output["error"])

    def test_wall_budget_expiry_is_scored_not_blamed_on_infrastructure(self):
        clock = Clock()
        chat = ScriptedChat(["a", "b", "c", "d"], clock)
        trial = run_trial(task(), candidate(), EchoWorkload(calls=4), ctx(chat, clock, max_wall_s=2.5), seed=1)
        self.assertFalse(trial.infra_failed)
        self.assertTrue(trial.meta["timed_out"])
        self.assertEqual("deadline", trial.output["error"])
        self.assertEqual(0.0, trial.scores["score"])
        self.assertEqual({"prompt_tokens": 30, "completion_tokens": 6, "total_tokens": 36}, trial.tokens)
        self.assertEqual(3.0, trial.scores["latency"])
        self.assertNotIn("cost", trial.scores)

    def test_cost_is_derived_from_the_declared_price(self):
        context = ctx(ScriptedChat(["42"] * 2), price_per_mtok={"prompt": 2_000_000.0, "completion": 4_000_000.0})
        trial = run_trial(task(), candidate(), EchoWorkload(calls=2), context, seed=1)
        # 20 prompt tokens at 2 per million = 40; 4 completion tokens at 4 per million = 16.
        self.assertAlmostEqual(56.0, trial.scores["cost"])
        context = ctx(ScriptedChat(["42"] * 2), price_per_mtok={"prompt": 1.0})
        self.assertAlmostEqual(20e-6, run_trial(task(), candidate(), EchoWorkload(calls=2), context, seed=1).scores["cost"])

    def test_scorer_cannot_define_runner_owned_scores(self):
        bad = EchoWorkload()
        bad.scores_override = {"score": 1.0, "cost": 0.0}
        with self.assertRaises(ContractError):
            run_trial(task(), candidate(), bad, ctx(ScriptedChat(["42"])), seed=1)
        with self.assertRaises(ContractError):
            ctx(ScriptedChat([]), price_per_mtok={"prompt": -1})

    def test_workload_bugs_propagate(self):
        with self.assertRaises(ContractError):
            run_trial(task(), candidate(), EchoWorkload(), ctx(ScriptedChat(["42"])), seed=1, k_index=-1)
        bad = EchoWorkload()
        bad.scores_override = {"score": "high"}
        with self.assertRaises(ContractError):
            run_trial(task(), candidate(), bad, ctx(ScriptedChat(["42"])), seed=1)
        bad.scores_override = {"score": float("nan")}
        with self.assertRaises(ContractError):
            run_trial(task(), candidate(), bad, ctx(ScriptedChat(["42"])), seed=1)

    def test_gold_free_view_is_a_copy(self):
        original = task()
        view = public_task(original)
        view.input["q"] = "changed"
        self.assertEqual("what?", original.input["q"])

    def test_pop_cleanup_is_optional(self):
        self.assertIsNone(pop_cleanup(EchoWorkload()))

    def test_checks_are_recorded_and_unknown_is_neither_violation_nor_pass(self):
        class KpiWorkload(EchoWorkload):
            def __init__(self, value):
                super().__init__()
                self.value = value

            def run(self, task, harness_files, chat, model, seed):
                chat(model, [{"role": "user", "content": "q"}], seed=seed)
                return [], {"abstained": False, "answer": {"value": self.value, "unit": "%", "kind": "rate"}}

        context = ctx(ScriptedChat(["42"] * 5), checks=("kpi_range",), dataset_digests={"train": "d" * 64, "val": "e" * 64})
        bad = run_trial(task(), candidate(), KpiWorkload(120.0), context, seed=1)
        self.assertEqual({"name": "kpi_range", "status": "failed"}, {k: bad.meta["checks"][0][k] for k in ("name", "status")})
        self.assertEqual(1.0, bad.scores["check_violations"])
        self.assertNotIn("gold", json.dumps(bad.meta["checks"]))
        good = run_trial(task(), candidate(), KpiWorkload(12.0), context, seed=1)
        self.assertEqual(0.0, good.scores["check_violations"])
        self.assertEqual(0, good.meta["checks_unknown"])
        self.assertEqual("passed", good.meta["checks"][0]["status"])
        self.assertEqual("d" * 64, good.meta["dataset_digest"])
        self.assertEqual("e" * 64, run_trial(task("val"), candidate(), KpiWorkload(12.0), context, seed=1).meta["dataset_digest"])
        unknown = run_trial(task(), candidate(), KpiWorkload(None), context, seed=1)
        self.assertEqual("unknown", unknown.meta["checks"][0]["status"])
        self.assertEqual(1, unknown.meta["checks_unknown"])
        self.assertEqual(0.0, unknown.scores["check_violations"])
        none = run_trial(task(), candidate(), KpiWorkload(12.0), ctx(ScriptedChat(["42"])), seed=1)
        self.assertNotIn("checks", none.meta)
        self.assertNotIn("check_violations", none.scores)
        self.assertNotIn("dataset_digest", none.meta)

    def test_checks_are_not_run_on_infra_failures(self):
        context = ctx(ScriptedChat([ModelError("down", retryable=True)]), checks=("kpi_range",))
        trial = run_trial(task(), candidate(), EchoWorkload(), context, seed=1)
        self.assertNotIn("checks", trial.meta)
        self.assertNotIn("check_violations", trial.scores)

    def test_context_validates_check_names(self):
        with self.assertRaises(ContractError):
            RolloutContext(ScriptedChat([]), "m", MODEL, ENV, checks="kpi_range")


class RunSuiteTests(unittest.TestCase):
    def tasks(self):
        return [task("train", "a"), task("train", "b"), task("val", "c")]

    def test_k_trials_per_task_with_deterministic_distinct_seeds(self):
        trials = run_suite(candidate(), self.tasks(), EchoWorkload(), ctx(ScriptedChat(["42"] * 6)), k=2, seed=5)
        self.assertEqual(6, len(trials))
        self.assertEqual([("a", 0), ("a", 1), ("b", 0), ("b", 1), ("c", 0), ("c", 1)], [(t.task_id, t.meta["k_index"]) for t in trials])
        self.assertEqual(trial_seed(5, "a", 0), trials[0].seed)
        self.assertEqual(len({t.seed for t in trials}), 6)
        again = run_suite(candidate(), self.tasks(), EchoWorkload(), ctx(ScriptedChat(["42"] * 6)), k=2, seed=5)
        self.assertEqual([t.rollout_id for t in trials], [t.rollout_id for t in again])

    def test_test_split_is_refused(self):
        with self.assertRaises(ContractError):
            run_suite(candidate(), [task("train"), task("test")], EchoWorkload(), ctx(ScriptedChat(["42"] * 2)))
        with self.assertRaises(ContractError):
            run_suite(candidate(), [task("test")], EchoWorkload(), ctx(ScriptedChat(["42"])))

    def test_parallel_and_serial_runs_agree(self):
        serial = run_suite(candidate(), self.tasks(), EchoWorkload(), ctx(ScriptedChat(["42"] * 3)), max_workers=1)
        parallel = run_suite(candidate(), self.tasks(), EchoWorkload(), ctx(ScriptedChat(["42"] * 3)), max_workers=3)
        def stable(trial):
            data = trial.to_dict() | {"started_at": 0, "wall_s": 0}
            data["scores"]["latency"] = 0.0  # wall time is the only thing that may differ between runs
            return data

        self.assertEqual([stable(t) for t in serial], [stable(t) for t in parallel])

    def test_invalid_arguments(self):
        for options in ({"k": 0}, {"k": True}, {"max_workers": 0}, {"max_workers": 1.5}):
            with self.assertRaises(ContractError):
                run_suite(candidate(), self.tasks(), EchoWorkload(), ctx(ScriptedChat(["42"] * 3)), **options)
        with self.assertRaises(ContractError):
            run_suite(candidate(), [], EchoWorkload(), ctx(ScriptedChat([])))


class SealTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="rsi-seal-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.seal = TestSeal(self.dir / "seals")
        self.tasks = [task("test", "x"), task("test", "y")]
        self.eval_digest = tasks_digest(self.tasks)
        self.token = self.seal.seal("c" * 64, self.eval_digest, MODEL, ENV)

    def test_seal_matches_only_what_was_sealed(self):
        self.seal.verify(self.token, "c" * 64, self.eval_digest, MODEL, ENV)
        for candidate_digest, eval_digest, model, env in (("d" * 64, self.eval_digest, MODEL, ENV),
                                                          ("c" * 64, "0" * 64, MODEL, ENV),
                                                          ("c" * 64, self.eval_digest, {"name": "m", "fingerprint": "fp2"}, ENV),
                                                          ("c" * 64, self.eval_digest, MODEL, {"db": "other"})):
            with self.assertRaises(EvidenceError):
                self.seal.verify(self.token, candidate_digest, eval_digest, model, env)
        with self.assertRaises(ContractError):
            self.seal.verify("z" * 64, "c" * 64, self.eval_digest, MODEL, ENV)
        with self.assertRaises(ContractError):
            self.seal.seal("short", self.eval_digest, MODEL, ENV)

    def test_final_test_runs_once_then_the_seal_is_spent(self):
        trials = run_final_test(candidate(), self.tasks, EchoWorkload(), ctx(ScriptedChat(["42"] * 2)), self.seal, self.token)
        self.assertEqual(["x", "y"], [t.task_id for t in trials])
        self.assertTrue(all(t.split == "test" for t in trials))
        self.assertTrue(self.seal.used(self.token))
        with self.assertRaises(ContractError):
            run_final_test(candidate(), self.tasks, EchoWorkload(), ctx(ScriptedChat(["42"] * 2)), self.seal, self.token)
        self.assertFalse(self.seal.used("f" * 64))

    def test_seal_is_consumed_before_the_first_rollout(self):
        class Boom(Exception):
            pass

        workload = EchoWorkload()
        workload.run = lambda *args: (_ for _ in ()).throw(Boom())
        with self.assertRaises(Boom):
            run_final_test(candidate(), self.tasks, workload, ctx(ScriptedChat([])), self.seal, self.token)
        self.assertTrue(self.seal.used(self.token))

    def test_seal_ignores_task_order_because_the_split_digest_does(self):
        shuffled = list(reversed(self.tasks))
        run_final_test(candidate(), shuffled, EchoWorkload(), ctx(ScriptedChat(["42"] * 2)), self.seal, self.token)
        self.assertTrue(self.seal.used(self.token))

    def test_seal_verifier_prechecks_and_never_consumes(self):
        verify = seal_verifier(self.seal, MODEL, ENV)
        verify(self.token, "c" * 64, tasks_digest(reversed(self.tasks)))
        self.assertFalse(self.seal.used(self.token), "a pre-check alone must not spend the seal, nor allow reuse")
        with self.assertRaises(EvidenceError):
            verify(self.token, "c" * 64, "0" * 64)
        with self.assertRaises(EvidenceError):
            seal_verifier(self.seal, MODEL, {"db": "other"})(self.token, "c" * 64, self.eval_digest)

    def test_rollout_adapters_share_the_loop_candidate_view(self):
        view = {"digest": candidate().digest, "files": {"a": "b"}}
        open_rollout, sealed_rollout = suite_rollout(EchoWorkload(), ctx(ScriptedChat(["42"] * 4))), \
            final_test_rollout(self.seal, self.token, EchoWorkload(), ctx(ScriptedChat(["42"] * 2)))
        train = [task("train", "a"), task("train", "b")]
        self.assertEqual(["a", "b"], [t.task_id for t in open_rollout(view, train, 1, 0)])
        with self.assertRaises(ContractError):
            open_rollout(view, self.tasks, 1, 0)  # the open adapter never reaches the test split
        self.assertEqual(["x", "y"], [t.task_id for t in sealed_rollout(view, self.tasks, 1, 0)])
        self.assertTrue(self.seal.used(self.token))
        for bad in ({"files": {}}, {"digest": "abc", "files": {}}, {"digest": "c" * 64}, "x"):
            with self.assertRaises(ContractError):
                open_rollout(bad, train, 1, 0)

    def test_final_test_rejects_other_splits(self):
        with self.assertRaises(ContractError):
            run_final_test(candidate(), [task("train")], EchoWorkload(), ctx(ScriptedChat(["42"])), self.seal, self.token)
        self.assertFalse(self.seal.used(self.token))


# --- SandboxedWorkload: a real EnvBundle on the in-process fake provider. ----------------------------
# No stub provider, no stub env: stubs are what let the probe gate be skipped unnoticed.

NLQ_SHA = "c" * 64
# The smallest well-formed result.json.
RESULT = json.dumps({"trace": [], "output": {"answer": "42"}})


def sha_text(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sandbox_env(**changes):
    value = {"schema_version": 1, "kind": "env", "id": "nlq", "version": "1", "provider": "fake",
             "template": {"kind": "snapshot", "digest": NLQ_SHA}, "recovery_level": "L2",
             "data": [{"path": "data.db", "sha256": NLQ_SHA, "mount": "/data"}],
             "probe": [{"argv": ["cat", "/data/data.db"], "stdout_sha256": sha_text("blob:" + NLQ_SHA)}],
             "resources": {}, "network": "none", "ttl_s": 3600, "meta": {"workdir": "/work"}}
    value.update(changes)
    return EnvBundle.from_dict(value)


def guest_with(result, exit_status=0, **provider_options):
    """A fake provider whose guest understands the runner's staging script and `python run.py`."""
    def sh(vm, argv, workdir):
        # ["sh", "-c", SCRIPT, "sh", path, base64]: the same contract as a real `sh -c`.
        if len(argv) == 6 and argv[1] == "-c":
            path = posixpath.normpath(argv[4])
            vm.files[path] = base64.b64decode(argv[5]).decode("utf-8")
            return 0, "", "", False, None
        return 127, "", "sh: unsupported", False, None

    def python(vm, argv, workdir):
        assert workdir is None, "the runner must not pass a per-call workdir"
        assert vm.files["/work/task.json"], "task must be staged before the guest runner starts"
        vm.files["/work/result.json"] = result
        return exit_status, "", "", False, None

    return FakeProvider(handlers={"sh": sh, "python": python}, **provider_options)


class SandboxedWorkloadTests(unittest.TestCase):
    def workload(self, result, exit_status=0, **options):
        provider = guest_with(result, exit_status)
        workload = SandboxedWorkload(EchoWorkload(), provider, sandbox_env(), ["python", "/work/run.py"], **options)
        return workload, provider

    def test_files_and_gold_free_task_are_staged_after_the_probe_and_result_parsed(self):
        result = json.dumps({"trace": [{"step": 1}], "output": {"answer": "42", "abstained": False},
                             "usage": {"prompt_tokens": 7, "completion_tokens": 1}, "model": {"name": "m"}})
        workload, provider = self.workload(result)
        trace, output = workload.run(task(), {"skills/diagnose.md": "先查拓扑", "prompt.md": "p"}, None, "m", 1)
        self.assertEqual([{"step": 1}], trace)
        self.assertEqual("42", output["answer"])
        # Nothing is left behind.
        self.assertEqual([], provider.live_ids())
        cleanup = workload.pop_cleanup()
        self.assertTrue(cleanup["cleanup_verified"])
        self.assertEqual("runner", cleanup["probe_gate"])
        self.assertEqual((True, 1), (cleanup["probe"]["passed"], len(cleanup["probe"]["checks"])))
        self.assertEqual("L2", cleanup["level"])
        self.assertEqual({"prompt_tokens": 7, "completion_tokens": 1}, cleanup["guest_usage"])
        self.assertIsNone(workload.pop_cleanup())
        self.assertEqual(dict(ENV, sandbox=sandbox_env().identity), workload.env_identity())
        self.assertEqual("需节点验证", SandboxedWorkload.STATE)

    def test_staged_task_view_is_gold_free_and_paths_are_parameters(self):
        workload, provider = self.workload(RESULT)
        captured = {}
        real_python = provider.handlers["python"]

        def spy(vm, argv, workdir):
            captured.update({path: text for path, text in vm.files.items() if path.startswith("/work/")})
            return real_python(vm, argv, workdir)

        provider.handlers["python"] = spy
        workload.run(task(), {"skills/diagnose.md": "先查拓扑", "prompt.md": "p"}, None, "m", 1)
        self.assertEqual("先查拓扑", captured["/work/harness/skills/diagnose.md"])
        self.assertEqual("p", captured["/work/harness/prompt.md"])
        view = json.loads(captured["/work/task.json"])
        self.assertEqual(["input", "split", "task_id"], sorted(view))
        self.assertNotIn("42", captured["/work/task.json"])
        writes = [e["argv"] for e in provider.execs if e["argv"][0] == "sh"]
        for argv in writes:  # paths and contents travel as positional parameters, never inside the shell text
            self.assertNotIn(argv[4], argv[2])

    def test_default_restore_runs_the_probe_and_drift_never_reaches_the_rollout(self):
        provider = guest_with(RESULT, restore_drift={"/data/data.db": "tampered after restore"})
        workload = SandboxedWorkload(EchoWorkload(), provider, sandbox_env(), ["python", "/work/run.py"])
        with self.assertRaises(SandboxError) as caught:
            workload.run(task(), {}, None, "m", 1)
        self.assertEqual("probe_failed", caught.exception.reason)
        self.assertEqual([], provider.live_ids(), "the drifted sandbox is destroyed")
        self.assertEqual([], [e["argv"] for e in provider.execs if e["argv"][0] == "python"], "no guest runner starts")
        self.assertEqual(1, len([e for e in provider.execs if e["argv"] == ["cat", "/data/data.db"]]))

    def test_env_without_a_probe_is_refused_by_default(self):
        provider = guest_with(RESULT)
        workload = SandboxedWorkload(EchoWorkload(), provider, sandbox_env(probe=[]), ["python", "/work/run.py"])
        with self.assertRaises(SandboxError):
            workload.run(task(), {}, None, "m", 1)
        self.assertEqual(0, provider.counters()["acquires"])

    def test_injected_restore_is_recorded_as_taking_over_the_gate(self):
        provider = guest_with(RESULT)
        injected = lambda env, level: provider.acquire(env, level=level)
        workload = SandboxedWorkload(EchoWorkload(), provider, sandbox_env(), ["python", "/work/run.py"], restore=injected)
        workload.run(task(), {}, None, "m", 1)
        self.assertEqual("injected", workload.pop_cleanup()["probe_gate"])

    def test_guest_failures_are_infra_failures_with_a_reason_and_release_the_sandbox(self):
        for exit_status, message, reason in ((1, "exited with status 1", "guest_failed"), (124, "exited with status 124", "guest_failed")):
            workload, provider = self.workload(RESULT, exit_status)
            trial = run_trial(task(), candidate(), workload, ctx(ScriptedChat([])), seed=1)
            self.assertTrue(trial.infra_failed)
            self.assertIn(message, trial.output["error"])
            self.assertEqual([], provider.live_ids())
            self.assertEqual({"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}, trial.tokens)
            self.assertIn("probe", trial.meta["cleanup"])
        for bad in ("not json", json.dumps({"trace": "x", "output": {}}), json.dumps({"output": {}})):
            workload, provider = self.workload(bad)
            with self.assertRaises(SandboxError) as caught:
                workload.run(task(), {}, None, "m", 1)
            self.assertEqual("protocol", caught.exception.reason)
            self.assertEqual([], provider.live_ids())

    def test_failed_restore_leaves_a_record_and_nothing_held(self):
        provider = guest_with(RESULT, restore_drift={"/data/data.db": "tampered"})
        workload = SandboxedWorkload(EchoWorkload(), provider, sandbox_env(), ["python", "/work/run.py"])
        trial = run_trial(task(), candidate(), workload, ctx(ScriptedChat([])), seed=1)
        self.assertTrue(trial.infra_failed)
        self.assertEqual([], provider.live_ids())
        record = trial.meta["cleanup"]
        self.assertEqual((True, "probe_failed", True), (record["restore_failed"], record["reason"], record["cleanup_verified"]))

    def test_a_raising_release_does_not_mask_the_rollout_outcome(self):
        provider = guest_with(RESULT)

        def exploding(vm, argv, workdir):
            raise SandboxError("simulated crash in the guest", "guest_failed")

        provider.handlers["python"] = exploding
        real_release = provider.release

        def release_then_raise(sandbox):
            real_release(sandbox)
            raise SandboxError("simulated failure while destroying", "cleanup_unverified")

        provider.release = release_then_raise
        workload = SandboxedWorkload(EchoWorkload(), provider, sandbox_env(), ["python", "/work/run.py"])
        with self.assertRaises(SandboxError) as caught:
            workload.run(task(), {}, None, "m", 1)
        self.assertEqual("guest_failed", caught.exception.reason, "the original failure must surface")
        record = workload.pop_cleanup()
        self.assertEqual((True, True), (record["sandbox_may_be_held"], "cleanup_error" in record))
        self.assertFalse(record["cleanup_verified"])

    def test_release_goes_through_the_handle(self):
        workload, provider = self.workload(RESULT)
        workload.run(task(), {}, None, "m", 1)
        self.assertEqual(1, provider.counters()["releases"])
        self.assertTrue(workload.pop_cleanup()["cleanup_verified"])

    def test_guest_timeout_is_classified(self):
        def hanging(vm, argv, workdir):
            return 124, "", "", True, 600.0

        provider = guest_with(RESULT)
        provider.handlers["python"] = hanging
        workload = SandboxedWorkload(EchoWorkload(), provider, sandbox_env(), ["python", "/work/run.py"])
        with self.assertRaises(SandboxError) as caught:
            workload.run(task(), {}, None, "m", 1)
        self.assertEqual("exec_timeout", caught.exception.reason)

    def test_unverified_cleanup_is_reported_as_such(self):
        provider = guest_with(RESULT, fail_release=True)
        workload = SandboxedWorkload(EchoWorkload(), provider, sandbox_env(), ["python", "/work/run.py"])
        trial = run_trial(task(), candidate(), workload, ctx(ScriptedChat([])), seed=1)
        self.assertFalse(trial.infra_failed)
        self.assertFalse(trial.cleanup_verified)

    def test_validation(self):
        provider = guest_with(RESULT)
        for argv, env, workspace in (([], sandbox_env(), None), (["a", 3], sandbox_env(), None), (["python"], sandbox_env(), "work"),
                                     (["python"], sandbox_env(), "/work/../etc"), (["python"], sandbox_env(), "/elsewhere"),
                                     (["python"], sandbox_env(meta={}), None)):
            with self.assertRaises(ContractError, msg=str((argv, workspace))):
                SandboxedWorkload(EchoWorkload(), provider, env, argv, workspace=workspace)
        self.assertEqual("/work", SandboxedWorkload(EchoWorkload(), provider, sandbox_env(), ["python"])._workspace)
        for options in ({"exec_timeout_s": 0}, {"probe_timeout_s": -1}):
            with self.assertRaises(ContractError):
                SandboxedWorkload(EchoWorkload(), provider, sandbox_env(), ["python"], **options)


if __name__ == "__main__":
    unittest.main()
