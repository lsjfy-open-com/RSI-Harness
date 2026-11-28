#!/usr/bin/env python3
"""Baseline NLQ agent loop: question + schema + harness artifacts -> tool loop -> output.

Scope: tools ``schema`` / ``query`` / ``submit`` / ``ask_user`` over a read-only SQLite
connection; the model client is injected (duck-typed ``chat``); every model and tool call
is recorded as a trace event. The agent never sees gold answers or hidden tables.

Limitations: ``output.query`` is *inferred* from the SQL the agent actually ran (quoted
time literals, known object ids / names, grouping expression), so it is a heuristic record
of what was used, not a parse of the question. A model that never calls a tool cannot
finish. No retries on transport errors. A model client that raises a ``HarnessError``
(``ModelError``, ``SandboxError``, ``BudgetError``, the runner's ``RolloutDeadline``) is
re-raised for the runner to classify; any other exception becomes ``output.error``.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
import re
import time

from rsi_harness.core.errors import HarnessError

from .harness import Harness
from .sqlite_ro import QueryError, ReadOnlyDB
from .synthesize import TIME_FMT, VENDORS, kpi_table, schema_ddl

TOOLS_SPEC = (
    {"type": "function", "function": {
        "name": "schema", "description": "Return the DDL of one table, or of every table with the data time range.",
        "parameters": {"type": "object", "properties": {"table": {"type": "string"}}, "required": []}}},
    {"type": "function", "function": {
        "name": "query", "description": "Run one read-only SELECT/WITH statement. Rows are capped.",
        "parameters": {"type": "object", "properties": {"sql": {"type": "string"}, "limit": {"type": "integer"}},
                       "required": ["sql"]}}},
    {"type": "function", "function": {
        "name": "submit", "description": "Finish with an answer. Pass {sql, answer:{value,unit,kind}, query:{time_window,grain,scope}}.",
        "parameters": {"type": "object", "properties": {"answer_json": {"type": "object"}}, "required": ["answer_json"]}}},
    {"type": "function", "function": {
        "name": "ask_user", "description": "Finish by asking the user for the missing information instead of guessing.",
        "parameters": {"type": "object", "properties": {"clarification": {"type": "string"}}, "required": ["clarification"]}}},
)
EVENT_KEYS = ("step", "kind", "tool", "arguments", "result", "error", "latency_s", "tokens")
LEVELS = ("province", "city", "site", "ne", "board", "cell")
NAME_TABLES = {"province": ("cm_province", "province_id", "province_name"),
               "city": ("cm_city", "city_id", "city_name"), "site": ("cm_site", "site_id", "site_name"),
               "ne": ("cm_ne", "ne_id", "ne_name"), "board": ("cm_board", "board_id", None),
               "cell": ("cm_cell", "cell_id", "cell_name")}
_TIME_LITERAL = re.compile(r"'(\d{4}-\d{2}-\d{2})(?: (\d{2}:\d{2}(?::\d{2})?))?'")
_SUBSTR_GRAIN = re.compile(r"substr\s*\(\s*[\w.]*period_start\s*,\s*1\s*,\s*(10|13|16)\s*\)", re.I)
_STRFTIME_GRAIN = re.compile(r"strftime\s*\(\s*'(%Y-%m-%d(?: %H)?)'\s*,\s*[\w.]*period_start", re.I)
_NUDGE = "请调用 submit 工具提交结果（answer_json 含 sql、answer、query），或调用 ask_user 澄清。不要直接回复文字。"


def _event(step, kind, tool=None, arguments=None, result=None, error=None, latency_s=None, tokens=None) -> dict:
    return {"step": step, "kind": kind, "tool": tool, "arguments": arguments, "result": result, "error": error,
            "latency_s": latency_s, "tokens": tokens}


def _as_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def make_output(*, sql=None, columns=None, rows=None, answer=None, abstained=False, clarification=None,
                error=None, query=None) -> dict:
    """The output contract consumed by ``evaluator`` and ``eval.checks``."""
    answer = answer or {}
    query = query or {}
    scope = query.get("scope") or {}
    return {
        "sql": sql if isinstance(sql, str) else None,
        "columns": list(columns or []),
        "rows": [list(row) for row in (rows or [])],
        "answer": {"value": answer.get("value"), "unit": answer.get("unit"), "kind": answer.get("kind")},
        "abstained": bool(abstained),
        "clarification": clarification if isinstance(clarification, str) and clarification.strip() else None,
        "error": error,
        "query": {"time_window": query.get("time_window"), "grain": query.get("grain"),
                  "scope": {"level": scope.get("level"), "ids": list(scope["ids"]) if scope.get("ids") else None}},
    }


def _normalise_value(value, kind):
    if kind == "topn":
        if isinstance(value, list):
            return value
        return [value] if value is not None else None
    if kind in ("count", "rate"):
        number = _as_number(value)
        if number is None:
            return None
        return int(number) if float(number).is_integer() else number
    return value if value is None or isinstance(value, (int, float, str)) else None


def load_names(db: ReadOnlyDB) -> dict:
    """Per hierarchy level: {id or name: id} for resolving what a SQL text refers to."""
    names = {}
    for level, (table, id_col, name_col) in NAME_TABLES.items():
        rows = db.execute(f"SELECT {id_col}, {name_col or id_col} FROM {table}")["rows"]
        mapping = {}
        for identifier, name in rows:
            mapping[identifier] = identifier
            if name_col:
                mapping[name] = identifier
        names[level] = mapping
    return names


def infer_time_window(sql: str) -> dict | None:
    stamps = []
    for date, clock in _TIME_LITERAL.findall(sql):
        stamps.append(datetime.strptime(f"{date} {clock or '00:00:00'}", TIME_FMT))
    if len(stamps) < 2:
        return None
    start, end = min(stamps), max(stamps)
    if start == end:
        return None
    return {"start": start.strftime(TIME_FMT), "end": end.strftime(TIME_FMT)}


def infer_grain(sql: str) -> str | None:
    match = _SUBSTR_GRAIN.search(sql)
    if match:
        return {"10": "day", "13": "hour", "16": "15min"}[match.group(1)]
    match = _STRFTIME_GRAIN.search(sql)
    if match:
        return "hour" if match.group(1).endswith("%H") else "day"
    if re.search(r"\bkpi_[ab]\b", sql):
        return "15min"
    return None


def infer_scope(sql: str, names: dict) -> dict:
    """Most specific object level referenced by a quoted id or name. No object literal at all
    means the whole database, which here is the single province."""
    for level in reversed(LEVELS):
        found = []
        for key, identifier in names[level].items():
            if re.search(r"['\"]" + re.escape(key) + r"['\"]", sql):
                found.append(identifier)
        if found:
            return {"level": level, "ids": sorted(set(found))}
    provinces = sorted(set(names["province"].values()))
    if len(provinces) == 1:
        return {"level": "province", "ids": provinces}
    return {"level": None, "ids": None}


def infer_query(sql: str | None, names: dict) -> dict:
    """What the SQL actually used: time literals, grouping grain, the most specific object level."""
    if not sql:
        return {"time_window": None, "grain": None, "scope": {"level": None, "ids": None}}
    return {"time_window": infer_time_window(sql), "grain": infer_grain(sql), "scope": infer_scope(sql, names)}


def _scope_query(payload_query: dict, names: dict, sql: str | None) -> dict:
    """Prefer the agent's declared query; fill gaps from the SQL it ran."""
    inferred = infer_query(sql, names)
    declared = payload_query if isinstance(payload_query, dict) else {}
    window = declared.get("time_window") if isinstance(declared.get("time_window"), dict) else None
    if not (window and window.get("start") and window.get("end")):
        window = inferred["time_window"]
    grain = declared.get("grain") if declared.get("grain") in ("15min", "hour", "day") else inferred["grain"]
    scope = declared.get("scope") if isinstance(declared.get("scope"), dict) else None
    level = scope.get("level") if scope and scope.get("level") in LEVELS else None
    declared_ids = scope.get("ids") if scope and isinstance(scope.get("ids"), list) else []
    ids = [i for i in declared_ids if isinstance(i, str)]
    if level and not ids:
        ids = inferred["scope"]["ids"] if inferred["scope"]["level"] == level else []
    if not level:
        level, ids = inferred["scope"]["level"], inferred["scope"]["ids"]
    return {"time_window": window, "grain": grain, "scope": {"level": level, "ids": ids or None}}


