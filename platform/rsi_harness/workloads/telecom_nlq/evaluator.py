#!/usr/bin/env python3
"""Evaluator for the telecom NLQ workload: result-set comparison and failure classification.

Scope: ``evaluate`` re-executes the gold SQL through the read-only path and compares with
the agent's output (scalar with 1e-6 relative tolerance, ordered top-N keys, series
key/value tuples, EX-style set-of-rows for tables, column-order insensitive). Clarification
tasks score abstention-with-question as 1.0 and a confident guess as 0.0 with
``silent_error`` = 1.0. ``failure_tags`` classifies a failed rollout with task tags plus
SQL heuristics (what the agent actually ran).

Limitations: heuristics over SQL text are approximations; ``None`` means "not measured".
"""
from __future__ import annotations

import itertools
import math
import re

from rsi_harness.core import ContractError

from .sqlite_ro import ReadOnlyDB

REL_TOL = 1e-6
METRIC_KEYS = ("score", "ex_match", "clarification_ok", "silent_error", "abstained")
TAXONOMY_TAGS = ("terminology", "kpi_formula", "scope", "time", "data_quality", "dialect", "clarification_needed")
EXTRA_TAGS = ("hierarchy", "over_abstention", "no_submit", "runtime_error", "guard_violation", "truncated")
_TIME_KEY = re.compile(r"^\d{4}-\d{2}-\d{2}( \d{2}(:\d{2}(:\d{2})?)?)?$")
KPI_COLUMNS = {"drop_rate": ("erab_drop", "rrc_estab_succ"), "ho_succ_rate": ("ho_succ", "ho_att"),
               "estab_succ_rate": ("rrc_estab_succ", "rrc_estab_att")}


def _as_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _same(a, b) -> bool:
    na, nb = _as_number(a), _as_number(b)
    if na is not None and nb is not None:
        return math.isclose(na, nb, rel_tol=REL_TOL, abs_tol=1e-9)
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, str) and isinstance(b, str):
        return a.strip() == b.strip()
    return False


def _rows_multiset_equal(gold, out) -> bool:
    if len(gold) != len(out) or (gold and len(gold[0]) != len(out[0])):
        return False
    remaining = [list(r) for r in out]
    for row in gold:
        for i, other in enumerate(remaining):
            if len(other) == len(row) and all(_same(x, y) for x, y in zip(row, other)):
                del remaining[i]
                break
        else:
            return False
    return True


def _table_equal(gold, out) -> bool:
    """EX-style multiset equality; tries every column permutation of the output (width <= 6)."""
    if not gold or not out or len(gold[0]) != len(out[0]):
        return len(gold) == len(out) == 0
    width = len(out[0])
    if width <= 6:
        for perm in itertools.permutations(range(width)):
            if _rows_multiset_equal(gold, [[r[i] for i in perm] for r in out]):
                return True
        return False
    return _rows_multiset_equal(gold, out)


def _norm_key(key):
    if isinstance(key, str):
        key = key.strip()
        if _TIME_KEY.match(key):
            return key[:13] if len(key) > 10 else key[:10]
    return key


def _key_value(row):
    key = next((c for c in row if isinstance(c, str) and _TIME_KEY.match(c)), row[0])
    numbers = [c for c in row if _as_number(c) is not None]
    return _norm_key(key), (numbers[-1] if numbers else None)


def _series_equal(gold, out) -> bool:
    if len(gold) != len(out):
        return False
    g = sorted((_key_value(r) for r in gold), key=lambda t: str(t[0]))
    o = sorted((_key_value(r) for r in out), key=lambda t: str(t[0]))
    return all(gk == ok and _same(gv, ov) for (gk, gv), (ok, ov) in zip(g, o))


def compare_result(kind, gold_rows, gold_value, output: dict) -> bool:
    """True when the output's answer matches the gold for this answer kind."""
    rows = output.get("rows") or []
    value = (output.get("answer") or {}).get("value")
    if kind in ("count", "rate"):
        if value is not None:
            return _same(value, gold_value)
        return len(rows) == 1 and bool(rows[0]) and _same(rows[0][-1], gold_value)
    if kind == "topn":
        keys = value if isinstance(value, list) else [r[0] for r in rows]
        return len(keys) == len(gold_rows) and all(_same(k, g[0]) for k, g in zip(keys, gold_rows))
    if kind == "series":
        return _series_equal(gold_rows, rows)
    if kind == "table":
        return _table_equal(gold_rows, rows)
    return False


def _confident(output: dict) -> bool:
    return (not output.get("abstained")) and ((output.get("answer") or {}).get("value") is not None
                                              or bool(output.get("rows")))


def _gold_rows(task, db_path) -> list:
    gold = task.gold or {}
    if not gold.get("sql"):
        raise ContractError("task has no gold SQL: " + task.task_id)
    with ReadOnlyDB(db_path, timeout_s=30.0, max_rows=10000) as db:
        fresh = db.execute(gold["sql"])["rows"]
    stored = gold.get("result")
    if stored and not _rows_multiset_equal(stored, fresh):
        raise ContractError("gold result no longer matches the database for " + task.task_id)
    return fresh


