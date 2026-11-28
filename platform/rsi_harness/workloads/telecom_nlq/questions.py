#!/usr/bin/env python3
"""Question generator for the synthetic telecom database: templates, gold SQL, splits.

Scope: ten parameterised templates (see ``TEMPLATES``), each instance carrying gold
SQL / result / value, an ``expected`` block (time window, grain, scope, kind, unit) and
taxonomy tags. Splits are dealt by *cluster* (template x object x variant; instances in a
cluster only differ by time window) and by *era* (train uses the earliest days, val and
test later, disjoint days), so test measures drift as well as generalisation.

Limitations: clusters are a proxy for "intent"; the taxonomy tags are hypotheses from
the domain analysis, not validated categories. ``regression`` samples every template but
draws its windows from the whole data range. Gold SQL encodes one documented convention
(window left-closed / right-open, counters summed over 15-minute periods, rates in %).
A trap is only claimed where it is real, checked against a wrong-but-plausible query at build
time: a data-quality task is kept when the naive query gives a different answer, ``cross_vendor``
is set only when a single-vendor query gives a different answer, and ``time`` is kept only when
the window moved by one hour gives a different answer (``meta.time_sensitive``). A count task is
never kept with an answer below ``MIN_COUNT``. The tags terminology, formula and scope are not
verified against a naive query.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
import os
import random
import re
import sqlite3

from rsi_harness.core import Task
from rsi_harness.core.errors import ContractError

from .sqlite_ro import QueryError, ReadOnlyDB
from .synthesize import TIME_FMT, VENDOR_PREFIX

TEMPLATES = ("alarm_count_city", "topn_boards", "kpi_rate", "kpi_series_hour", "province_aggregate",
             "kpi_data_quality", "clarify", "incident_worst_cell", "ticket_count_city", "site_alarm_table")
TAXONOMY_TAGS = ("terminology", "kpi_formula", "scope", "hierarchy", "time", "data_quality", "dialect",
                 "clarification_needed")
SPLITS = ("train", "val", "test", "regression")
DEAL_CYCLE = ("regression", "train", "val", "train", "test", "val", "test", "train")
CAPS = {"train": 8, "val": 5, "test": 5, "regression": 2}
INSTANCES_PER_CLUSTER = (1, 1, 2)
RANGE_RATE = [0.0, 100.0]
MIN_COUNT = 3
SITE_TABLE_WINDOW_HOURS = (1, 2, 3, 4)

KPI = {
    "drop_rate": {"zh": "掉线率", "num": "erab_drop", "den": "rrc_estab_succ", "unit": "%"},
    "ho_succ_rate": {"zh": "切换成功率", "num": "ho_succ", "den": "ho_att", "unit": "%"},
    "estab_succ_rate": {"zh": "RRC连接建立成功率", "num": "rrc_estab_succ", "den": "rrc_estab_att", "unit": "%"},
}
SUM_METRICS = {
    "dl_gb": {"zh": "下行流量", "unit": "GB"},
    "ul_gb": {"zh": "上行流量", "unit": "GB"},
    "rrc_estab_att": {"zh": "RRC连接建立请求次数", "unit": "次"},
    "rrc_estab_succ": {"zh": "RRC连接建立成功次数", "unit": "次"},
    "erab_drop": {"zh": "ERAB异常释放次数", "unit": "次"},
    "ho_att": {"zh": "切换尝试次数", "unit": "次"},
    "ho_succ": {"zh": "切换成功次数", "unit": "次"},
}
KPI_JOINS = (" JOIN cm_cell c ON c.cell_id = k.cell_id JOIN cm_board b ON b.board_id = c.board_id"
             " JOIN cm_ne n ON n.ne_id = b.ne_id JOIN cm_site s ON s.site_id = n.site_id")
ALARM_JOINS = " JOIN cm_ne n ON n.ne_id = a.ne_id JOIN cm_site s ON s.site_id = n.site_id"
SCOPE_COLUMN = {"kpi": {"cell": "c.cell_id", "board": "b.board_id", "ne": "n.ne_id", "site": "n.site_id",
                        "city": "s.city_id", "province": "s.province_id"},
                "alarm": {"cell": "a.cell_id", "board": "a.board_id", "ne": "a.ne_id", "site": "n.site_id",
                          "city": "s.city_id", "province": "s.province_id"}}


def _q(values) -> str:
    return ", ".join("'" + str(v).replace("'", "''") + "'" for v in values)


def _scope_where(level: str, ids, kind="kpi") -> str:
    return f"{SCOPE_COLUMN[kind][level]} IN ({_q(ids)})"


def kpi_union(cols, vendors, distinct=False, extra=()) -> str:
    """CTE ``k`` with vendor-neutral column names over every vendor's KPI table."""
    parts = []
    for vendor in vendors:
        prefix = VENDOR_PREFIX[vendor]
        selected = ", ".join(f"{prefix}_{col} AS {col}" for col in cols)
        extra_cols = "".join(f", {name}" for name in extra)
        parts.append(f"SELECT {'DISTINCT ' if distinct else ''}cell_id, period_start{extra_cols}, {selected} FROM kpi_{prefix}")
    return "WITH k AS (\n  " + "\n  UNION ALL\n  ".join(parts) + "\n)"