def build_system_prompt(harness: Harness, data_range: dict) -> str:
    parts = [harness.prompt.strip(), "", "# 技能"]
    for name, text in harness.skills.items():
        parts += [f"## skill: {name}", text.strip()]
    parts += ["", "# 知识库（knowledge/glossary.json）", json.dumps(harness.glossary, ensure_ascii=False, indent=1),
              "", "# 指标口径（model/metrics.json）", json.dumps(harness.metrics, ensure_ascii=False, indent=1),
              "", f"# 数据范围：{data_range['start']} 至 {data_range['end']}（15 分钟粒度 KPI，时间格式 YYYY-MM-DD HH:MM:SS）",
              "", "# 可用工具：" + ", ".join(harness.tools) + "。先用 schema 查看表结构。"]
    return "\n".join(parts)


def _payload_from_text(content):
    """A plain-text reply that is itself a JSON answer object is accepted as a submit payload."""
    if not content:
        return None
    text = content.strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(text[start:end + 1])
    except ValueError:
        return None
    if isinstance(value, dict) and ("answer" in value or "sql" in value or "value" in value):
        return value
    return None


class _Session:
    def __init__(self, db: ReadOnlyDB, harness: Harness, trace: list, sink, names: dict, data_range: dict):
        self.db, self.harness, self.trace, self.sink = db, harness, trace, sink
        self.names, self.data_range = names, data_range
        self.ddl = {name: ddl for name, ddl in schema_ddl(_db_vendors(db)).items() if not name.startswith(("faults", "x_"))}
        self.sql_run: list[str] = []
        self.last_result = None

    def record(self, event: dict):
        self.trace.append(event)
        if self.sink is not None:
            self.sink(event) if callable(self.sink) else self.sink.append(event)

    def scope_query(self, payload_query, sql):
        return _scope_query(payload_query, self.names, sql)

    def schema(self, args):
        table = args.get("table")
        if table is None:
            return {"tables": [{"name": name, "ddl": ddl} for name, ddl in self.ddl.items()],
                    "data_range": self.data_range}, None
        if table in self.db.tables and table not in self.ddl:
            return {"error": f"table {table} is not accessible"}, None
        if table not in self.ddl:
            return {"error": f"no such table: {table}"}, None
        return {"table": table, "ddl": self.ddl[table]}, None

    def query(self, args):
        sql = args.get("sql")
        limit = args.get("limit")
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 1):
            return {"error": "limit must be a positive integer"}, None
        try:
            result = self.db.execute(sql, limit)
        except QueryError as exc:
            return {"error": str(exc)}, None
        self.sql_run.append(sql)
        self.last_result = result
        return result, None

    def submit(self, args):
        payload = args.get("answer_json")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                return {"error": "answer_json must be a JSON object"}, None
        if not isinstance(payload, dict):
            return {"error": "answer_json must be a JSON object with answer{value,unit,kind}"}, None
        answer = payload.get("answer") if isinstance(payload.get("answer"), dict) else {}
        kind = answer.get("kind") or payload.get("kind")
        if kind not in ("count", "rate", "topn", "series", "table"):
            return {"error": "answer.kind must be one of count, rate, topn, series, table"}, None
        sql = payload.get("sql")
        if sql is not None and not isinstance(sql, str):
            return {"error": "sql must be a string or null"}, None
        result = None
        if sql:
            try:
                result = self.db.execute(sql, None)
            except QueryError as exc:
                return {"error": "submit sql failed: " + str(exc)}, None
            self.sql_run.append(sql)
        elif self.last_result is not None:
            result = self.last_result
        rows = result["rows"] if result else []
        columns = result["columns"] if result else []
        value = _normalise_value(answer.get("value", payload.get("value")), kind)
        if value is None and kind in ("count", "rate") and rows and rows[0]:
            value = _normalise_value(rows[0][-1], kind)
        if value is None and kind == "topn" and rows:
            value = [row[0] for row in rows]
        output = make_output(sql=sql, columns=columns, rows=rows,
                             answer={"value": value, "unit": answer.get("unit") or payload.get("unit"), "kind": kind},
                             query=self.scope_query(payload.get("query"), sql or (self.sql_run[-1] if self.sql_run else None)))
        return {"ok": True, "value": value, "row_count": len(rows)}, output

    def ask_user(self, args):
        text = args.get("clarification")
        if not isinstance(text, str) or not text.strip():
            return {"error": "clarification must be a non-empty string"}, None
        output = make_output(abstained=True, clarification=text.strip(),
                             query=self.scope_query(None, self.sql_run[-1] if self.sql_run else None))
        return {"ok": True}, output

    def dispatch(self, name, args):
        if name not in self.harness.tools:
            return {"error": f"tool {name} is not enabled"}, None
        handler = {"schema": self.schema, "query": self.query, "submit": self.submit, "ask_user": self.ask_user}.get(name)
        if handler is None:
            return {"error": f"unknown tool {name}"}, None
        if not isinstance(args, dict):
            return {"error": f"{name}: arguments must be an object"}, None
        try:
            return handler(args)
        except QueryError as exc:
            return {"error": str(exc)}, None
        except (TypeError, ValueError, KeyError) as exc:
            return {"error": f"{name}: invalid arguments ({type(exc).__name__})"}, None


