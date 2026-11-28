#!/usr/bin/env python3
"""Deterministic synthetic telecom O&M data generator (configuration, alarms, KPI, tickets).

Scope: one SQLite file per seed with a province -> city -> site -> NE -> board -> cell
hierarchy, vendor-specific alarm-code namespaces and KPI column names, 15-minute KPI
series with injected data-quality defects (nulls, duplicates, late rows) and injected
incidents (alarm burst + KPI degradation) whose ground truth lives in a hidden table.

Limitations: values are drawn from simple parametric distributions, not from real
networks. There is no timezone model (all timestamps are naive "YYYY-MM-DD HH:MM:SS").
Only SQLite is targeted. Hidden tables (``faults``, ``x_*``) are ground truth for the
question generator and evaluator; the agent's read-only connection refuses to read them.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import math
from pathlib import Path
import random
import sqlite3

from rsi_harness.core.errors import ContractError
from rsi_harness.core.io import digest_file

TIME_FMT = "%Y-%m-%d %H:%M:%S"
PERIODS_PER_DAY = 96
PERIOD_S = 900
VENDORS = ("vendorA", "vendorB")
VENDOR_PREFIX = {"vendorA": "a", "vendorB": "b"}
COUNTERS = ("rrc_estab_att", "rrc_estab_succ", "ho_att", "ho_succ", "erab_drop", "dl_gb", "ul_gb",
            "prb_dl_util", "max_users")
INT_COUNTERS = ("rrc_estab_att", "rrc_estab_succ", "ho_att", "ho_succ", "erab_drop", "max_users")

# Same meaning, different vendor code namespaces: the terminology difficulty the agent's
# knowledge has to bridge. ``level`` says which object the alarm is raised on.
ALARM_CATALOG = (
    {"meaning": "cell_outage", "zh": "小区退服", "severity": 1, "level": "cell",
     "codes": {"vendorA": "7712", "vendorB": "NR_ALARM_0x2A"}},
    {"meaning": "erab_drop_high", "zh": "ERAB掉线率过高", "severity": 3, "level": "cell",
     "codes": {"vendorA": "7466", "vendorB": "ERAB_DROP_0x1F"}},
    {"meaning": "neighbor_relation_fail", "zh": "邻区关系异常", "severity": 3, "level": "cell",
     "codes": {"vendorA": "6531", "vendorB": "HO_NR_FAIL"}},
    {"meaning": "rf_unit_fault", "zh": "射频单元故障", "severity": 2, "level": "cell",
     "codes": {"vendorA": "4102", "vendorB": "RU_ALARM_0x07"}},
    {"meaning": "board_fault", "zh": "单板故障", "severity": 2, "level": "board",
     "codes": {"vendorA": "2210", "vendorB": "BOARD_COMM_LOSS"}},
    {"meaning": "temperature_high", "zh": "单板温度过高", "severity": 3, "level": "board",
     "codes": {"vendorA": "1180", "vendorB": "TEMP_HIGH"}},
    {"meaning": "optical_power_low", "zh": "光功率异常", "severity": 3, "level": "board",
     "codes": {"vendorA": "3351", "vendorB": "OLT_0x11"}},
    {"meaning": "link_down", "zh": "链路中断", "severity": 1, "level": "board",
     "codes": {"vendorA": "5903", "vendorB": "OTN_LOS"}},
)
CELL_MEANINGS = ("cell_outage", "erab_drop_high", "neighbor_relation_fail", "rf_unit_fault")
BOARD_MEANINGS_RADIO = ("board_fault", "temperature_high", "rf_unit_fault")
BOARD_MEANINGS_OPTICAL = ("board_fault", "optical_power_low", "link_down")
ROOT_CAUSES = ("hardware_degradation", "neighbor_param_error", "interference")
INCIDENT_EFFECT = {
    "hardware_degradation": {"meaning": "rf_unit_fault", "p_drop_mult": (6.0, 12.0), "p_ho": None, "prb_mult": 1.0},
    "neighbor_param_error": {"meaning": "neighbor_relation_fail", "p_drop_mult": (3.0, 5.0), "p_ho": (0.55, 0.78),
                             "prb_mult": 1.0},
    "interference": {"meaning": "erab_drop_high", "p_drop_mult": (6.0, 12.0), "p_ho": None, "prb_mult": 1.3},
}
# Known, low data-quality injection rates (per 15-minute row).
NULL_RATE = 0.005
# Defects are concentrated in per-cell-day "batches" (like one bad file load); within a
# batch 1-2 of the 96 rows are defective, i.e. about 1-2 % of the batch's rows.
DUP_RATE_WITHIN_BATCH = 0.01
LATE_RATE_WITHIN_BATCH = 0.01
INCIDENT_CELLS_PER_DAY = 0.04
DUP_BATCHES_PER_DAY = 0.03
LATE_BATCHES_PER_DAY = 0.015
# Background alarms per cell-day: Binomial(trials, p). Chosen so that a city-level count over a
# window is usually >= 10 and a "top N boards" question has more than N candidates; with the
# earlier ~0.7 per cell-day, a wrong window often had the same count as the right one.
CELL_ALARMS_PER_DAY = (12, 0.3)
BOARD_ALARM_DAYS_PER_NE_DAY = 0.25

HIDDEN_PREFIXES = ("faults", "x_")


def kpi_table(vendor: str) -> str:
    return "kpi_" + VENDOR_PREFIX[vendor]


def _counter_cols(vendor: str) -> list[str]:
    prefix = VENDOR_PREFIX[vendor]
    return [prefix + "_" + name for name in COUNTERS]


def schema_ddl(vendors=VENDORS) -> dict[str, str]:
    """CREATE statements by table name (public and hidden)."""
    ddl = {
        "cm_province": "CREATE TABLE cm_province (province_id TEXT PRIMARY KEY, province_name TEXT NOT NULL)",
        "cm_city": ("CREATE TABLE cm_city (city_id TEXT PRIMARY KEY, province_id TEXT NOT NULL, "
                    "city_name TEXT NOT NULL)"),
        "cm_site": ("CREATE TABLE cm_site (site_id TEXT PRIMARY KEY, city_id TEXT NOT NULL, "
                    "site_name TEXT NOT NULL)"),
        "cm_ne": ("CREATE TABLE cm_ne (ne_id TEXT PRIMARY KEY, site_id TEXT NOT NULL, ne_name TEXT NOT NULL, "
                  "ne_type TEXT NOT NULL, vendor TEXT NOT NULL)"),
        "cm_board": ("CREATE TABLE cm_board (board_id TEXT PRIMARY KEY, ne_id TEXT NOT NULL, "
                     "board_type TEXT NOT NULL, slot_no INTEGER NOT NULL)"),
        "cm_cell": ("CREATE TABLE cm_cell (cell_id TEXT PRIMARY KEY, board_id TEXT NOT NULL, cell_name TEXT NOT NULL, "
                    "vendor TEXT NOT NULL, ne_type TEXT NOT NULL, pci INTEGER NOT NULL, earfcn INTEGER, "
                    "nrarfcn INTEGER, tac INTEGER NOT NULL)"),
        "alarm": ("CREATE TABLE alarm (alarm_id TEXT PRIMARY KEY, ne_id TEXT NOT NULL, board_id TEXT, cell_id TEXT, "
                  "alarm_code TEXT NOT NULL, severity INTEGER NOT NULL, vendor TEXT NOT NULL, start_time TEXT NOT NULL, "
                  "clear_time TEXT)"),
        "ticket": ("CREATE TABLE ticket (ticket_id TEXT PRIMARY KEY, alarm_id TEXT NOT NULL, ne_id TEXT NOT NULL, "
                   "created_time TEXT NOT NULL, closed_time TEXT, status TEXT NOT NULL, ticket_type TEXT NOT NULL, "
                   "title TEXT NOT NULL)"),
        "faults": ("CREATE TABLE faults (fault_id TEXT PRIMARY KEY, kind TEXT NOT NULL, root_cause TEXT, cell_id TEXT, "
                   "ne_id TEXT, board_id TEXT, vendor TEXT, start_time TEXT NOT NULL, end_time TEXT, kpi TEXT, "
                   "detail TEXT)"),
        "x_alarm_codes": ("CREATE TABLE x_alarm_codes (meaning TEXT NOT NULL, vendor TEXT NOT NULL, "
                          "alarm_code TEXT NOT NULL, name_zh TEXT NOT NULL, default_severity INTEGER NOT NULL, "
                          "level TEXT NOT NULL)"),
        "x_meta": "CREATE TABLE x_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    }
    for vendor in vendors:
        cols = ", ".join(f"{c} {'INTEGER' if c.split('_', 1)[1] in INT_COUNTERS else 'REAL'}"
                         for c in _counter_cols(vendor))
        ddl[kpi_table(vendor)] = (f"CREATE TABLE {kpi_table(vendor)} (cell_id TEXT NOT NULL, "
                                  f"period_start TEXT NOT NULL, load_time TEXT NOT NULL, {cols})")
    return ddl


def public_tables(vendors=VENDORS) -> list[str]:
    return [name for name in schema_ddl(vendors) if not name.startswith(HIDDEN_PREFIXES)]


def _diurnal(period_index: int) -> float:
    t = period_index / PERIODS_PER_DAY
    return 0.2 + 0.8 * (0.5 + 0.5 * math.cos(2 * math.pi * (t - 0.58)))


def _clamp(value, low, high):
    return max(low, min(high, value))


def generate(out_dir, seed=0, start="2026-10-01", days=7, cities=3, sites_per_city=4, cells_per_site=6,
             vendors=VENDORS) -> dict:
    """Write ``out_dir/telecom.sqlite`` deterministically from ``seed`` and return its identity and counts."""
    vendors = tuple(vendors)
    if not vendors or not set(vendors) <= set(VENDORS):
        raise ContractError("vendors must be a non-empty subset of " + ", ".join(VENDORS))
    for name, value in (("days", days), ("cities", cities), ("sites_per_city", sites_per_city)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ContractError(name + " must be a positive integer")
    if isinstance(cells_per_site, bool) or not isinstance(cells_per_site, int) or cells_per_site < 2:
        raise ContractError("cells_per_site must be an integer >= 2")
    try:
        start_dt = datetime.strptime(start, "%Y-%m-%d")
    except ValueError as exc:
        raise ContractError("start must be YYYY-MM-DD") from exc
    rng = random.Random(seed)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    db_path = out_dir / "telecom.sqlite"

    # ---- hierarchy -------------------------------------------------------------------------
    province = {"province_id": "P01", "province_name": "示例省"}
    city_rows, site_rows, ne_rows, board_rows, cell_rows = [], [], [], [], []
    site_index, ne_index, board_index, cell_index = 0, 0, 0, 0
    for ci in range(cities):
        city_id = f"CT{ci + 1:02d}"
        city_rows.append((city_id, province["province_id"], f"城市{ci + 1}"))
        for si in range(sites_per_city):
            site_id, site_name = f"ST{site_index:03d}", f"站点{site_index:03d}"
            site_index += 1
            site_rows.append((site_id, city_id, site_name))
            gnb_vendor = vendors[site_index % len(vendors)]
            enb_vendor = vendors[(site_index + 1) % len(vendors)]
            olt_vendor = vendors[(site_index + 1) % len(vendors)]
            nes = [("gNB", gnb_vendor, (("BASEBAND", 1), ("RU", 2))),
                   ("eNB", enb_vendor, (("BASEBAND", 1),)),
                   ("OLT", olt_vendor, (("PON", 1), ("UPLINK", 2)))]
            if si == 0:
                nes.append(("OTN", vendors[site_index % len(vendors)], (("LINE", 1), ("CONTROL", 2))))
            gnb_cells = max(1, cells_per_site * 2 // 3)
            enb_cells = max(1, cells_per_site - gnb_cells)
            cell_plan = {"gNB": gnb_cells, "eNB": enb_cells}
            for ne_type, vendor, board_types in nes:
                ne_id, ne_name = f"NE{ne_index:04d}", f"{site_name}-{ne_type}"
                ne_index += 1
                ne_rows.append((ne_id, site_id, ne_name, ne_type, vendor))
                boards = []
                for board_type, slot in board_types:
                    board_id = f"BD{board_index:05d}"
                    board_index += 1
                    board_rows.append((board_id, ne_id, board_type, slot))
                    boards.append(board_id)
                for k in range(cell_plan.get(ne_type, 0)):
                    cell_id = f"CL{cell_index:06d}"
                    cell_index += 1
                    earfcn = rng.randint(100, 9659) if ne_type == "eNB" else None
                    nrarfcn = rng.randint(150000, 650000) if ne_type == "gNB" else None
                    cell_rows.append((cell_id, boards[k % len(boards)], f"{ne_name}-C{k + 1}", vendor, ne_type,
                                      rng.randint(0, 1003), earfcn, nrarfcn, rng.randint(10000, 99999)))
    cells = [{"cell_id": r[0], "board_id": r[1], "cell_name": r[2], "vendor": r[3], "ne_type": r[4]}
             for r in cell_rows]
    cell_to_board = {c["cell_id"]: c["board_id"] for c in cells}
    board_to_ne = {r[0]: r[1] for r in board_rows}
    ne_to_site = {r[0]: r[1] for r in ne_rows}
    ne_to_vendor = {r[0]: r[4] for r in ne_rows}
    site_to_city = {r[0]: r[1] for r in site_rows}
    cell_ids = [c["cell_id"] for c in cells]

    data_start = start_dt
    data_end = data_start + timedelta(days=days)
    day_strs = [(data_start + timedelta(days=d)).strftime("%Y-%m-%d") for d in range(days)]

    # ---- incidents and data-quality batches --------------------------------------------------
    incidents, dq_batches = [], []
    per_day = max(1, round(len(cells) * INCIDENT_CELLS_PER_DAY))
    dup_per_day = max(1, round(len(cells) * DUP_BATCHES_PER_DAY))
    late_per_day = max(1, round(len(cells) * LATE_BATCHES_PER_DAY))
    for d, day in enumerate(day_strs):
        chosen = rng.sample(cell_ids, min(len(cell_ids), per_day))
        for k, cell_id in enumerate(chosen):
            length = rng.choice((8, 12, 16, 20, 24))
            start_q = rng.randint(0, PERIODS_PER_DAY - length)
            ws = data_start + timedelta(days=d, minutes=start_q * 15)
            we = ws + timedelta(minutes=length * 15)
            root_cause = rng.choices(ROOT_CAUSES, weights=(0.4, 0.3, 0.3))[0]
            effect = INCIDENT_EFFECT[root_cause]
            incidents.append({
                "incident_id": f"INC{d:02d}{k:02d}", "cell_id": cell_id, "board_id": None, "vendor": None,
                "start_time": ws.strftime(TIME_FMT), "end_time": we.strftime(TIME_FMT), "day": day,
                "root_cause": root_cause, "meaning": effect["meaning"],
                "p_drop_mult": rng.uniform(*effect["p_drop_mult"]),
                "p_ho": rng.uniform(*effect["p_ho"]) if effect["p_ho"] else None,
                "prb_mult": effect["prb_mult"],
            })
        rest = [c for c in cell_ids if c not in set(chosen)]
        rng.shuffle(rest)
        cursor = 0
        for kind, count in (("kpi_duplicate", dup_per_day), ("kpi_late", late_per_day)):
            for _ in range(min(count, len(rest) - cursor)):
                dq_batches.append({"cell_id": rest[cursor], "day": day, "kind": kind})
                cursor += 1
    incident_by_cell_day = {(i["cell_id"], i["day"]): i for i in incidents}
    dq_by_cell_day = {(b["cell_id"], b["day"]): b["kind"] for b in dq_batches}

    # ---- KPI series ---------------------------------------------------------------------------
    kpi_rows = {v: [] for v in vendors}
    fault_rows = []
    fault_counter = 0

    def add_fault(kind, cell_id, start, end, kpi=None, detail=None, root_cause=None, vendor=None):
        nonlocal fault_counter
        fault_counter += 1
        board = cell_to_board[cell_id]
        ne_id = board_to_ne[board]
        fault_rows.append((f"F{fault_counter:06d}", kind, root_cause, cell_id, ne_id, board,
                           vendor or ne_to_vendor[ne_id], start, end, kpi, detail))

    for ci, cell in enumerate(cells):
        crng = random.Random(seed * 1000003 + ci)
        att_peak = crng.uniform(150, 900)
        estab = crng.uniform(0.985, 0.998)
        p_drop = crng.uniform(0.002, 0.006)
        ho_ratio = crng.uniform(0.2, 0.4)
        p_ho = crng.uniform(0.965, 0.992)
        users_peak = crng.uniform(60, 420)
        gb_per_user = crng.uniform(0.001, 0.003)
        ul_ratio = crng.uniform(0.1, 0.3)
        prb_base = crng.uniform(25, 75)
        for d, day in enumerate(day_strs):
            incident = incident_by_cell_day.get((cell["cell_id"], day))
            dq_kind = dq_by_cell_day.get((cell["cell_id"], day))
            # A data-quality batch always contains at least one defective row, otherwise the
            # batch would be invisible to the question generator.
            dup_rows = late_rows = frozenset()
            if dq_kind == "kpi_duplicate":
                dup_rows = frozenset(crng.sample(range(PERIODS_PER_DAY), 1 + (crng.random() < 0.3)))
            elif dq_kind == "kpi_late":
                late_rows = frozenset(crng.sample(range(PERIODS_PER_DAY), 1 + (crng.random() < 0.3)))
            for q in range(PERIODS_PER_DAY):
                period_start = data_start + timedelta(days=d, minutes=q * 15)
                period_end = period_start + timedelta(minutes=15)
                in_incident = incident is not None and incident["start_time"] <= period_start.strftime(TIME_FMT) < incident["end_time"]
                load = _diurnal(q) * math.exp(crng.gauss(0, 0.08))
                att = max(1, int(att_peak * load))
                succ = crng.binomialvariate(att, estab)
                drop = crng.binomialvariate(succ, p_drop * (incident["p_drop_mult"] if in_incident else 1.0))
                ho_att = max(0, int(att * ho_ratio * math.exp(crng.gauss(0, 0.1))))
                ho_succ = crng.binomialvariate(ho_att, incident["p_ho"] if in_incident and incident["p_ho"] else p_ho)
                users = max(0, int(users_peak * load))
                dl_gb = round(users * gb_per_user * math.exp(crng.gauss(0, 0.1)), 3)
                ul_gb = round(dl_gb * ul_ratio, 3)
                prb = round(min(100.0, prb_base * load * (incident["prb_mult"] if in_incident else 1.0)), 2)
                counters = [att, succ, ho_att, ho_succ, drop, dl_gb, ul_gb, prb, users]
                ps = period_start.strftime(TIME_FMT)
                pe = period_end.strftime(TIME_FMT)
                if crng.random() < NULL_RATE:
                    idx = crng.randrange(len(counters))
                    counters[idx] = None
                    add_fault("kpi_null", cell["cell_id"], ps, pe, COUNTERS[idx], None)
                load_minutes = 20
                if q in late_rows:
                    load_minutes = 20 + rng.randint(1, 3) * 1440
                    add_fault("kpi_late", cell["cell_id"], ps, pe, None, None)
                row = (cell["cell_id"], ps, (period_start + timedelta(minutes=load_minutes)).strftime(TIME_FMT), *counters)
                kpi_rows[cell["vendor"]].append(row)
                if q in dup_rows:
                    kpi_rows[cell["vendor"]].append(row)
                    add_fault("kpi_duplicate", cell["cell_id"], ps, pe, None, None)
    for inc in incidents:
        board = cell_to_board[inc["cell_id"]]
        add_fault("incident", inc["cell_id"], inc["start_time"], inc["end_time"],
                  "drop_rate,ho_succ_rate" if inc["p_ho"] else "drop_rate", inc["root_cause"], inc["root_cause"])

    # ---- alarms ------------------------------------------------------------------------------
    catalog_by_meaning = {item["meaning"]: item for item in ALARM_CATALOG}
    alarm_rows = []
    alarm_counter = 0
    boards_by_ne = {}
    for b in board_rows:
        boards_by_ne.setdefault(b[1], []).append(b[0])
    ne_name_by_id = {n[0]: n[2] for n in ne_rows}

    def add_alarm(ne_id, board_id, cell_id, meaning, severity, start, clear):
        nonlocal alarm_counter
        alarm_counter += 1
        vendor = ne_to_vendor[ne_id]
        alarm_rows.append((f"AL{alarm_counter:07d}", ne_id, board_id, cell_id, catalog_by_meaning[meaning]["codes"][vendor],
                           severity, vendor, start.strftime(TIME_FMT), clear.strftime(TIME_FMT) if clear else None))

    for d, day in enumerate(day_strs):
        for cell in cells:
            for _ in range(rng.binomialvariate(*CELL_ALARMS_PER_DAY)):
                meaning = rng.choice(CELL_MEANINGS)
                item = catalog_by_meaning[meaning]
                severity = _clamp(item["severity"] + rng.choice((-1, 0, 0, 0, 1)), 1, 4)
                # inside a 15-minute period, plus 0-15 minutes; (PERIODS_PER_DAY - 2) periods + 15 minutes stays inside the day
                alarm_start = data_start + timedelta(days=d, minutes=rng.randint(0, PERIODS_PER_DAY - 2) * 15 + rng.choice((0, 5, 10, 15)))
                clear = alarm_start + timedelta(seconds=int(rng.expovariate(1 / 7200))) if rng.random() < 0.85 else None
                if clear is not None and clear > data_end:
                    clear = data_end
                add_alarm(board_to_ne[cell["board_id"]], cell["board_id"], cell["cell_id"], meaning, severity, alarm_start, clear)
        for ne in ne_rows:
            if rng.random() < BOARD_ALARM_DAYS_PER_NE_DAY:
                optical = ne[3] in ("OLT", "OTN")
                meaning = rng.choice(BOARD_MEANINGS_OPTICAL if optical else BOARD_MEANINGS_RADIO)
                item = catalog_by_meaning[meaning]
                severity = _clamp(item["severity"] + rng.choice((-1, 0, 0, 1)), 1, 4)
                boards = boards_by_ne[ne[0]]
                alarm_start = data_start + timedelta(days=d, minutes=rng.randint(0, PERIODS_PER_DAY - 1) * 15)
                clear = alarm_start + timedelta(seconds=int(rng.expovariate(1 / 5400))) if rng.random() < 0.9 else None
                if clear is not None and clear > data_end:
                    clear = data_end
                add_alarm(ne[0], rng.choice(boards), None, meaning, severity, alarm_start, clear)
    incident_first_alarm = {}
    cell_by_id = {c["cell_id"]: c for c in cells}
    for inc in incidents:
        cell = cell_by_id[inc["cell_id"]]
        ne_id = board_to_ne[cell["board_id"]]
        item = catalog_by_meaning[inc["meaning"]]
        ws = datetime.strptime(inc["start_time"], TIME_FMT)
        for k in range(rng.randint(6, 14)):
            alarm_start = ws + timedelta(seconds=rng.randint(0, 3 * 3600))
            if alarm_start >= data_end:
                continue  # an incident on the last evening raises fewer alarms rather than later ones
            clear = alarm_start + timedelta(minutes=rng.randint(5, 60)) if rng.random() < 0.8 else None
            add_alarm(ne_id, cell["board_id"], cell["cell_id"], inc["meaning"], item["severity"], alarm_start, clear)
            incident_first_alarm.setdefault(inc["incident_id"], f"AL{alarm_counter:07d}")
    alarm_rows.sort(key=lambda r: r[0])

    # ---- tickets -----------------------------------------------------------------------------
    ticket_rows = []
    ticket_counter = 0
    for alarm in alarm_rows:
        is_incident = alarm[0] in set(incident_first_alarm.values())
        if is_incident or (alarm[5] <= 2 and rng.random() < 0.5):
            ticket_type = "故障工单"
            close_p = 0.7
        elif rng.random() < 0.2:
            ticket_type = "告警核实"
            close_p = 0.9
        else:
            continue
        ticket_start = datetime.strptime(alarm[7], TIME_FMT) + timedelta(minutes=rng.randint(5, 30))
        if ticket_start >= data_end:
            continue  # created after the data range ends: not a ticket the database can show
        ticket_counter += 1
        closed = ticket_start + timedelta(hours=rng.uniform(1, 48)) if rng.random() < close_p else None
        if closed is not None and closed > data_end:
            closed = None
        status = "closed" if closed else "open"
        ne_name = ne_name_by_id[alarm[1]]
        ticket_rows.append((f"TK{ticket_counter:06d}", alarm[0], alarm[1], ticket_start.strftime(TIME_FMT),
                            closed.strftime(TIME_FMT) if closed else None, status, ticket_type, f"{ne_name} 告警处理"))
    ticket_rows.sort(key=lambda r: r[0])

    # ---- write -------------------------------------------------------------------------------
    for suffix in ("", "-journal", "-wal", "-shm"):
        stale = db_path.with_name(db_path.name + suffix)
        if stale.exists():
            stale.unlink()
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        for statement in schema_ddl(vendors).values():
            conn.execute(statement)
        conn.execute("BEGIN")
        conn.executemany("INSERT INTO cm_province VALUES (?,?)", [(province["province_id"], province["province_name"])])
        conn.executemany("INSERT INTO cm_city VALUES (?,?,?)", city_rows)
        conn.executemany("INSERT INTO cm_site VALUES (?,?,?)", site_rows)
        conn.executemany("INSERT INTO cm_ne VALUES (?,?,?,?,?)", ne_rows)
        conn.executemany("INSERT INTO cm_board VALUES (?,?,?,?)", board_rows)
        conn.executemany("INSERT INTO cm_cell VALUES (?,?,?,?,?,?,?,?,?)", cell_rows)
        conn.executemany("INSERT INTO alarm VALUES (?,?,?,?,?,?,?,?,?)", alarm_rows)
        for vendor in vendors:
            conn.executemany(f"INSERT INTO {kpi_table(vendor)} VALUES ({','.join('?' * (3 + len(COUNTERS)))})",
                             sorted(kpi_rows[vendor], key=lambda r: (r[0], r[1], r[2])))
        conn.executemany("INSERT INTO ticket VALUES (?,?,?,?,?,?,?,?)", ticket_rows)
        conn.executemany("INSERT INTO faults VALUES (?,?,?,?,?,?,?,?,?,?,?)", fault_rows)
        conn.executemany("INSERT INTO x_alarm_codes VALUES (?,?,?,?,?,?)",
                         [(item["meaning"], vendor, item["codes"][vendor], item["zh"], item["severity"], item["level"])
                          for item in ALARM_CATALOG for vendor in vendors])
        conn.executemany("INSERT INTO x_meta VALUES (?,?)", [
            ("seed", str(seed)), ("start", start), ("days", str(days)), ("vendors", ",".join(vendors)),
            ("data_start", data_start.strftime(TIME_FMT)), ("data_end", data_end.strftime(TIME_FMT)),
            ("generator", "rsi_harness.workloads.telecom_nlq.synthesize/v1")])
        conn.execute("COMMIT")
        conn.execute("VACUUM")
    finally:
        conn.close()
    kpi_total = sum(len(rows) for rows in kpi_rows.values())
    return {
        "db_path": str(db_path), "db_sha256": digest_file(db_path), "cells": len(cell_rows),
        "alarms": len(alarm_rows), "kpi_rows": kpi_total, "incidents": len(incidents),
        "sites": len(site_rows), "nes": len(ne_rows), "boards": len(board_rows), "cities": len(city_rows),
        "tickets": len(ticket_rows), "data_quality_faults": sum(1 for r in fault_rows if r[1] != "incident"),
        "vendors": list(vendors), "data_start": data_start.strftime(TIME_FMT), "data_end": data_end.strftime(TIME_FMT),
        "seed": seed, "days": days,
    }