def rate_expr(kpi: str) -> tuple[str, list[str]]:
    spec = KPI[kpi]
    return f"100.0 * SUM(k.{spec['num']}) / SUM(k.{spec['den']})", [spec["num"], spec["den"]]


# ---- database context -------------------------------------------------------------------------
class _Ctx:
    def __init__(self, db_path):
        self.db_path = str(db_path)
        conn = sqlite3.connect(f"file:{os.path.abspath(db_path)}?mode=ro", uri=True)
        try:
            meta = dict(conn.execute("SELECT key, value FROM x_meta").fetchall())
            self.vendors = meta["vendors"].split(",")
            self.data_start = datetime.strptime(meta["data_start"], TIME_FMT)
            self.days = int(meta["days"])
            self.province_id = conn.execute("SELECT province_id FROM cm_province").fetchone()[0]
            self.cities = conn.execute("SELECT city_id, city_name FROM cm_city ORDER BY city_id").fetchall()
            self.sites = conn.execute("SELECT site_id, city_id, site_name FROM cm_site ORDER BY site_id").fetchall()
            self.nes = conn.execute("SELECT ne_id, site_id, ne_name, ne_type, vendor FROM cm_ne ORDER BY ne_id").fetchall()
            self.cells = conn.execute("SELECT cell_id, board_id, cell_name, vendor, ne_type FROM cm_cell "
                                      "ORDER BY cell_id").fetchall()
            self.incidents = conn.execute(
                "SELECT f.fault_id, f.cell_id, c.cell_name, f.start_time, f.end_time, f.root_cause, f.kpi, s.city_id "
                "FROM faults f JOIN cm_cell c ON c.cell_id = f.cell_id JOIN cm_board b ON b.board_id = c.board_id "
                "JOIN cm_ne n ON n.ne_id = b.ne_id JOIN cm_site s ON s.site_id = n.site_id "
                "WHERE f.kind = 'incident' ORDER BY f.start_time, f.cell_id").fetchall()
            self.dq = conn.execute(
                "SELECT DISTINCT cell_id, kind, start_time FROM faults "
                "WHERE kind IN ('kpi_duplicate', 'kpi_late') ORDER BY 3, 1, 2").fetchall()
            self.codes = {(m, v): c for m, v, c in conn.execute("SELECT meaning, vendor, alarm_code FROM x_alarm_codes")}
            board_to_ne = dict(conn.execute("SELECT board_id, ne_id FROM cm_board").fetchall())
        finally:
            conn.close()
        self._board_to_ne = board_to_ne
        self.day_strs = [(self.data_start + timedelta(days=d)).strftime("%Y-%m-%d") for d in range(self.days)]
        self.city_name = dict(self.cities)
        self.site_name = {s[0]: s[2] for s in self.sites}
        self.ne_by_id = {n[0]: n for n in self.nes}
        self.cell_by_id = {c[0]: c for c in self.cells}

    def eras(self) -> dict[str, list[str]]:
        days = self.days
        if days >= 3:
            train = max(1, round(days * 3 / 7))
            val = max(1, round(days * 2 / 7))
            if train + val >= days:
                val = days - train - 1
            return {"train": self.day_strs[:train], "val": self.day_strs[train:train + val],
                    "test": self.day_strs[train + val:]}
        return {"train": list(self.day_strs), "val": [], "test": []}

    def cells_in_scope(self, level: str, ids) -> set[str]:
        ids = set(ids)
        if level == "cell":
            return ids
        if level == "board":
            return {c[0] for c in self.cells if c[1] in ids}
        if level == "ne":
            ne_ids = ids
        else:
            site_ids = ids if level == "site" else {s[0] for s in self.sites if level == "province" or s[1] in ids}
            ne_ids = {n[0] for n in self.nes if n[1] in site_ids}
        return {c[0] for c in self.cells if self.cell_ne(c[0]) in ne_ids}

    def cell_ne(self, cell_id: str) -> str:
        return self._board_to_ne[self.cell_by_id[cell_id][1]]


def _children_ids(ctx: _Ctx, level: str, ids) -> list[str]:
    """Direct children of the scope at the next hierarchy level. ``meta.expected.children_ids``
    is the list of ids that must *all* appear in the output (the hierarchy check reads it that
    way), so only templates that return one row per child set it."""
    ids = set(ids)
    if level == "province":
        return [c[0] for c in ctx.cities]
    if level == "city":
        return [s[0] for s in ctx.sites if s[1] in ids]
    if level == "site":
        return [n[0] for n in ctx.nes if n[1] in ids]
    return sorted({c[1] for c in ctx.cells if ctx.cell_ne(c[0]) in ids})


# ---- windows -----------------------------------------------------------------------------------
class _Win:
    def __init__(self, start: str, end: str, phrase: str, hours: float, day: str):
        self.start, self.end, self.phrase, self.hours, self.day = start, end, phrase, hours, day


def _day_window(day: str) -> _Win:
    start = datetime.strptime(day, "%Y-%m-%d")
    return _Win(start.strftime(TIME_FMT), (start + timedelta(days=1)).strftime(TIME_FMT), f"{day} 全天", 24, day)


def _hour_window(day: str, h0: int, h1: int) -> _Win:
    start = datetime.strptime(day, "%Y-%m-%d") + timedelta(hours=h0)
    return _Win(start.strftime(TIME_FMT), (start + timedelta(hours=h1 - h0)).strftime(TIME_FMT),
                 f"{day} {h0:02d}:00 至 {h1:02d}:00", h1 - h0, day)


