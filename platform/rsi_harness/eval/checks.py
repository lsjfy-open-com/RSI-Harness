#!/usr/bin/env python3
"""Deterministic, result-level checks for telecom O&M natural-language data queries.

Scope: string/number inspection of what a trial claims (SQL, query, answer,
rows) against what the task expects (`task.meta["expected"]`) and, when
present, the gold result. No database is queried and no model is called.

Why this exists (see docs, section 1.5): a wrong number in this domain looks
perfectly plausible, so an LLM judge reading the transcript will pass it. These
checks catch the mechanical failure modes: values outside a KPI range, a time
window that does not match the question, a hierarchy with missing children,
mixed units, and `LIMIT` truncation.

The contract of a check result:
- "passed"   the property was evaluated and holds;
- "failed"   the property was evaluated and is violated;
- "unknown"  the check could not be evaluated (fields missing, unparseable, no
  expectation available). Callers MUST NOT treat "unknown" as "passed". A
  check that raises internally also yields "unknown", never a crash.

Limitations: these are necessary, not sufficient, conditions for a correct
answer. They assume the agent reports its query honestly; a candidate that
omits `query` gets "unknown" (or "failed" where an answer was claimed without
any query), not a pass. Gold-dependent sub-checks are "unknown" without gold.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import datetime as _dt
import math
import re

from ..core.errors import ContractError
from ..core.records import Task, Trial

PASSED = "passed"
FAILED = "failed"
UNKNOWN = "unknown"
STATUSES = (PASSED, FAILED, UNKNOWN)

AGGREGATE_KINDS = ("count", "rate")
ROW_KINDS = ("count", "table", "topn")
GRAINS = {"15min": 900, "hour": 3600, "day": 86400, "week": 604800}
_TS_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d",
               "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y/%m/%d", "%Y%m%d%H%M%S", "%Y%m%d")
_UNIT_ALIASES = {"percent": "%", "pct": "%", "percentage": "%", "百分比": "%", "％": "%"}
_RATE_WORD = re.compile(r"[a-z_]*(rate|ratio|pct|percent)[a-z_]*|率|占比", re.I)
_AGG_COUNT = re.compile(r"\b(count|sum)\s*\(", re.I)
# MySQL `LIMIT offset, count` and `LIMIT count [OFFSET n]`: group 2 is the count when present.
_LIMIT = re.compile(r"\blimit\s+(\d+)\s*(?:,\s*(\d+))?", re.I)
_FETCH = re.compile(r"\bfetch\s+first\s+(\d+)\s+rows?\s+only", re.I)


@dataclass(frozen=True)
class CheckResult:
    """Outcome of one check. `detail` carries the evidence; it never contains gold answers."""

    name: str
    status: str
    detail: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.status not in STATUSES:
            raise ContractError("check status must be one of " + ", ".join(STATUSES))

    @property
    def ok(self) -> bool:
        """Convenience that is deliberately strict: only "passed" is ok."""
        return self.status == PASSED


_REGISTRY: dict = {}


def register(name):
    """Decorator: add a check to the registry. Duplicate names are refused."""
    if not isinstance(name, str) or not name:
        raise ContractError("check name must be a non-empty string")
    if name in _REGISTRY:
        raise ContractError("check already registered: " + name)

    def decorator(func):
        _REGISTRY[name] = func
        return func

    return decorator


def available():
    """Sorted names of every registered check."""
    return tuple(sorted(_REGISTRY))


def run_check(name, task, trial) -> CheckResult:
    """Run one check. Unknown names and wrong record types are ContractErrors.

    Any exception inside the check is converted to "unknown" with the reason
    in `detail`; a broken check must never surface as a pass or a crash.
    """
    if name not in _REGISTRY:
        raise ContractError("unknown check: " + str(name))
    if not isinstance(task, Task) or not isinstance(trial, Trial):
        raise ContractError("checks take a core.Task and a core.Trial")
    try:
        result = _REGISTRY[name](task, trial)
        if not isinstance(result, CheckResult) or result.name != name:
            raise ContractError("check returned an invalid result")
        return result
    except ContractError:
        raise
    except Exception as exc:  # malformed output must degrade, not crash the evaluator
        return CheckResult(name, UNKNOWN, {"reason": "check could not be evaluated: " + type(exc).__name__})


def run_all(names, task, trial) -> list:
    """Run several checks in the given order."""
    return [run_check(name, task, trial) for name in names]


# --- helpers -------------------------------------------------------------------

def _result(name, status, **detail) -> CheckResult:
    return CheckResult(name, status, dict(detail))


def _combine(name, parts) -> CheckResult:
    """Join sub-results: any "failed" fails; else any "unknown" is unknown; else passed; nothing -> unknown."""
    detail = {key: {"status": status, **info} for key, (status, info) in parts.items()}
    statuses = [status for status, _ in parts.values()]
    if FAILED in statuses:
        return _result(name, FAILED, checks=detail)
    if UNKNOWN in statuses or not statuses:
        return _result(name, UNKNOWN, checks=detail)
    return _result(name, PASSED, checks=detail)


def _sub(status, **info):
    return status, dict(info)


def _expected(task) -> dict:
    expected = task.meta.get("expected") if isinstance(task.meta, dict) else None
    return expected if isinstance(expected, dict) else {}


def _gold(task) -> dict:
    return task.gold if isinstance(task.gold, dict) else {}


def _output(trial) -> dict:
    return trial.output if isinstance(trial.output, dict) else {}


def _answer(output) -> dict:
    answer = output.get("answer")
    return answer if isinstance(answer, dict) else {}


def _query(output) -> dict:
    query = output.get("query")
    return query if isinstance(query, dict) else {}


def _claims_answer(output) -> bool:
    if output.get("abstained", False):
        return False
    if _answer(output).get("value") is not None:
        return True
    rows = output.get("rows")
    return isinstance(rows, list) and len(rows) > 0


def _kind(output, expected) -> str | None:
    kind = _answer(output).get("kind") or expected.get("kind")
    return kind if isinstance(kind, str) and kind else None


def _number(value):
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _parse_ts(value):
    """-> (datetime, date_only) or None. Tolerates the formats agents commonly emit; offsets are not accepted."""
    if isinstance(value, _dt.datetime):
        return value, False
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1]
    text = re.sub(r"\.\d+$", "", text)  # fractional seconds
    if not text:
        return None
    for fmt in _TS_FORMATS:
        try:
            parsed = _dt.datetime.strptime(text, fmt)
        except ValueError:
            continue
        return parsed, fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y%m%d")
    return None


def _window(value):
    """-> dict(start, end, start_date_only, end_date_only) or None when either bound is missing/unparseable."""
    if not isinstance(value, dict):
        return None
    start = _parse_ts(value.get("start"))
    end = _parse_ts(value.get("end"))
    if start is None or end is None:
        return None
    return {"start": start[0], "end": end[0], "start_date_only": start[1], "end_date_only": end[1]}


def _same_bound(got, exp, got_date_only, exp_date_only, is_end):
    """Two bounds name the same instant.

    A date-only bound means midnight, and for an end it also means "through
    that day": midnight or 23:59:59 of the same date are accepted.
    """
    if got == exp:
        return True
    if not (got_date_only or exp_date_only) or got.date() != exp.date():
        return False
    time_of_day = (exp if got_date_only else got).time()
    if time_of_day == _dt.time(0, 0):
        return True
    return is_end and time_of_day == _dt.time(23, 59, 59)


_SQL_NOISE = re.compile(r"/\*.*?\*/|--[^\n]*|'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"", re.S)


def _strip_sql(sql):
    """Blank out comments and string literals in one left-to-right pass.

    A single pass matters: stripping comments before literals would let a
    `--` inside a string literal swallow the rest of the line.
    """
    return _SQL_NOISE.sub(" ", sql)


def _sql_of(output):
    sql = output.get("sql")
    return sql if isinstance(sql, str) else None


def _sql_of(output):
    sql = output.get("sql")
    return sql if isinstance(sql, str) else None


def _looks_like_id(name, level):
    if not isinstance(name, str):
        return False
    low = name.strip().lower()
    return "id" in low or (bool(level) and (low == level or low in (level + "_name", level + "id", level + "nm")))


def _id_columns(columns, level):
    """Indexes of columns that plausibly hold entity ids at `level`."""
    if not isinstance(columns, list):
        return []
    return [index for index, name in enumerate(columns) if _looks_like_id(name, level)]


def _ids_in_rows(rows, columns, level):
    """Every value found in an id-like column, as stripped strings."""
    found = set()
    indexes = _id_columns(columns, level)
    for row in rows:
        if isinstance(row, dict):
            for key, cell in row.items():
                if cell is not None and (not isinstance(columns, list) or key in columns) and _looks_like_id(key, level):
                    found.add(str(cell).strip())
        elif isinstance(row, (list, tuple)):
            for index in indexes:
                if index < len(row) and row[index] is not None:
                    found.add(str(row[index]).strip())
    return found


def _cell(row, index, columns):
    """Cell `index` of a row that is a sequence, or the column named at that index when the row is a dict."""
    if isinstance(row, dict):
        return row.get(columns[index]) if index < len(columns) else None
    if isinstance(row, (list, tuple)) and index < len(row):
        return row[index]
    return None


def _normalise_unit(unit):
    if not isinstance(unit, str):
        return None
    text = unit.strip().lower()
    return _UNIT_ALIASES.get(text, text)


# --- checks --------------------------------------------------------------------

@register("kpi_range")
def kpi_range(task, trial) -> CheckResult:
    """The stated KPI value lies in its valid range.

    Range source, in order: `meta.expected.range` ([lo, hi], inclusive); else
    rate -> [0, 100]; else count -> [0, inf). Other kinds without an expected
    range are "unknown". A missing, non-numeric, NaN or infinite value is
    "unknown" (no number is claimed, so there is no range to violate).
    """
    output = _output(trial)
    expected = _expected(task)
    kind = _kind(output, expected)
    value = _number(_answer(output).get("value"))
    if value is None:
        return _result("kpi_range", UNKNOWN, reason="no numeric answer value", kind=kind)
    span = expected.get("range")
    if isinstance(span, (list, tuple)) and len(span) == 2:
        lo, hi = (_number(span[0]), _number(span[1]))
        if lo is None or hi is None:
            return _result("kpi_range", UNKNOWN, reason="expected range is not numeric", kind=kind)
    elif kind == "rate":
        lo, hi = 0.0, 100.0
    elif kind == "count":
        lo, hi = 0.0, math.inf
    else:
        return _result("kpi_range", UNKNOWN, reason="no expected range for this kind", kind=kind)
    if lo <= value <= hi:
        return _result("kpi_range", PASSED, value=value, lo=lo, hi=hi if math.isfinite(hi) else None, kind=kind)
    return _result("kpi_range", FAILED, value=value, lo=lo, hi=hi if math.isfinite(hi) else None, kind=kind)


@register("time_window_coverage")
def time_window_coverage(task, trial) -> CheckResult:
    """The query's time window and grain match the expected ones; a series must span the window.

    Sub-checks: `window` (expected vs `query.time_window`, compared after
    parsing; a date-only end also matches midnight or 23:59:59 of that day,
    a date-only start only midnight), `grain`
    (both present and different -> failed), and `series` (when the answer kind
    is "series": the timestamps in the time column must reach both ends of the
    window within one grain).
    """
    output = _output(trial)
    expected = _expected(task)
    exp_window = _window(expected.get("time_window"))
    if exp_window is None:
        return _result("time_window_coverage", UNKNOWN, reason="task has no parseable expected time window")
    query = _query(output)
    got_window = _window(query.get("time_window"))
    parts = {}
    if got_window is None:
        if _claims_answer(output):
            parts["window"] = _sub(FAILED, reason="an answer was claimed but the query has no parseable time window")
        else:
            parts["window"] = _sub(UNKNOWN, reason="no query time window and no answer claimed")
    else:
        start_ok = _same_bound(got_window["start"], exp_window["start"], got_window["start_date_only"], exp_window["start_date_only"], False)
        end_ok = _same_bound(got_window["end"], exp_window["end"], got_window["end_date_only"], exp_window["end_date_only"], True)
        detail = {"expected": [exp_window["start"].isoformat(), exp_window["end"].isoformat()],
                  "got": [got_window["start"].isoformat(), got_window["end"].isoformat()]}
        if start_ok and end_ok:
            parts["window"] = _sub(PASSED, **detail)
        else:
            parts["window"] = _sub(FAILED, start_matches=start_ok, end_matches=end_ok, **detail)
    exp_grain = expected.get("grain")
    got_grain = query.get("grain")
    if isinstance(exp_grain, str) and exp_grain and isinstance(got_grain, str) and got_grain:
        parts["grain"] = _sub(PASSED if exp_grain == got_grain else FAILED, expected=exp_grain, got=got_grain)
    else:
        parts["grain"] = _sub(UNKNOWN, expected=exp_grain, got=got_grain)
    if _kind(output, expected) == "series":
        parts["series"] = _series_span(output, got_window or exp_window, exp_grain or got_grain)
    return _combine("time_window_coverage", parts)


def _series_span(output, window, grain):
    rows = output.get("rows")
    columns = output.get("columns")
    if not isinstance(rows, list):
        return _sub(UNKNOWN, reason="series answer without rows")
    if not rows:
        return _sub(UNKNOWN, reason="series answer has no rows")
    if not isinstance(columns, list) or not columns:
        return _sub(UNKNOWN, reason="series answer without column names")
    time_index = None
    for index, name in enumerate(columns):
        if isinstance(name, str) and any(word in name.lower() for word in ("time", "date", "ts", "时间", "日期")):
            time_index = index
            break
    if time_index is None:
        for index in range(len(columns)):
            if _parse_ts(_cell(rows[0], index, columns)) is not None:
                time_index = index
                break
    if time_index is None:
        return _sub(UNKNOWN, reason="no time column identified")
    stamps = []
    for row in rows:
        parsed = _parse_ts(_cell(row, time_index, columns))
        if parsed is None:
            return _sub(UNKNOWN, reason="unparseable timestamp in time column")
        stamps.append(parsed[0])
    delta = GRAINS.get(grain) if isinstance(grain, str) else None
    if delta is None:
        return _sub(UNKNOWN, reason="no grain to judge series coverage", n_points=len(stamps))
    start, end = window["start"], window["end"]
    if window["end_date_only"]:
        end = end.replace(hour=23, minute=59, second=59)
    first, last = min(stamps), max(stamps)
    covers = first <= start + _dt.timedelta(seconds=delta) and last >= end - _dt.timedelta(seconds=delta)
    expected_points = int((end - start).total_seconds() // delta) + 1
    return _sub(PASSED if covers else FAILED, first=first.isoformat(), last=last.isoformat(), n_points=len(stamps),
                expected_points=expected_points, window=[start.isoformat(), end.isoformat()])


def _children(expected, scope, level, gold, kind):
    """Ids the output must cover and where they came from: (set, source). Empty set when unknown.

    Explicit expectations (`children_ids`, `scope.ids`) apply to any kind. The
    gold-derived fallback assumes the first / id-named gold column is an entity
    id, which only holds for row-oriented kinds (count/table/topn), never for a
    series whose first column is time.
    """
    raw = expected.get("children_ids")
    if isinstance(raw, (list, tuple)):
        return {str(item).strip() for item in raw if item is not None}, "meta.expected.children_ids"
    if isinstance(scope.get("ids"), (list, tuple)) and scope["ids"]:
        return {str(item).strip() for item in scope["ids"] if item is not None}, "meta.expected.scope.ids"
    if kind not in ROW_KINDS:
        return set(), None
    gold_rows = gold.get("result")
    if isinstance(gold_rows, list) and gold_rows:
        gold_columns = gold.get("columns") if isinstance(gold.get("columns"), list) else None
        if gold_columns is None:
            # Without column names the first column is assumed to be the entity id.
            first = set()
            for row in gold_rows:
                if isinstance(row, (list, tuple)) and row and row[0] is not None:
                    first.add(str(row[0]).strip())
            return first, "gold.result[first column]"
        found = _ids_in_rows(gold_rows, gold_columns, level)
        if found:
            return found, "gold.result"
    return set(), None


@register("hierarchy_completeness")
def hierarchy_completeness(task, trial) -> CheckResult:
    """Every child of the expected scope appears in the output; row count equals the gold row count.

    Children come from `meta.expected.children_ids`, else a non-empty
    `meta.expected.scope.ids`, else (row kinds only) the first or id-named
    column of `gold.result`. Which children are missing is not reported, only
    how many: gold is private. Output ids are `query.scope.ids` plus every id-like column
    of `rows`. Row count is checked when `gold.result` is a list and the kind
    is count/table/topn. With no children and no gold rows the result is
    "unknown", not "passed".
    """
    output = _output(trial)
    expected = _expected(task)
    gold = _gold(task)
    kind = _kind(output, expected)
    scope = expected.get("scope") if isinstance(expected.get("scope"), dict) else {}
    level = scope.get("level") if isinstance(scope.get("level"), str) else None
    rows = output.get("rows")
    columns = output.get("columns")
    parts = {}

    children, source = _children(expected, scope, level, gold, kind)
    if not children:
        parts["children"] = _sub(UNKNOWN, reason="no children of the expected scope are known")
    elif not _claims_answer(output):
        # Nothing is claimed, so nothing can be shown to be missing.
        parts["children"] = _sub(UNKNOWN, reason="no answer claimed", n_children=len(children))
    else:
        query_scope = _query(output).get("scope")
        got = set()
        if isinstance(query_scope, dict) and isinstance(query_scope.get("ids"), (list, tuple)):
            got.update(str(item).strip() for item in query_scope["ids"] if item is not None)
        if isinstance(rows, list):
            got.update(_ids_in_rows(rows, columns, level))
        # Only a count: gold child ids are private and must not leak into reports or proposer feedback.
        n_missing = len(children - got)
        parts["children"] = _sub(FAILED if n_missing else PASSED, source=source, n_children=len(children),
                                 n_output_ids=len(got), n_missing=n_missing)

    gold_rows = gold.get("result")
    if isinstance(gold_rows, list) and kind in ROW_KINDS:
        if isinstance(rows, list):
            parts["row_count"] = _sub(PASSED if len(rows) == len(gold_rows) else FAILED,
                                      got=len(rows), expected=len(gold_rows))
        else:
            parts["row_count"] = _sub(UNKNOWN, reason="output has no rows")
    return _combine("hierarchy_completeness", parts)


@register("unit_consistency")
def unit_consistency(task, trial) -> CheckResult:
    """`answer.unit` equals `meta.expected.unit` (after aliasing); a rate SQL must not mix counts and rates without a division.

    SQL sub-rule for kind "rate", only when determinable: a division (`/`)
    passes; a rate-named column together with COUNT/SUM aggregates and no
    division fails; a rate-named column alone passes; otherwise "unknown".
    """
    output = _output(trial)
    expected = _expected(task)
    kind = _kind(output, expected)
    parts = {}
    exp_unit = expected.get("unit")
    if exp_unit is not None:
        got_unit = _normalise_unit(_answer(output).get("unit"))
        want = _normalise_unit(exp_unit)
        if got_unit is None or want is None:
            parts["unit"] = _sub(UNKNOWN, expected=exp_unit, got=_answer(output).get("unit"))
        else:
            parts["unit"] = _sub(PASSED if got_unit == want else FAILED, expected=want, got=got_unit)
    if kind == "rate":
        sql = _sql_of(output)
        if sql is None or not sql.strip():
            parts["sql"] = _sub(UNKNOWN, reason="no SQL text")
        else:
            text = _strip_sql(sql).lower()
            if "/" in text or re.search(r"\bdiv\b", text):
                parts["sql"] = _sub(PASSED, reason="rate derived by division")
            else:
                rate_cols = sorted(set(match.group(0) for match in _RATE_WORD.finditer(text)))
                if rate_cols:
                    mixes = bool(_AGG_COUNT.search(text))
                    parts["sql"] = _sub(FAILED if mixes else PASSED, rate_columns=rate_cols[:10], count_aggregates=mixes)
                else:
                    parts["sql"] = _sub(UNKNOWN, reason="no division and no rate-named column; cannot tell")
    if not parts:
        parts["unit"] = _sub(UNKNOWN, reason="no expected unit and not a rate")
    return _combine("unit_consistency", parts)


@register("no_truncation")
def no_truncation(task, trial) -> CheckResult:
    """The SQL does not truncate what the question asks for.

    Rules: every LIMIT / FETCH FIRST n must be >= `meta.expected.min_rows`
    (or `len(gold.result)` when min_rows is absent; a LIMIT with neither is
    "unknown" unless the aggregate rule below decides). No LIMIT at all passes. For aggregate kinds (count/rate) a
    LIMIT is refused unless the gold SQL has one; without a
    gold SQL, a LIMIT on a GROUP BY query fails and on a plain aggregate is
    "unknown". No LIMIT at all passes.
    """
    output = _output(trial)
    expected = _expected(task)
    kind = _kind(output, expected)
    sql = _sql_of(output)
    if sql is None or not sql.strip():
        return _result("no_truncation", UNKNOWN, reason="no SQL text; cannot inspect",
                       answer_claimed=_claims_answer(output))
    text = _strip_sql(sql)
    limits = [int(match.group(2) or match.group(1)) for match in _LIMIT.finditer(text)]
    limits += [int(match.group(1)) for match in _FETCH.finditer(text)]
    gold_rows = _gold(task).get("result")
    min_rows = _number(expected.get("min_rows"))
    if min_rows is None and isinstance(gold_rows, list):
        min_rows = float(len(gold_rows))
    parts = {}
    if not limits:
        parts["limit_size"] = _sub(PASSED, limits=[])
    elif min_rows is not None:
        if min(limits) < min_rows:
            parts["limit_size"] = _sub(FAILED, limits=limits, min_rows=min_rows)
        else:
            parts["limit_size"] = _sub(PASSED, limits=limits, min_rows=min_rows)
    if kind in AGGREGATE_KINDS and limits:
        gold_sql = _gold(task).get("sql")
        if isinstance(gold_sql, str) and gold_sql.strip():
            gold_limits = bool(_LIMIT.search(_strip_sql(gold_sql)) or _FETCH.search(_strip_sql(gold_sql)))
            parts["aggregate_limit"] = _sub(PASSED if gold_limits else FAILED, limits=limits, gold_sql_has_limit=gold_limits)
        elif re.search(r"\bgroup\s+by\b", text, re.I):
            parts["aggregate_limit"] = _sub(FAILED, limits=limits, reason="LIMIT on a grouped aggregate; a truncated group is silently dropped")
        else:
            parts["aggregate_limit"] = _sub(UNKNOWN, limits=limits, reason="LIMIT on a single-row aggregate without gold SQL")
    return _combine("no_truncation", parts)
