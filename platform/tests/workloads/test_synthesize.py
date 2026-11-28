#!/usr/bin/env python3
"""Generator tests: determinism, hierarchy integrity, incident consistency, visible defects,
hidden ground truth and parameter validation."""
from __future__ import annotations

import sqlite3
import unittest

from tests.workloads.helpers import expect_contract_error, fresh_db, scratch_dir, small_db
from rsi_harness.workloads.telecom_nlq import generate, public_tables, schema_ddl
from rsi_harness.workloads.telecom_nlq.synthesize import INCIDENT_EFFECT, kpi_table


def _connect(path):
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


class TestGenerate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stats = fresh_db("det-a")
        cls.path = cls.stats["db_path"]
        cls.conn = _connect(cls.path)

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()

    def test_same_seed_gives_same_digest(self):
        again = fresh_db("det-b")
        self.assertEqual(again["db_sha256"], self.stats["db_sha256"])
        self.assertEqual(sorted(again), sorted(self.stats))
        for key in ("db_path", "db_sha256", "cells", "alarms", "kpi_rows", "incidents"):
            self.assertIn(key, again)

    def test_different_seed_gives_different_digest(self):
        other = fresh_db("det-c", seed=1)
        self.assertNotEqual(other["db_sha256"], self.stats["db_sha256"])

    def test_counts_are_consistent(self):
        conn = self.conn
        cells = conn.execute("SELECT COUNT(*) FROM cm_cell").fetchone()[0]
        kpi = sum(conn.execute(f"SELECT COUNT(*) FROM {kpi_table(v)}").fetchone()[0] for v in ("vendorA", "vendorB"))
        self.assertEqual(cells, self.stats["cells"])
        self.assertEqual(kpi, self.stats["kpi_rows"])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM alarm").fetchone()[0], self.stats["alarms"])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM faults WHERE kind='incident'").fetchone()[0],
                         self.stats["incidents"])
        self.assertEqual(cells * self.stats["days"] * 96 + conn.execute(
            "SELECT COUNT(*) FROM faults WHERE kind='kpi_duplicate'").fetchone()[0], kpi)

    def test_everything_lies_inside_the_declared_range(self):
        start, end = self.stats["data_start"], self.stats["data_end"]
        for table, column in (("alarm", "start_time"), ("kpi_a", "period_start"), ("kpi_b", "period_start"),
                              ("ticket", "created_time")):
            lo, hi = self.conn.execute(f"SELECT MIN({column}), MAX({column}) FROM {table}").fetchone()
            self.assertGreaterEqual(lo, start, table)
            self.assertLess(hi, end, table + " has rows past data_end")
        for table, opened, closed in (("alarm", "start_time", "clear_time"), ("ticket", "created_time", "closed_time")):
            bad = self.conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {closed} IS NOT NULL "
                                    f"AND ({closed} < {opened} OR {closed} > ?)", (end,)).fetchone()[0]
            self.assertEqual(bad, 0, table + " closed before it started or after data_end")

    def test_hierarchy_integrity(self):
        rows = self.conn.execute(
            "SELECT c.cell_id, b.ne_id, n.site_id, s.city_id, p.province_id, c.vendor, n.vendor, n.ne_type, c.ne_type "
            "FROM cm_cell c JOIN cm_board b ON b.board_id = c.board_id JOIN cm_ne n ON n.ne_id = b.ne_id "
            "JOIN cm_site s ON s.site_id = n.site_id JOIN cm_city ci ON ci.city_id = s.city_id "
            "JOIN cm_province p ON p.province_id = ci.province_id").fetchall()
        total = self.conn.execute("SELECT COUNT(*) FROM cm_cell").fetchone()[0]
        self.assertEqual(len(rows), total, "every cell must resolve to a province")
        for _cell, _ne, _site, _city, province, cell_vendor, ne_vendor, ne_type, cell_type in rows:
            self.assertEqual(province, "P01")
            self.assertEqual(cell_vendor, ne_vendor)
            self.assertEqual(ne_type, cell_type)
            self.assertIn(ne_type, ("gNB", "eNB"))
        self.assertGreaterEqual(self.conn.execute("SELECT COUNT(*) FROM cm_ne").fetchone()[0], total)
        types = {r[0] for r in self.conn.execute("SELECT DISTINCT ne_type FROM cm_ne")}
        self.assertTrue({"gNB", "eNB", "OLT"} <= types)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM cm_cell WHERE pci IS NULL OR (earfcn IS NULL AND nrarfcn IS NULL)").fetchone()[0], 0)
        # both vendors are present in the default data set
        vendors = {r[0] for r in _connect(small_db()).execute("SELECT DISTINCT vendor FROM cm_cell")}
        self.assertEqual(vendors, {"vendorA", "vendorB"})

    def test_incident_consistency(self):
        """Every incident row corresponds to an alarm burst and a visible KPI degradation."""
        conn = self.conn
        incidents = conn.execute(
            "SELECT f.root_cause, f.cell_id, f.start_time, f.end_time, c.vendor FROM faults f JOIN cm_cell c ON c.cell_id = f.cell_id "
            "WHERE f.kind = 'incident'").fetchall()
        self.assertGreaterEqual(len(incidents), 1)
        codes = {(v, m): c for m, v, c in conn.execute("SELECT meaning, vendor, alarm_code FROM x_alarm_codes")}
        for root_cause, cell_id, start, end, vendor in incidents:
            meaning = INCIDENT_EFFECT[root_cause]["meaning"]
            burst = conn.execute("SELECT COUNT(*) FROM alarm WHERE cell_id = ? AND alarm_code = ? AND start_time >= ? AND start_time < ?",
                                 (cell_id, codes[(vendor, meaning)], start, end)).fetchone()[0]
            self.assertGreaterEqual(burst, 6, "incident must show as an alarm burst")
            table, prefix = kpi_table(vendor), vendor[-1].lower()
            window = conn.execute(f"SELECT SUM({prefix}_erab_drop), SUM({prefix}_rrc_estab_succ) FROM {table} "
                                  "WHERE cell_id = ? AND period_start >= ? AND period_start < ?", (cell_id, start, end)).fetchone()
            outside = conn.execute(f"SELECT SUM({prefix}_erab_drop), SUM({prefix}_rrc_estab_succ) FROM {table} "
                                   "WHERE cell_id = ? AND NOT (period_start >= ? AND period_start < ?)", (cell_id, start, end)).fetchone()
            rate_in = window[0] / window[1]
            rate_out = outside[0] / outside[1]
            self.assertGreaterEqual(rate_in, 2.0 * rate_out, "drop rate must degrade inside the incident window")
            if root_cause == "neighbor_param_error":
                ho_in = conn.execute(f"SELECT SUM({prefix}_ho_succ), SUM({prefix}_ho_att) FROM {table} "
                                     "WHERE cell_id = ? AND period_start >= ? AND period_start < ?", (cell_id, start, end)).fetchone()
                ho_out = conn.execute(f"SELECT SUM({prefix}_ho_succ), SUM({prefix}_ho_att) FROM {table} "
                                      "WHERE cell_id = ? AND NOT (period_start >= ? AND period_start < ?)", (cell_id, start, end)).fetchone()
                self.assertLess(ho_in[0] / ho_in[1], 0.9 * ho_out[0] / ho_out[1])

    def test_data_quality_faults_are_visible(self):
        conn = self.conn
        dups = conn.execute("SELECT cell_id, start_time FROM faults WHERE kind = 'kpi_duplicate'").fetchall()
        self.assertGreaterEqual(len(dups), 1)
        for cell_id, period in dups:
            vendor = conn.execute("SELECT vendor FROM cm_cell WHERE cell_id = ?", (cell_id,)).fetchone()[0]
            count = conn.execute(f"SELECT COUNT(*) FROM {kpi_table(vendor)} WHERE cell_id = ? AND period_start = ?",
                                 (cell_id, period)).fetchone()[0]
            self.assertGreaterEqual(count, 2, "a recorded duplicate must exist in the KPI table")
        nulls = conn.execute("SELECT cell_id, start_time, kpi FROM faults WHERE kind = 'kpi_null'").fetchall()
        self.assertGreaterEqual(len(nulls), 1)
        for cell_id, period, column in nulls:
            vendor = conn.execute("SELECT vendor FROM cm_cell WHERE cell_id = ?", (cell_id,)).fetchone()[0]
            value = conn.execute(f"SELECT {vendor[-1].lower()}_{column} FROM {kpi_table(vendor)} WHERE cell_id = ? AND period_start = ?",
                                 (cell_id, period)).fetchone()[0]
            self.assertIsNone(value)
        lates = conn.execute("SELECT cell_id, start_time FROM faults WHERE kind = 'kpi_late'").fetchall()
        self.assertGreaterEqual(len(lates), 1)
        for cell_id, period in lates:
            vendor = conn.execute("SELECT vendor FROM cm_cell WHERE cell_id = ?", (cell_id,)).fetchone()[0]
            load = conn.execute(f"SELECT load_time FROM {kpi_table(vendor)} WHERE cell_id = ? AND period_start = ?",
                                (cell_id, period)).fetchone()[0]
            self.assertGreater(load[:10], period[:10], "late rows arrive on a later day")
        # the overall injection rate stays low
        total = self.stats["kpi_rows"]
        self.assertLess(len(dups) / total, 0.005)
        self.assertLess(len(nulls) / total, 0.02)

    def test_ground_truth_is_hidden_from_public_schema(self):
        present = {r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertEqual(present, set(schema_ddl()))
        public = public_tables()
        self.assertNotIn("faults", public)
        self.assertFalse(any(name.startswith("x_") for name in public))
        self.assertIn("alarm", public)
        self.assertIn("kpi_a", public)

    def test_invalid_parameters_are_rejected(self):
        expect_contract_error(self, generate, scratch_dir("x1"), vendors=("vendorX",))
        expect_contract_error(self, generate, scratch_dir("x2"), vendors=())
        expect_contract_error(self, generate, "/nonexistent/dir-check", days=0)
        expect_contract_error(self, generate, "/nonexistent/dir-check", cells_per_site=1)
        expect_contract_error(self, generate, "/nonexistent/dir-check", start="2026/10/01")
        expect_contract_error(self, generate, "/nonexistent/dir-check", cities=True)


if __name__ == "__main__":
    unittest.main()