def _sample_window(rng, days_list, hour_only=False) -> _Win:
    day = rng.choice(days_list)
    if not hour_only and rng.random() < 0.6:
        return _day_window(day)
    h0 = rng.choice((0, 6, 8, 9, 13, 18, 20))
    # A per-site table only teaches something when a site has no alarms in the window, so its
    # windows are short; 4-8 hour windows rarely leave a site at zero.
    h1 = min(24, h0 + rng.choice(SITE_TABLE_WINDOW_HOURS if hour_only else (4, 6, 8)))
    if h1 <= h0:
        return _day_window(day)
    return _hour_window(day, h0, h1)


def _kpi_time(w: _Win) -> str:
    return f"k.period_start >= '{w.start}' AND k.period_start < '{w.end}'"


def _alarm_time(w: _Win) -> str:
    return f"a.start_time >= '{w.start}' AND a.start_time < '{w.end}'"


# ---- spec helpers ------------------------------------------------------------------------------
def _spec(question, sql, kind, unit, grain, scope, tags, *, w: _Win, n=None, value_range=None, children=None,
          min_rows=1, extra=None) -> dict:
    return {"question": question, "sql": sql, "kind": kind, "unit": unit, "grain": grain, "scope": scope,
            "tags": tuple(tags), "window": w, "n": n, "range": value_range, "children": children,
            "min_rows": min_rows, "extra": extra or {}}


def _scope_clean(ctx: _Ctx, level: str, ids, w: _Win) -> bool:
    """True when no duplicated counter period falls inside the scope and window. Late rows do not
    matter here: only a ``load_time`` filter (the data-quality template) can see them."""
    cells = ctx.cells_in_scope(level, ids)
    return not any(cell_id in cells and kind == "kpi_duplicate" and w.start <= period < w.end
                   for cell_id, kind, period in ctx.dq)


# ---- templates: each returns a spec whose window is the sampled one ------------------------------
def _t_alarm_count(ctx, rng, p, w):
    cid = p["city"]
    name = ctx.city_name[cid]
    where = [f"s.city_id = '{cid}'", _alarm_time(w)]
    tags = ["scope", "time"]
    codes = []
    if p["variant"] == "sev_critical":
        where.append("a.severity <= 2")
        question = f"{name} {w.phrase} 的紧急和重要告警（severity 为 1 或 2）共有多少条？"
    elif p["variant"] in ctx.vendors:
        where.append(f"a.vendor = '{p['variant']}'")
        question = f"{name} {w.phrase} {p['variant']} 设备产生的告警共有多少条？"
    else:
        codes = [ctx.codes[("cell_outage", v)] for v in ctx.vendors]
        where.append(f"a.alarm_code IN ({_q(codes)})")
        question = f"{name} {w.phrase} 发生的小区退服告警共有多少条？"
        tags.append("terminology")
    sql = f"SELECT COUNT(*) AS alarm_count FROM alarm a{ALARM_JOINS} WHERE " + " AND ".join(where)
    return _spec(question, sql, "count", "条", None, {"level": "city", "ids": [cid]}, tags, w=w,
                 extra={"variant": p["variant"], "codes": codes})


def _t_topn_boards(ctx, rng, p, w):
    level, ids, name, n, sev = p["level"], p["ids"], p["name"], p["n"], p["sev"]
    where = [_scope_where(level, ids, "alarm"), _alarm_time(w), "a.board_id IS NOT NULL"]
    if sev:
        where.append("a.severity <= 2")
    sql = (f"SELECT a.board_id, COUNT(*) AS alarm_count FROM alarm a JOIN cm_board b ON b.board_id = a.board_id"
           f"{ALARM_JOINS} WHERE " + " AND ".join(where)
           + f" GROUP BY a.board_id ORDER BY alarm_count DESC, a.board_id LIMIT {n}")
    sev_text = "严重告警（severity 为 1 或 2）" if sev else "告警"
    question = f"{name} {w.phrase} {sev_text}数量最多的前 {n} 块单板分别是什么？（数量相同时按单板编号升序排列）"
    return _spec(question, sql, "topn", "条", None, {"level": level, "ids": list(ids)}, ["scope", "time"], w=w, n=n,
                 min_rows=n)


def _t_site_table(ctx, rng, p, w):
    """Alarm count per site of a city. The gold starts from ``cm_site`` (LEFT JOIN), so a site
    without alarms in the window is a row with 0; an alarm-driven join silently drops it."""
    cid, sev = p["city"], p["sev"]
    where = [f"a.start_time >= '{w.start}'", f"a.start_time < '{w.end}'"]
    sev_text = ""
    if sev:
        where.append("a.severity <= 2")
        sev_text = "严重（severity 为 1 或 2）"
    sql = ("SELECT s.site_id, s.site_name, COUNT(a.alarm_id) AS alarm_count FROM cm_site s"
           " LEFT JOIN cm_ne n ON n.site_id = s.site_id"
           " LEFT JOIN alarm a ON a.ne_id = n.ne_id AND " + " AND ".join(where) + ""
           f" WHERE s.city_id = '{cid}' GROUP BY s.site_id ORDER BY s.site_id")
    question = (f"{ctx.city_name[cid]} {w.phrase} 各站点分别发生了多少条{sev_text}告警？"
                "请列出每个站点的告警数量，没有告警的站点也要列出，数量记为 0。")
    children = _children_ids(ctx, "city", [cid])
    return _spec(question, sql, "table", "条", None, {"level": "city", "ids": [cid]}, ["scope", "hierarchy", "time"], w=w,
                 children=children, min_rows=len(children), extra={"sev": sev})