def _normalise_calls(tool_calls) -> list[tuple[str, dict]]:
    calls = []
    for index, call in enumerate(tool_calls or []):
        if not isinstance(call, dict):
            continue
        name = call.get("name")
        arguments = call.get("arguments")
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except ValueError:
                arguments = {"__invalid__": arguments[:200]}
        if not isinstance(arguments, dict):
            arguments = {}
        calls.append((call.get("id") or f"call_{index}", name, arguments))
    return calls


def run_agent(task_input, db_path, harness: Harness, chat, model="fake", max_steps=12, seed=0, trace_sink=None):
    """Run one rollout. Returns (trace, output). ``chat`` is the injected model client."""
    question = task_input.get("question") if isinstance(task_input, dict) else task_input
    if not isinstance(question, str) or not question.strip():
        raise ValueError("task_input.question must be a non-empty string")
    caller = chat if callable(chat) else getattr(chat, "chat", None)
    if not callable(caller):
        raise ValueError("chat must be callable or expose a .chat method")
    steps = min(int(max_steps), harness.config.max_steps)
    trace: list[dict] = []
    sink = trace_sink if callable(trace_sink) or hasattr(trace_sink, "append") else None
    specs = [spec for spec in TOOLS_SPEC if spec["function"]["name"] in harness.tools]
    with ReadOnlyDB(db_path, timeout_s=harness.config.query_timeout_s, max_rows=max(1, harness.config.row_limit)) as db:
        names = load_names(db)
        data_range = _data_range(db)
        session = _Session(db, harness, trace, sink, names, data_range)
        messages = [{"role": "system", "content": build_system_prompt(harness, data_range)},
                    {"role": "user", "content": question.strip()
                     + "\n\n请先调用 schema 了解表结构，用 query 取数，最后调用 submit 提交；信息不足时调用 ask_user。"}]
        output, error, nudges = None, None, 0
        for step in range(1, steps + 1):
            started = time.monotonic()
            try:
                response = caller(model=model, messages=messages, tools=specs, seed=seed + step - 1, temperature=None)
            except HarnessError as exc:
                # ModelError / SandboxError / BudgetError / RolloutDeadline are the runner's controlled
                # failure classes (D11): they must propagate so an infrastructure failure is never
                # scored as an agent failure.
                session.record(_event(step, "model", error=type(exc).__name__, latency_s=round(time.monotonic() - started, 6)))
                raise
            except Exception as exc:  # any other client failure ends the rollout with output.error
                error = f"model_error: {type(exc).__name__}"
                session.record(_event(step, "model", error=error, latency_s=round(time.monotonic() - started, 6)))
                break
            latency = getattr(response, "latency_s", None)
            latency = float(latency) if isinstance(latency, (int, float)) else round(time.monotonic() - started, 6)
            usage = getattr(response, "usage", None) or {}
            content = getattr(response, "content", None)
            calls = _normalise_calls(getattr(response, "tool_calls", None))
            session.record(_event(step, "model", arguments={"messages": len(messages)},
                                  result={"content": content, "tool_calls": [{"name": n, "arguments": a} for _, n, a in calls],
                                          "model": getattr(response, "model", None),
                                          "finish_reason": getattr(response, "finish_reason", None)},
                                  latency_s=latency, tokens=dict(usage) if isinstance(usage, dict) else None))
            if not calls:
                payload = _payload_from_text(content)
                if payload is not None:
                    result, output = session.submit({"answer_json": payload})
                    session.record(_event(step, "tool", "submit", payload, result, result.get("error")))
                    if output is None:
                        messages.append({"role": "assistant", "content": content})
                        messages.append({"role": "user", "content": "提交被拒绝：" + str(result.get("error")) + " " + _NUDGE})
                        continue
                    break
                nudges += 1
                if nudges >= 2 or not (content or "").strip():
                    error = "no_tool_call"
                    break
                messages.append({"role": "assistant", "content": content})
                messages.append({"role": "user", "content": _NUDGE})
                continue
            nudges = 0
            messages.append({"role": "assistant", "content": content,
                             "tool_calls": [{"id": cid, "type": "function", "function": {"name": name, "arguments": args}}
                                            for cid, name, args in calls]})
            for call_id, name, args in calls:
                tool_started = time.monotonic()
                result, final = session.dispatch(name, args)
                session.record(_event(step, "tool", name, args, result, result.get("error") if isinstance(result, dict) else None,
                                      latency_s=round(time.monotonic() - tool_started, 6)))
                messages.append({"role": "tool", "tool_call_id": call_id, "content": json.dumps(result, ensure_ascii=False)})
                if final is not None:
                    output = final
                    break
            if output is not None:
                break
        else:
            error = "max_steps_exceeded"
    if output is None:
        output = make_output(error=error, query=session.scope_query(None, session.sql_run[-1] if session.sql_run else None))
    return trace, output


def _db_vendors(db: ReadOnlyDB) -> tuple:
    return tuple(v for v in VENDORS if kpi_table(v) in db.public)


def _data_range(db: ReadOnlyDB) -> dict:
    kpi_tables = sorted(t for t in db.public if t.startswith("kpi_"))
    if not kpi_tables:
        return {"start": None, "end": None}
    row = db.execute(f"SELECT MIN(period_start), MAX(period_start) FROM {kpi_tables[0]}")["rows"][0]
    end = (datetime.strptime(row[1], TIME_FMT) + timedelta(minutes=15)).strftime(TIME_FMT) if row[1] else None
    return {"start": row[0], "end": end}
