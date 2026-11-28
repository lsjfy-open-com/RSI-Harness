#!/usr/bin/env python3
"""Workload adapter: the small protocol the rollout runner calls for the telecom NLQ domain.

Scope: ``TelecomNlqWorkload(db_path)`` implements the runner's Workload protocol: ``name``,
``run(task, harness_files, chat, model, seed)`` (writes the harness files to a temp dir, loads
them, runs the agent loop on the gold-free task view), ``evaluate_task``, ``failure_tags`` and
``env_identity`` (database digest and data range, so comparisons refuse mismatched data).
``build_dataset`` materialises a database plus its task set and manifest; ``write_examples``
writes small JSON fixtures (no database) from *train* tasks only.

Limitations: single process, single SQLite file; ``run`` takes the model client by
injection and does no sandboxing beyond the read-only connection. ``ScriptedChat`` plays a
fixed script (the gold SQL): it checks control flow, not model quality.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace

from rsi_harness.core import ContractError, tasks_digest
from rsi_harness.core.io import digest_file

from .agent import make_output, run_agent
from .evaluator import evaluate, failure_tags
from .harness import baseline_dir, harness_digest, load_harness, read_harness_dir
from .questions import SPLITS, TEMPLATES, build_tasks, split_summary
from .sqlite_ro import ReadOnlyDB, is_hidden
from .synthesize import VENDORS, generate, schema_ddl
from rsi_harness.workloads import ANSWER_KINDS, OUTPUT_KEYS

SCHEMA_ID = "telecom-synthetic-v1"


class TelecomNlqWorkload:
    name = "telecom_nlq"

    def __init__(self, db_path):
        self.db_path = str(db_path)
        if not Path(self.db_path).is_file():
            raise ContractError("telecom database not found: " + self.db_path)
        self._sha256 = None
        self._meta = None

    @property
    def db_sha256(self) -> str:
        if self._sha256 is None:
            self._sha256 = digest_file(self.db_path)
        return self._sha256

    def _load_meta(self) -> dict:
        if self._meta is None:
            with ReadOnlyDB(self.db_path, allow_hidden=True, timeout_s=30.0) as db:
                self._meta = dict(db.execute("SELECT key, value FROM x_meta")["rows"])
        return self._meta

    def env_identity(self) -> dict:
        meta = self._load_meta()
        return {"db_sha256": self.db_sha256, "schema": SCHEMA_ID, "generator": meta.get("generator"),
                "data_start": meta.get("data_start"), "data_end": meta.get("data_end"),
                "vendors": (meta.get("vendors") or "").split(",")}

    def evaluate_task(self, task, output) -> dict:
        return evaluate(task, output, self.db_path)

    def failure_tags(self, task, output, trace) -> list:
        return failure_tags(task, output, trace)

    def run(self, task, harness_files: dict, chat, model="fake", seed=0, trace_sink=None):
        """Materialise ``harness_files`` in a temp dir, load them and run one rollout."""
        with tempfile.TemporaryDirectory(prefix="tnlq-harness-") as tmp:
            root = Path(tmp)
            for rel, content in harness_files.items():
                target = (root / rel).resolve()
                if root.resolve() not in target.parents or not isinstance(content, (str, bytes)):
                    raise ContractError("invalid harness file entry: " + str(rel))
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
            harness = load_harness(root)
            return run_agent(task.input, self.db_path, harness, chat, model=model, seed=seed, trace_sink=trace_sink)

    def tasks(self, seed=0) -> list:
        return build_tasks(self.db_path, seed=seed)

    @staticmethod
    def baseline_files() -> dict:
        files = read_harness_dir(baseline_dir())
        files.pop("bundle.json", None)
        return files


# ---- dataset --------------------------------------------------------------------------------------
DATASET_NAME = "telecom-seed0"


def _table_counts(db_path) -> dict:
    conn = sqlite3.connect(f"file:{os.path.abspath(db_path)}?mode=ro", uri=True)
    try:
        names = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        return {name: conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] for name in names}
    finally:
        conn.close()


def split_digests(tasks) -> dict:
    """{split: {tasks, digest, window}}. ``digest`` is the core ``tasks_digest`` of the split's full task
    records, the same value a seal is verified against and ``RolloutContext.dataset_digests`` carries."""
    out = {}
    for split in SPLITS:
        selected = [task for task in tasks if task.split == split]
        windows = [t.meta["expected"]["time_window"] for t in selected if t.meta["expected"]["time_window"]]
        out[split] = {"tasks": len(selected), "digest": tasks_digest(selected) if selected else None,
                      "window": [min(w["start"] for w in windows), max(w["end"] for w in windows)] if windows else None}
    return out


def build_dataset(out_dir, seed=0, task_seed=0, **params) -> dict:
    """Generate ``out_dir/telecom.sqlite``, ``tasks.jsonl`` (one Task record per line, every split)
    and ``manifest.json`` (digests and counts only; no answers). Deterministic for (seed, task_seed,
    params): two runs give the same ``db_sha256`` and the same split digests."""
    out_dir = Path(out_dir)
    stats = generate(out_dir, seed=seed, **params)
    db_path = stats["db_path"]
    tasks = build_tasks(db_path, seed=task_seed)
    with (out_dir / "tasks.jsonl").open("w", encoding="utf-8") as handle:
        for task in tasks:
            handle.write(json.dumps(task.to_dict(), ensure_ascii=False, sort_keys=True) + "\n")
    summary = split_summary(tasks)
    manifest = {
        "name": out_dir.name, "domain": "telecom_nlq",
        "generator": {"module": "rsi_harness.workloads.telecom_nlq.synthesize", "version": "synthetic-v1", "seed": seed,
                      "task_seed": task_seed, "params": {k: v for k, v in params.items()} or "defaults"},
        "db": {"path": "telecom.sqlite", "sha256": stats["db_sha256"], "bytes": os.path.getsize(db_path),
               "tables": _table_counts(db_path)},
        "generate": {key: value for key, value in stats.items() if key not in ("db_path",)},
        "tasks_file": {"path": "tasks.jsonl", "sha256": digest_file(out_dir / "tasks.jsonl"), "count": len(tasks)},
        "splits": split_digests(tasks),
        "templates": summary["templates"],
        "tags": summary["tags"],
        "kinds": summary["kinds"],
        "baseline_harness_digest": harness_digest(TelecomNlqWorkload.baseline_files()),
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                                           encoding="utf-8")
    return manifest


# ---- examples -------------------------------------------------------------------------------------
def gold_responses(task) -> list[dict]:
    """Scripted model replies that look at the schema, run the gold SQL and submit it (or ask
    for a clarification on clarification tasks). Used for examples and control-flow checks;
    proves nothing about a real model."""
    gold = task.gold or {}
    if not gold.get("sql"):
        return [{"tool_calls": [_call("ask_user", {"clarification": "请提供时间范围和对象范围"})]}]
    expected = task.meta["expected"]
    payload = {"sql": gold["sql"], "answer": {"value": gold["value"], "kind": expected["kind"], "unit": expected["unit"]}}
    return [{"tool_calls": [_call("schema", {}, "c1")]}, {"tool_calls": [_call("query", {"sql": gold["sql"]}, "c2")]},
            {"tool_calls": [_call("submit", {"answer_json": payload}, "c3")]}]


class ScriptedChat:
    """Duck-typed client that plays ``gold_responses``; the step follows the message count."""

    def __init__(self, task):
        self.steps = gold_responses(task)

    def chat(self, model, messages, tools=None, seed=0, temperature=None):
        step = self.steps[min((len(messages) - 2) // 2, len(self.steps) - 1)]
        return SimpleNamespace(content=step.get("content"), tool_calls=step.get("tool_calls", []),
                               usage={"prompt_tokens": 10, "completion_tokens": 5}, model={"name": "scripted"},
                               latency_s=0.01)


def _call(name, arguments, call_id="c1") -> dict:
    return {"id": call_id, "name": name, "arguments": arguments}


def build_examples(tasks, db_path, manifest=None) -> dict:
    """Small JSON fixtures (name -> value) documenting the workload without shipping a database:
    the public schema, one *train* task per template with the output the baseline loop produces
    for the gold SQL, output examples (correct / clarification / abstain / error / truncated) and
    one full trace. Only train tasks are shown, so the file is safe for a proposer to read."""
    workload = TelecomNlqWorkload(db_path)
    with ReadOnlyDB(db_path, timeout_s=30.0) as db:
        ddl = {name: statement for name, statement in schema_ddl().items() if not is_hidden(name)}
        hidden = sorted(name for name in db.tables if is_hidden(name))
    files = TelecomNlqWorkload.baseline_files()
    samples, trace_example = [], None
    for template in TEMPLATES:
        task = next((t for t in tasks if t.meta.get("template") == template and t.split == "train"), None)
        if task is None:
            continue
        trace, output = workload.run(task, files, ScriptedChat(task))
        record = task.to_dict()
        record["output"], record["scores"] = output, workload.evaluate_task(task, output)
        samples.append(record)
        if trace_example is None and len(trace) >= 6 and task.gold and task.gold.get("sql"):
            events = [dict(event, latency_s=None) if event["kind"] == "tool" else event for event in trace]
            trace_example = {"task_id": task.task_id, "question": task.input["question"],
                             "note": "scripted client; tool latency_s removed (unmeasured), model latency_s fixed by the script",
                             "trace": events}

    outputs = []
    for sample in samples:
        outputs.append({"case": "correct_gold_sql", "task_id": sample["task_id"], "output": dict(sample["output"]),
                        "scores": dict(sample["scores"])})

    def add(case, task, output, **extra):
        entry = {"case": case, "task_id": task.task_id, "output": output,
                 "scores": workload.evaluate_task(task, output)}
        entry.update(extra)
        outputs.append(entry)

    clarify = next((t for t in tasks if t.meta.get("expected", {}).get("abstain")), None)
    if clarify is not None:
        _trace, output = workload.run(clarify, files, ScriptedChat(clarify))
        add("clarification_expected", clarify, output)
    if samples:
        task = next(t for t in tasks if t.task_id == samples[0]["task_id"])
        gold_value = (task.gold or {}).get("value")
        wrong_value = gold_value + 1 if isinstance(gold_value, (int, float)) else 1
        add("wrong_confident_answer_silent_error", task,
            make_output(sql="SELECT COUNT(*) AS n FROM alarm", columns=["n"], rows=[[wrong_value]],
                        answer={"value": wrong_value, "unit": "条", "kind": "count"}))
        add("abstained_on_a_query_task", task, make_output(abstained=True, clarification="哪个城市？"))
        add("no_submit", task, make_output(error="no_tool_call"))
    series = next((t for t in tasks if t.meta.get("expected", {}).get("kind") == "series" and t.split == "train"), None)
    if series is not None:
        rows = series.gold["result"][:4]
        add("truncated_series", series,
            make_output(sql=series.gold["sql"], columns=series.gold["columns"], rows=rows,
                        answer={"value": None, "kind": "series", "unit": series.meta["expected"]["unit"]}),
            note="first four rows of a longer gold series")
    return {
        "schema.json": {"schema_id": SCHEMA_ID, "tables": ddl, "hidden_tables_refused_by_the_guard": hidden,
                        "vendors": list(VENDORS), "answer_kinds": list(ANSWER_KINDS), "output_keys": list(OUTPUT_KEYS),
                        "harness_files": sorted(files), "baseline_harness_digest": harness_digest(files)},
        "task_samples.json": {"split": "train", "note": "one train task per template, with its gold; test/val gold is not shown",
                              "count": len(samples), "tasks": samples},
        "output_examples.json": outputs,
        "trace_example.json": trace_example or {"note": "no task produced a multi-step trace", "trace": []},
        "dataset_summary.json": manifest or {},
    }


def write_examples(out_dir, tasks, db_path, manifest=None) -> dict:
    """Write ``build_examples`` as one JSON file per entry under ``out_dir``; returns {name: path}."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = {}
    for name, value in build_examples(tasks, db_path, manifest).items():
        path = out_dir / name
        path.write_text(json.dumps(value, ensure_ascii=False, indent=1, sort_keys=False) + "\n", encoding="utf-8")
        written[name] = str(path)
    return written