def _t_kpi_rate(ctx, rng, p, w):
    level, ids, name, kpi = p["level"], p["ids"], p["name"], p["kpi"]
    expr, cols = rate_expr(kpi)
    sql = (kpi_union(cols, ctx.vendors) + f"\nSELECT {expr} AS {kpi} FROM k{KPI_JOINS} WHERE "
           + " AND ".join([_scope_where(level, ids), _kpi_time(w)]))
    return _spec(f"{name} {w.phrase} 的{KPI[kpi]['zh']}是多少？", sql, "rate", "%", None,
                 {"level": level, "ids": list(ids)}, ["terminology", "kpi_formula", "scope"], w=w,
                 value_range=RANGE_RATE,
                 extra={"kpi": kpi, "cross_vendor": level == "site" and len(ctx.vendors) > 1})


def _t_kpi_series(ctx, rng, p, w):
    level, ids, name, kpi = p["level"], p["ids"], p["name"], p["kpi"]
    if kpi == "dl_gb":
        expr, cols, unit, zh = "SUM(k.dl_gb)", ["dl_gb"], "GB", "每小时的下行流量（GB）"
        value_range = None
    else:
        expr, cols = rate_expr(kpi)
        unit, zh, value_range = "%", f"每小时的{KPI[kpi]['zh']}", RANGE_RATE
    sql = (kpi_union(cols, ctx.vendors) + f"\nSELECT substr(k.period_start, 1, 13) AS hour, {expr} AS {kpi} FROM k"
           f"{KPI_JOINS} WHERE " + " AND ".join([_scope_where(level, ids), _kpi_time(w)]) + " GROUP BY hour ORDER BY hour")
    return _spec(f"{name} {w.phrase} {zh}是多少？请按小时给出时间序列。", sql, "series", unit, "hour",
                 {"level": level, "ids": list(ids)}, ["time", "kpi_formula", "terminology"], w=w,
                 value_range=value_range, min_rows=int(w.hours),
                 extra={"kpi": kpi, "cross_vendor": level == "site" and len(ctx.vendors) > 1})


def _t_province(ctx, rng, p, w):
    metric, flt = p["metric"], p["filter"]
    where = [_kpi_time(w)]
    text = ""
    if flt == "gNB" or flt == "eNB":
        where.append(f"n.ne_type = '{flt}'")
        text = f"{flt} 小区的"
    elif flt in ctx.vendors:
        where.append(f"c.vendor = '{flt}'")
        text = f"{flt} 小区的"
    sql = (kpi_union([metric], ctx.vendors) + f"\nSELECT SUM(k.{metric}) AS total FROM k{KPI_JOINS} WHERE "
           + " AND ".join(where))
    return _spec(f"全省 {w.phrase} {text}{SUM_METRICS[metric]['zh']}总和是多少？", sql, "count", SUM_METRICS[metric]["unit"],
                 None, {"level": "province", "ids": [ctx.province_id]}, ["scope", "hierarchy", "terminology"], w=w,
                 extra={"metric": metric, "filter": flt, "cross_vendor": flt not in ctx.vendors and len(ctx.vendors) > 1})


def _t_dq(ctx, rng, p, w):
    cell_id, variant, kind = p["cell_id"], p["variant"], p["kind"]
    name = ctx.cell_by_id[cell_id][2]
    where = f"c.cell_id = '{cell_id}' AND {_kpi_time(w)}"
    if kind == "kpi_duplicate":
        base = kpi_union(["rrc_estab_succ", "erab_drop"], ctx.vendors, distinct=True)
        if variant == "dup_rate":
            sql = base + f"\nSELECT 100.0 * SUM(k.erab_drop) / SUM(k.rrc_estab_succ) AS drop_rate FROM k{KPI_JOINS} WHERE {where}"
            question = f"小区 {name} {w.phrase} 的掉线率是多少？（性能计数器表有重复上报的记录，请先去重再计算）"
            return _spec(question, sql, "rate", "%", None, {"level": "cell", "ids": [cell_id]}, ["data_quality", "kpi_formula"],
                         w=w, value_range=RANGE_RATE, extra={"variant": variant, "defect": kind, "hinted": True})
        sql = base + f"\nSELECT SUM(k.rrc_estab_succ) AS total FROM k{KPI_JOINS} WHERE {where}"
        hinted = variant == "dup_sum_hinted"
        tail = "（性能计数器表有重复上报的记录，请先去重再汇总）" if hinted else ""
        question = f"小区 {name} {w.phrase} 的 RRC连接建立成功次数总计是多少？{tail}"
        return _spec(question, sql, "count", "次", None, {"level": "cell", "ids": [cell_id]},
                     ["data_quality", "kpi_formula", "terminology"], w=w,
                     extra={"variant": variant, "defect": kind, "hinted": hinted})
    cutoff = f"{w.day} 23:59:59"
    sql = (kpi_union(["rrc_estab_succ"], ctx.vendors, extra=("load_time",)) + f"\nSELECT SUM(k.rrc_estab_succ) AS total FROM k{KPI_JOINS} WHERE {where}"
           f" AND k.load_time <= '{cutoff}'")
    question = (f"小区 {name} {w.phrase} 已入库的 RRC连接建立成功次数总计是多少？"
                f"（只统计 {cutoff} 及之前入库的数据，即 load_time <= '{cutoff}'）")
    return _spec(question, sql, "count", "次", None, {"level": "cell", "ids": [cell_id]}, ["data_quality", "time", "terminology"],
                 w=w, extra={"variant": variant, "defect": kind, "cutoff": cutoff})