def evaluate(task, output, db_path) -> dict:
    """Score one rollout. Keys: score, ex_match, clarification_ok, silent_error, abstained."""
    if not isinstance(output, dict):
        output = {}
    expected = task.meta.get("expected", {})
    scores = {"score": 0.0, "ex_match": None, "clarification_ok": None, "silent_error": None,
              "abstained": 1.0 if output.get("abstained") else 0.0}
    if expected.get("abstain"):
        ok = bool(output.get("abstained")) and bool(output.get("clarification"))
        scores["score"] = 1.0 if ok else 0.0
        scores["clarification_ok"] = scores["score"]
        scores["silent_error"] = 0.0 if (ok or not _confident(output)) else 1.0
        return scores
    if output.get("abstained"):
        scores["ex_match"], scores["clarification_ok"], scores["silent_error"] = 0.0, None, 0.0
        return scores
    if output.get("error") and not _confident(output):
        scores["ex_match"], scores["silent_error"] = None, None
        return scores
    kind = expected.get("kind")
    matched = compare_result(kind, _gold_rows(task, db_path), (task.gold or {}).get("value"), output)
    scores["ex_match"] = 1.0 if matched else 0.0
    scores["score"] = scores["ex_match"]
    scores["silent_error"] = 0.0 if matched or not _confident(output) else 1.0
    return scores


# ---- failure classification ---------------------------------------------------------------------
def _sqls_from(trace) -> tuple[list[str], list[str], list[dict]]:
    sqls, errors, results = [], [], []
    for event in trace or []:
        if event.get("kind") != "tool":
            continue
        if event.get("tool") == "query":
            args = event.get("arguments") or {}
            if isinstance(args, dict) and isinstance(args.get("sql"), str):
                sqls.append(args["sql"])
        if event.get("error"):
            errors.append(str(event["error"]))
        if isinstance(event.get("result"), dict):
            results.append(event["result"])
    return sqls, errors, results


def failure_tags(task, output, trace) -> list:
    """Classify a failed rollout. Returns taxonomy names first, then extra detail tags."""
    output = output if isinstance(output, dict) else {}
    expected = task.meta.get("expected", {})
    sqls, errors, results = _sqls_from(trace)
    sql = output.get("sql") or (sqls[-1] if sqls else None)
    if expected.get("abstain"):
        correct = bool(output.get("abstained")) and bool(output.get("clarification"))
        return [] if correct else ["clarification_needed"]
    correct = bool(task.gold and task.gold.get("sql")) and compare_result(
        expected.get("kind"), (task.gold or {}).get("result") or [], (task.gold or {}).get("value"), output)
    if correct:
        return []
    tags: list[str] = []

    def add(tag):
        if tag not in tags:
            tags.append(tag)

    if output.get("abstained"):
        return ["over_abstention"]
    joined = "\n".join(errors)
    if re.search(r"syntax error|incomplete input|no such function|misuse of|unsupported", joined, re.I):
        add("dialect")
    elif re.search(r"no such (table|column)", joined, re.I):
        add("terminology")
    if re.search(r"not authorized|prohibited|only SELECT|one statement|timed out|timeout", joined, re.I):
        add("guard_violation")
    if output.get("error") and not _confident(output):
        # No usable answer: keep what the trace says about why, then mark the outcome.
        add("runtime_error" if str(output["error"]).startswith("model_error") else "no_submit")
        return tags
    if sql:
        used = set(re.findall(r"\b([ab])_[a-z_]+", sql)) | set(re.findall(r"\bkpi_([ab])\b", sql))
        if task.meta.get("cross_vendor") and len(used) == 1:
            add("terminology")
        missing_codes = [code for code in expected.get("codes", []) if code not in sql]
        if missing_codes:
            add("terminology")
        columns = KPI_COLUMNS.get(expected.get("kpi")) or KPI_COLUMNS.get(
            {"drop_delta": "drop_rate", "ho_delta": "ho_succ_rate", "dup_rate": "drop_rate"}.get(expected.get("variant")))
        if columns and "/" in sql and not all(col in sql for col in columns):
            add("kpi_formula")
        if columns and "/" not in sql and expected.get("kind") == "rate":
            add("kpi_formula")
        if expected.get("defect") == "kpi_duplicate" and not re.search(r"\bDISTINCT\b|GROUP BY", sql, re.I):
            add("data_quality")
        if expected.get("defect") == "kpi_late" and "load_time" not in sql:
            add("data_quality")
        if expected.get("scope", {}).get("level") in ("province", "city", "site") and "cm_" not in sql:
            add("scope")
            add("hierarchy")
    query = output.get("query") or {}
    window = expected.get("time_window")
    used_window = query.get("time_window")
    if window and (not isinstance(used_window, dict) or used_window.get("start") != window.get("start")
                   or used_window.get("end") != window.get("end")):
        add("time")
    if expected.get("grain") and query.get("grain") != expected.get("grain"):
        add("time")
    scope, used_scope = expected.get("scope") or {}, query.get("scope") or {}
    if scope and (used_scope.get("level") != scope.get("level")
                  or sorted(used_scope.get("ids") or []) != sorted(scope.get("ids") or [])):
        add("scope")
    rows = output.get("rows") or []
    children = expected.get("children_ids")
    if children and not set(children) <= {str(row[0]) for row in rows if row}:
        add("hierarchy")  # a row-oriented answer that does not cover every child of the scope
    if any(r.get("truncated") for r in results) and any(r.get("rows") == rows for r in results if r.get("truncated")):
        add("truncated")
    if not tags:
        tags = [tag for tag in task.tags if tag in TAXONOMY_TAGS] or ["unclassified"]
    return tags