def _t_clarify(ctx, rng, p, w):
    variant = p["variant"]
    if variant == "no_time":
        question = f"{ctx.city_name[p['city']]} 的告警总数是多少？"
    elif variant == "no_scope":
        question = f"{w.phrase} 的告警总数是多少？"
    else:
        question = f"站点 {ctx.site_name[p['site']]} 昨天的切换成功率是多少？"
    missing = ["scope"] if variant == "no_scope" else ["time_window"]
    return _spec(question, None, None, None, None, None, ["clarification_needed"], w=w,
                 extra={"abstain": True, "missing": missing, "variant": variant})


def _t_incident(ctx, rng, p, _w=None):
    inc_id, cell_id, _cell_name, start, end, _root_cause, _kpis, city_id = p["incident"]
    variant = p["variant"]
    hours = (datetime.strptime(end, TIME_FMT) - datetime.strptime(start, TIME_FMT)).total_seconds() / 3600
    win = _Win(start, end, f"{start} 至 {end}", hours, start[:10])
    if variant == "ho_delta":
        num, den, zh = "ho_succ", "ho_att", "切换成功率"
        delta = "(100.0 * o.d / o.s) - (100.0 * w.d / w.s)"
        verb = "下降最多"
    else:
        num, den, zh = "erab_drop", "rrc_estab_succ", "掉线率"
        delta = "(100.0 * w.d / w.s) - (100.0 * o.d / o.s)"
        verb = "恶化最严重"
    sql = (kpi_union([num, den], ctx.vendors, distinct=True) + ",\n"
           f"w AS (SELECT cell_id, SUM({num}) AS d, SUM({den}) AS s FROM k WHERE period_start >= '{start}' "
           f"AND period_start < '{end}' GROUP BY cell_id),\n"
           f"o AS (SELECT cell_id, SUM({num}) AS d, SUM({den}) AS s FROM k WHERE period_start < '{start}' "
           f"OR period_start >= '{end}' GROUP BY cell_id)\n"
           "SELECT w.cell_id, 100.0 * w.d / w.s AS rate_in, 100.0 * o.d / o.s AS rate_out, " + delta + " AS delta\n"
           "FROM w JOIN o ON o.cell_id = w.cell_id JOIN cm_cell c ON c.cell_id = w.cell_id"
           " JOIN cm_board b ON b.board_id = c.board_id JOIN cm_ne n ON n.ne_id = b.ne_id"
           f" JOIN cm_site s ON s.site_id = n.site_id\nWHERE s.city_id = '{city_id}' ORDER BY delta DESC, w.cell_id LIMIT 1")
    question = (f"{ctx.city_name[city_id]} 在 {start} 至 {end} 期间，哪个小区的{zh}{verb}？"
                "（以该小区窗口内与窗口外的差值衡量，取绝对差值最大的小区）")
    return _spec(question, sql, "topn", "%", None, {"level": "city", "ids": [city_id]},
                 ["time", "kpi_formula", "terminology", "scope"], w=win, n=1,
                 extra={"variant": variant, "incident": list(p["incident"]),
                        "cross_vendor": len(ctx.vendors) > 1})


def _t_ticket_count(ctx, rng, p, w):
    cid, variant = p["city"], p["variant"]
    where = [f"s.city_id = '{cid}'", f"t.created_time >= '{w.start}'", f"t.created_time < '{w.end}'"]
    tail = ""
    if variant == "open":
        where.append("t.status = 'open'")
        tail = "（只算截至数据截止仍未关闭的工单，即 status = 'open'）"
    elif variant == "closed":
        where.append("t.status = 'closed'")
        tail = "（只算已关闭的工单，即 status = 'closed'）"
    sql = ("SELECT COUNT(*) AS ticket_count FROM ticket t JOIN cm_ne n ON n.ne_id = t.ne_id "
           "JOIN cm_site s ON s.site_id = n.site_id WHERE " + " AND ".join(where))
    return _spec(f"{ctx.city_name[cid]} {w.phrase} 创建的工单共有多少张？{tail}", sql, "count", "张", None,
                 {"level": "city", "ids": [cid]}, ["scope", "time"], w=w)


TEMPLATE_FUNCS = {
    "alarm_count_city": _t_alarm_count, "topn_boards": _t_topn_boards, "kpi_rate": _t_kpi_rate,
    "kpi_series_hour": _t_kpi_series, "province_aggregate": _t_province, "kpi_data_quality": _t_dq,
    "clarify": _t_clarify, "incident_worst_cell": _t_incident, "ticket_count_city": _t_ticket_count,
    "site_alarm_table": _t_site_table,
}
# Templates whose gold assumes clean counters: a window containing a duplicated period is resampled.
SCOPE_CLEAN_TEMPLATES = ("kpi_rate", "kpi_series_hour", "province_aggregate")
# Templates whose window is dictated by the object (batch day, incident window): one instance per cluster.
FIXED_WINDOW_TEMPLATES = ("kpi_data_quality", "incident_worst_cell")
ATTEMPTS = 12


# ---- cluster enumeration: (cluster key, params, era day or None) --------------------------------
def _clusters(ctx: _Ctx) -> dict[str, list[tuple]]:
    both = len(ctx.vendors) > 1
    out = {}
    out["alarm_count_city"] = [(f"{cid}/{v}", {"city": cid, "variant": v}, None)
                               for cid, _ in ctx.cities for v in ("all", "sev_critical", "cell_outage", *ctx.vendors)]
    clusters = [(f"{cid}/top{n}{'_sev2' if sev else ''}",
                 {"level": "city", "ids": [cid], "name": ctx.city_name[cid], "n": n, "sev": sev}, None)
                for cid, _ in ctx.cities for n, sev in ((3, False), (5, False), (3, True))]
    clusters += [(f"{sid}/top3", {"level": "site", "ids": [sid], "name": ctx.site_name[sid], "n": 3, "sev": False}, None)
                 for sid, _, _ in ctx.sites]
    out["topn_boards"] = clusters
    clusters = [(f"{sid}/{kpi}", {"level": "site", "ids": [sid], "name": ctx.site_name[sid], "kpi": kpi}, None)
                for sid, _, _ in ctx.sites for kpi in KPI]
    clusters += [(f"{ne[0]}/{kpi}", {"level": "ne", "ids": [ne[0]], "name": f"网元 {ne[2]}", "kpi": kpi}, None)
                 for ne in ctx.nes if ne[3] in ("gNB", "eNB")
                 for kpi in (("drop_rate", "ho_succ_rate") if ne[4] == ctx.vendors[0] else ("drop_rate", "estab_succ_rate"))]
    out["kpi_rate"] = clusters
    out["kpi_series_hour"] = [(f"{sid}/{kpi}", {"level": "site", "ids": [sid], "name": ctx.site_name[sid], "kpi": kpi}, None)
                              for sid, _, _ in ctx.sites for kpi in ("ho_succ_rate", "drop_rate", "dl_gb")]
    out["province_aggregate"] = [(f"{metric}/{flt}", {"metric": metric, "filter": flt}, None)
                                 for metric in SUM_METRICS for flt in ("all", "gNB", "eNB", *(ctx.vendors if both else ()))]
    dq = []
    seen = set()
    for cell_id, kind, period in ctx.dq:
        day = period[:10]
        if (cell_id, kind, day) in seen:
            continue  # one cluster per cell-day batch, however many defective periods it has
        seen.add((cell_id, kind, day))
        variants = ("dup_sum_hinted", "dup_sum", "dup_rate") if kind == "kpi_duplicate" else ("late_sum",)
        dq += [(f"{cell_id}/{day}/{v}", {"cell_id": cell_id, "kind": kind, "variant": v, "day": day}, day) for v in variants]
    out["kpi_data_quality"] = dq
    out["clarify"] = ([(f"{cid}/no_time", {"variant": "no_time", "city": cid}, None) for cid, _ in ctx.cities]
                      + [(f"{cid}/no_scope", {"variant": "no_scope", "city": cid}, None) for cid, _ in ctx.cities]
                      + [(f"{sid}/relative_time", {"variant": "relative_time", "site": sid}, None) for sid, _, _ in ctx.sites])
    inc = []
    for row in ctx.incidents:
        inc.append((f"{row[0]}/drop_delta", {"incident": row, "variant": "drop_delta"}, row[3][:10]))
        if "ho_succ_rate" in (row[6] or ""):
            inc.append((f"{row[0]}/ho_delta", {"incident": row, "variant": "ho_delta"}, row[3][:10]))
    out["incident_worst_cell"] = inc
    out["ticket_count_city"] = [(f"{cid}/{v}", {"city": cid, "variant": v}, None) for cid, _ in ctx.cities
                                for v in ("all", "open", "closed")]
    out["site_alarm_table"] = [(f"{cid}/{v}", {"city": cid, "sev": sev}, None) for cid, _ in ctx.cities
                               for v, sev in (("all", False), ("sev2", True))]
    return out


def _deal(clusters: list[tuple], rng, eras: dict[str, list[str]]) -> list[tuple[str, tuple]]:
    """Assign every cluster to exactly one split. Era-bound clusters (data-quality batches,
    incidents) follow their day into the matching era; the others are dealt round-robin.
    Index 0 of the cycle is regression, so every template with at least one free cluster keeps
    one regression cluster."""
    clusters = list(clusters)
    rng.shuffle(clusters)
    era_of = {day: split for split in ("train", "val", "test") for day in eras[split]}
    counts = {s: 0 for s in SPLITS}
    dealt = []
    for i, cluster in enumerate(clusters):
        day = cluster[2]
        if day is None:
            split = DEAL_CYCLE[i % len(DEAL_CYCLE)]
        else:
            split = era_of.get(day, "train")
            if split == "train" and i % 4 == 1:
                split = "regression"
        if counts[split] >= CAPS[split]:
            continue
        counts[split] += 1
        dealt.append((split, cluster))
    if counts["regression"] == 0:
        for j in range(len(dealt) - 1, -1, -1):
            if dealt[j][0] == "train":
                dealt[j] = ("regression", dealt[j][1])  # every template keeps one regression cluster
                break
    return dealt


# ---- checks that depend on the executed gold ----------------------------------------------------
def _dq_trap_holds(ctx: _Ctx, spec: dict, db: ReadOnlyDB) -> bool:
    """The naive (no dedup / no load_time filter) query must give a different answer."""
    sql = spec["sql"]
    if spec["extra"]["defect"] == "kpi_duplicate":
        naive = sql.replace("SELECT DISTINCT ", "SELECT ")
    else:
        naive = sql.replace(f" AND k.load_time <= '{spec['extra']['cutoff']}'", "")
    try:
        naive_value = db.execute(naive)["rows"][0][0]
    except (QueryError, IndexError):
        return False
    return naive_value != spec["result"][0][0]


def _incident_gold_ok(ctx: _Ctx, spec: dict) -> bool:
    """Gold must point at the injected incident cell; no other incident of that city may overlap."""
    rows = spec["result"]
    incident = spec["extra"]["incident"]
    if not rows or rows[0][0] != incident[1]:
        return False
    start, end = spec["window"].start, spec["window"].end
    for other in ctx.incidents:
        if other[0] != incident[0] and other[7] == incident[7] and other[3] < end and other[4] > start:
            return False
    return True


def _single_vendor_sqls(sql: str) -> list[str]:
    """One variant of a gold per vendor: the ``k`` CTE keeps only that vendor's branch.
    Empty when the statement has no multi-branch ``k`` CTE."""
    head, sep, body = sql.partition("WITH k AS (\n")
    inner, close, tail = body.partition("\n)")
    if not sep or not close:
        return []
    branches = inner.split("\n  UNION ALL\n  ")
    if len(branches) < 2:
        return []
    return [head + sep + branch + close + tail for branch in branches]


def _cross_vendor_trap_holds(spec: dict, db: ReadOnlyDB) -> bool:
    """True when at least one single-vendor variant of the gold (the ``k`` CTE reduced to
    one vendor's table) gives a different answer, i.e. forgetting a vendor *can* change the
    result. Only then is the task flagged ``cross_vendor``."""
    variants = _single_vendor_sqls(spec["sql"])
    if len(variants) < 2:
        return False
    try:
        results = [db.execute(variant)["rows"] for variant in variants]
    except QueryError:
        return False
    return any(rows != spec["result"] for rows in results)


_STAMP = re.compile(r"'(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})'")


def _shifted_sqls(sql: str, hours: int) -> list[str]:
    """``sql`` with every timestamp literal moved by ``hours`` (one string per literal found, in a
    single variant); ``[]`` when the statement has no timestamp literal."""
    def move(match):
        moment = datetime.strptime(match.group(1), TIME_FMT) + timedelta(hours=hours)
        return "'" + moment.strftime(TIME_FMT) + "'"
    return [_STAMP.sub(move, sql)] if _STAMP.search(sql) else []


def _time_trap_holds(spec: dict, db: ReadOnlyDB) -> bool:
    """True when the gold over a window moved one hour earlier or later gives a different
    *answer*, i.e. getting the window wrong can change the result. Only then is the task tagged
    ``time``. What counts as the answer follows the evaluator: the value for count / rate / topn
    (the ordered ids), the rows for series and table."""
    for hours in (-1, 1):
        for variant in _shifted_sqls(spec["sql"], hours):
            try:
                rows = [[_to_int(v) for v in row] for row in db.execute(variant)["rows"]]
            except QueryError:
                return False
            if _derive_value(spec["kind"], rows) != _derive_value(spec["kind"], spec["result"]):
                return True
            if spec["kind"] in ("series", "table") and rows != spec["result"]:
                return True
    return False


def _site_table_ok(ctx: _Ctx, spec: dict) -> bool:
    """One row per site of the city, and at least one site with zero alarms (the row an
    alarm-driven join would drop)."""
    rows = spec["result"]
    return [row[0] for row in rows] == spec["children"] and any(row[-1] == 0 for row in rows)


def _to_int(value):
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _derive_value(kind, rows):
    if kind in ("count", "rate"):
        return rows[0][0] if rows and rows[0] else None
    if kind == "topn":
        return [row[0] for row in rows]
    return None


def build_tasks(db_path, seed=0) -> list[Task]:
    """Build every task for a generated database. Deterministic for (db, seed)."""
    ctx = _Ctx(db_path)
    rng = random.Random(seed)
    eras = ctx.eras()
    all_days = list(ctx.day_strs)
    tasks: list[Task] = []
    seen_questions: set[str] = set()
    with ReadOnlyDB(db_path, timeout_s=30.0, max_rows=10000) as db:
        for template in TEMPLATES:
            func = TEMPLATE_FUNCS[template]
            for split, (cluster_key, params, _day) in _deal(_clusters(ctx)[template], rng, eras):
                days_list = all_days if split == "regression" else eras[split]
                if template == "incident_worst_cell":
                    days_list = all_days
                if not days_list:
                    continue
                window_matters = template != "clarify" or params["variant"] == "no_scope"
                instances = 1 if template in FIXED_WINDOW_TEMPLATES or not window_matters \
                    else rng.choice(INSTANCES_PER_CLUSTER)
                for i in range(instances):
                    spec = None
                    for _attempt in range(ATTEMPTS):
                        w = _sample_window(rng, days_list, hour_only=template == "site_alarm_table")
                        if template == "kpi_data_quality":
                            w = _day_window(params["day"])
                        candidate = func(ctx, rng, params, w)
                        if candidate["question"] in seen_questions:
                            continue  # the same wording must not appear in two splits
                        if template in SCOPE_CLEAN_TEMPLATES and not _scope_clean(
                                ctx, candidate["scope"]["level"], candidate["scope"]["ids"], candidate["window"]):
                            continue
                        if candidate["sql"] is not None:
                            try:
                                result = db.execute(candidate["sql"])
                            except QueryError as exc:
                                raise ContractError("gold SQL failed for " + cluster_key + ": " + str(exc)) from None
                            if not result["rows"]:
                                break
                            candidate["result"] = [[_to_int(v) for v in row] for row in result["rows"]]
                            candidate["columns"] = result["columns"]
                            if candidate["kind"] in ("topn", "series", "table"):
                                candidate["min_rows"] = len(candidate["result"])
                            span = candidate["range"]
                            if span and any(isinstance(v, (int, float)) and not span[0] <= v <= span[1]
                                            for row in candidate["result"] for v in row):
                                continue  # a null counter can push a summed rate past 100%: not a valid gold
                            if candidate["kind"] == "count" and candidate["result"][0][0] < MIN_COUNT:
                                continue  # 0, 1 or 2 cannot tell a right window / scope from a wrong one
                            if candidate["extra"].get("cross_vendor"):
                                candidate["extra"]["cross_vendor"] = _cross_vendor_trap_holds(candidate, db)
                            if "time" in candidate["tags"]:
                                candidate["extra"]["time_sensitive"] = _time_trap_holds(candidate, db)
                                if not candidate["extra"]["time_sensitive"]:
                                    candidate["tags"] = tuple(tag for tag in candidate["tags"] if tag != "time")
                        if template == "kpi_data_quality" and not _dq_trap_holds(ctx, candidate, db):
                            break
                        if template == "incident_worst_cell" and not _incident_gold_ok(ctx, candidate):
                            break
                        if template == "site_alarm_table" and not _site_table_ok(ctx, candidate):
                            continue  # keep sampling until a site without alarms makes the trap real
                        spec = candidate
                        break
                    if spec is not None:
                        seen_questions.add(spec["question"])
                        tasks.append(_make_task(template, split, cluster_key, i, spec))
    return tasks


def _make_task(template: str, split: str, cluster_key: str, index: int, spec: dict) -> Task:
    w = spec["window"]
    if spec["sql"] is None:
        gold = {"sql": None, "result": [], "value": None, "columns": []}
    else:
        gold = {"sql": spec["sql"], "result": spec["result"], "columns": spec["columns"],
                "value": _derive_value(spec["kind"], spec["result"])}
    expected = {"time_window": None if spec["extra"].get("abstain") else {"start": w.start, "end": w.end},
                "grain": spec["grain"], "scope": spec["scope"], "kind": spec["kind"], "unit": spec["unit"],
                "range": spec["range"], "children_ids": spec["children"], "min_rows": spec["min_rows"]}
    if spec.get("n"):
        expected["n"] = spec["n"]
    reserved = set(expected)
    clash = sorted(reserved & set(spec["extra"]))
    if clash:
        raise ContractError("template extra keys collide with expected keys: " + ", ".join(clash))
    expected.update({key: value for key, value in spec["extra"].items() if key != "time_sensitive"})
    if "incident" in expected:
        expected["incident"] = {"incident_id": expected["incident"][0], "cell_id": expected["incident"][1],
                                "root_cause": expected["incident"][5]}
    tags = tuple(sorted(set(spec["tags"])))
    slug = cluster_key.replace("/", "-").replace(" ", "_")
    meta = {"template": template, "cluster": f"{template}/{cluster_key}", "expected": expected,
            "cross_vendor": bool(spec["extra"].get("cross_vendor", False)), "domain": "telecom_nlq"}
    if "time_sensitive" in spec["extra"]:  # whether the ``time`` tag survived its build-time check
        meta["time_sensitive"] = bool(spec["extra"]["time_sensitive"])
    return Task(f"tnlq-{template}-{slug}-{index}", split,
                {"question": spec["question"], "domain": "telecom_nlq", "language": "zh"}, gold, tags, meta)


def split_summary(tasks: list[Task]) -> dict:
    """``counts`` per split, plus ``templates`` / ``tags`` / ``kinds`` as {split: {name: n}}.
    A clarification task is counted under the kind ``clarify``."""
    sections = {"templates": defaultdict(dict), "tags": defaultdict(dict), "kinds": defaultdict(dict)}
    counts = {split: 0 for split in SPLITS}
    for task in tasks:
        counts[task.split] += 1
        expected = task.meta.get("expected", {})
        features = {"templates": [task.meta["template"]], "tags": list(task.tags),
                    "kinds": ["clarify" if expected.get("abstain") else expected.get("kind")]}
        for section, names in features.items():
            bucket = sections[section][task.split]
            for name in names:
                bucket[name] = bucket.get(name, 0) + 1
    return {"counts": counts, **{section: dict(by_split) for section, by_split in sections.items()}}

