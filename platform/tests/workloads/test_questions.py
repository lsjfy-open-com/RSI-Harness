#!/usr/bin/env python3
"""Question generator tests: splits (cluster disjointness, era ordering), task contract,
gold validity, per-template properties and tags."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
import re
import unittest

from rsi_harness.core import Task
from rsi_harness.workloads.telecom_nlq import TEMPLATES, build_tasks, execute_gold, split_summary
from rsi_harness.workloads.telecom_nlq.evaluator import evaluate
from rsi_harness.workloads.telecom_nlq.agent import make_output
from rsi_harness.workloads.telecom_nlq.questions import (MIN_COUNT, SITE_TABLE_WINDOW_HOURS, TAXONOMY_TAGS, TIME_FMT, _shifted_sqls,
                                                   _single_vendor_sqls)
from tests.workloads.helpers import small_db, small_tasks

TIME = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
LEVELS = ("province", "city", "site", "ne", "board", "cell")
KINDS = ("count", "rate", "topn", "series", "table")


class TestBuildTasks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tasks = small_tasks()
        cls.by_template = defaultdict(list)
        for task in cls.tasks:
            cls.by_template[task.meta["template"]].append(task)

    def test_split_sizes_and_templates(self):
        summary = split_summary(self.tasks)
        self.assertGreaterEqual(summary["counts"]["train"], 20)
        self.assertGreaterEqual(summary["counts"]["val"], 10)
        self.assertGreaterEqual(summary["counts"]["test"], 10)
        self.assertGreaterEqual(summary["counts"]["regression"], len(TEMPLATES))
        self.assertEqual(set(self.by_template), set(TEMPLATES))
        self.assertGreaterEqual(len(TEMPLATES), 9)
        for split in ("train", "val", "test", "regression"):
            self.assertEqual(set(summary["templates"][split]), set(TEMPLATES), split + " must cover every template")

    def test_clusters_are_disjoint_across_splits(self):
        clusters = defaultdict(set)
        for task in self.tasks:
            clusters[task.meta["cluster"]].add(task.split)
        self.assertFalse([c for c, splits in clusters.items() if len(splits) > 1])
        questions = defaultdict(set)
        for task in self.tasks:
            questions[task.input["question"]].add(task.split)
        self.assertFalse([q for q, splits in questions.items() if len(splits) > 1], "identical question in two splits")
        ids = [task.task_id for task in self.tasks]
        self.assertEqual(len(ids), len(set(ids)))

    def test_test_windows_are_later_than_train(self):
        def bounds(split):
            windows = [t.meta["expected"]["time_window"] for t in self.tasks
                       if t.split == split and t.meta["expected"]["time_window"]]
            return (min(w["start"] for w in windows), max(w["end"] for w in windows)) if windows else None
        train, val, test = bounds("train"), bounds("val"), bounds("test")
        self.assertIsNotNone(train)
        self.assertIsNotNone(val)
        self.assertIsNotNone(test)
        self.assertLessEqual(train[1], val[0])
        self.assertLessEqual(val[1], test[0])
        self.assertGreater(test[0], train[0])

    def test_task_contract(self):
        for task in self.tasks:
            self.assertEqual(Task.from_dict(task.to_dict()), task)
            self.assertIn(task.split, ("train", "val", "test", "regression"))
            self.assertEqual(set(task.tags), set(task.tags))
            self.assertTrue(set(task.tags) <= set(TAXONOMY_TAGS), task.tags)
            expected = task.meta["expected"]
            for key in ("time_window", "grain", "scope", "kind", "unit", "range", "children_ids", "min_rows"):
                self.assertIn(key, expected)
            if expected.get("abstain"):
                self.assertIsNone(task.gold["sql"])
                self.assertEqual(task.tags, ("clarification_needed",))
                continue
            self.assertIsNotNone(TIME.match(expected["time_window"]["start"]))
            self.assertIsNotNone(TIME.match(expected["time_window"]["end"]))
            self.assertLess(expected["time_window"]["start"], expected["time_window"]["end"])
            self.assertIn(expected["scope"]["level"], LEVELS)
            self.assertTrue(expected["scope"]["ids"])
            self.assertIn(expected["kind"], KINDS)
            self.assertEqual(set(task.gold), {"sql", "result", "value", "columns"})
            self.assertTrue(task.gold["result"])
            if expected["kind"] in ("count", "rate"):
                self.assertIsInstance(task.gold["value"], (int, float))
            if expected["kind"] == "count":
                self.assertGreaterEqual(task.gold["value"], MIN_COUNT, "tiny counts do not discriminate")
            if expected["kind"] == "topn":
                self.assertIsInstance(task.gold["value"], list)
            self.assertEqual(len(task.gold["result"]), expected["min_rows"])
            if expected["kind"] not in ("topn", "series", "table"):
                self.assertIsNone(expected["children_ids"], task.task_id)

    def _time_tag_verified(self, task):
        """``time`` is tagged iff a one-hour shifted gold is scored wrong; recomputed with the evaluator."""
        expected = task.meta["expected"]
        shifted = [_shifted_sqls(task.gold["sql"], hours)[0] for hours in (-1, 1)]
        outputs = [make_output(sql=sql, columns=task.gold["columns"], rows=execute_gold(small_db(), sql)["rows"],
                               answer={"value": None, "kind": expected["kind"], "unit": expected["unit"]}) for sql in shifted]
        differs = [evaluate(task, output, small_db())["score"] == 0.0 for output in outputs]
        self.assertEqual(task.meta["time_sensitive"], any(differs), task.task_id)
        self.assertEqual("time" in task.tags, any(differs), task.task_id)

    def test_time_trap_is_real_on_some_tasks_and_dropped_on_others(self):
        flagged = [t for t in self.tasks if t.meta.get("time_sensitive")]
        dropped = [t for t in self.tasks if "time_sensitive" in t.meta and not t.meta["time_sensitive"]]
        self.assertGreater(len(flagged), 10)
        self.assertTrue(dropped, "some windows do not change their answer when moved an hour")
        self.assertTrue(all("time" not in t.tags for t in dropped))
        # tasks without a window of their own carry no claim either way
        self.assertTrue(all("time_sensitive" not in t.meta for t in self.tasks if t.meta["template"] == "clarify"))

    def test_gold_sql_executes_through_read_only_path(self):
        db = small_db()
        for task in self.tasks:
            if task.gold["sql"] is None:
                continue
            result = execute_gold(db, task.gold["sql"])
            self.assertEqual(result["rows"], task.gold["result"], task.task_id)
            self.assertEqual(result["columns"], task.gold["columns"])
            self.assertTrue(result["rows"], task.task_id)

    def test_build_is_deterministic(self):
        again = build_tasks(small_db(), seed=0)
        self.assertEqual([t.identity for t in again], [t.identity for t in self.tasks])
        other = build_tasks(small_db(), seed=7)
        self.assertNotEqual([t.identity for t in other], [t.identity for t in self.tasks])

    def test_template_properties(self):
        by = self.by_template
        for task in by["alarm_count_city"]:
            self.assertEqual(task.meta["expected"]["kind"], "count")
            self.assertEqual(task.meta["expected"]["scope"]["level"], "city")
            self.assertIn("scope", task.tags)
            self._time_tag_verified(task)
        for task in by["topn_boards"]:
            self.assertEqual(task.meta["expected"]["kind"], "topn")
            self.assertTrue(all(row[0].startswith("BD") for row in task.gold["result"]))
            self.assertIn("scope", task.tags)
        rates = by["kpi_rate"]
        cross = [t for t in rates if t.meta["cross_vendor"]]
        self.assertTrue(cross, "site-level rates must span both vendors")
        self.assertIn("kpi_b", "\n".join(t.gold["sql"] for t in cross))
        self.assertIn("kpi_a", "\n".join(t.gold["sql"] for t in cross))
        self.assertTrue(all("UNION ALL" in t.gold["sql"] and "/" in t.gold["sql"] for t in cross))
        self.assertTrue({"terminology", "kpi_formula"} <= set(rates[0].tags))
        self.assertTrue(any(not t.meta["cross_vendor"] for t in rates), "NE-level rates are single-vendor")
        # cross_vendor is claimed only where a single-vendor query really changes the answer
        multi = [t for t in self.tasks if t.gold["sql"] and len(_single_vendor_sqls(t.gold["sql"])) == 2]
        self.assertTrue(multi)
        flagged = 0
        for task in multi:
            expected, template = task.meta["expected"], task.meta["template"]
            requests = ((template in ("kpi_rate", "kpi_series_hour") and expected["scope"]["level"] == "site")
                        or (template == "province_aggregate" and expected["filter"] not in ("vendorA", "vendorB"))
                        or template == "incident_worst_cell")
            differs = any(rows != task.gold["result"] for rows in
                          (execute_gold(small_db(), sql)["rows"] for sql in _single_vendor_sqls(task.gold["sql"])))
            self.assertEqual(task.meta["cross_vendor"], differs if requests else False, task.task_id)
            flagged += task.meta["cross_vendor"]
        self.assertGreater(flagged, 0)
        self.assertGreater(len(multi) - flagged, 0)
        for task in by["kpi_series_hour"]:
            self.assertEqual(task.meta["expected"]["kind"], "series")
            self.assertEqual(task.meta["expected"]["grain"], "hour")
            self._time_tag_verified(task)
            self.assertIn("substr(k.period_start, 1, 13)", task.gold["sql"])
        for task in by["province_aggregate"]:
            self.assertEqual(task.meta["expected"]["scope"]["level"], "province")
            self.assertIsNone(task.meta["expected"]["children_ids"])
            self.assertIn("hierarchy", task.tags)
            for table in ("cm_cell", "cm_board", "cm_ne", "cm_site"):
                self.assertIn(table, task.gold["sql"])
        dq = by["kpi_data_quality"]
        for task in dq:
            self.assertIn("data_quality", task.tags)
            sql = task.gold["sql"]
            if task.meta["expected"]["defect"] == "kpi_duplicate":
                self.assertIn("DISTINCT", sql)
                naive = sql.replace("SELECT DISTINCT ", "SELECT ")
            else:
                self.assertIn("load_time", sql)
                naive = sql.replace(" AND k.load_time <= '" + task.meta["expected"]["cutoff"] + "'", "")
            self.assertNotEqual(execute_gold(small_db(), naive)["rows"][0][0], task.gold["value"], "the trap must change the answer")
        clarify = by["clarify"]
        for task in clarify:
            self.assertIsNone(task.gold["sql"])
            self.assertTrue(task.meta["expected"]["abstain"])
            self.assertTrue(task.meta["expected"]["missing"])
        incidents = by["incident_worst_cell"]
        eras = {"train": ("2026-10-01", "2026-10-03"), "val": ("2026-10-03", "2026-10-04"), "test": ("2026-10-04", "2026-10-05")}
        for task in incidents:
            self.assertEqual(task.gold["value"], [task.meta["expected"]["incident"]["cell_id"]])
            self._time_tag_verified(task)
            self.assertIn("kpi_formula", task.tags)
            if task.split in eras:
                low, high = eras[task.split]
                self.assertTrue(low <= task.meta["expected"]["time_window"]["start"][:10] < high, task.task_id)
        for task in by["ticket_count_city"]:
            self.assertIn("ticket", task.gold["sql"])
            self._time_tag_verified(task)
        # per-site table: every site of the city is a row, zero-alarm sites included
        tables = by["site_alarm_table"]
        self.assertTrue(tables)
        for task in tables:
            expected = task.meta["expected"]
            self.assertEqual(expected["kind"], "table")
            self.assertIsNone(task.gold["value"])
            self.assertEqual([row[0] for row in task.gold["result"]], expected["children_ids"])
            self.assertEqual(expected["min_rows"], len(expected["children_ids"]))
            self.assertTrue(any(row[-1] == 0 for row in task.gold["result"]), "a zero row makes the trap real")
            self.assertIn("LEFT JOIN", task.gold["sql"])
            self.assertIn("hierarchy", task.tags)
            self._time_tag_verified(task)
            # the naive alarm-driven join drops the zero rows
            naive = task.gold["sql"].replace("LEFT JOIN alarm a", "JOIN alarm a")
            self.assertLess(len(execute_gold(small_db(), naive)["rows"]), len(task.gold["result"]))
            window = expected["time_window"]
            hours = (datetime.strptime(window["end"], TIME_FMT) - datetime.strptime(window["start"], TIME_FMT))
            self.assertLessEqual(hours, timedelta(hours=max(SITE_TABLE_WINDOW_HOURS)), "short windows keep a zero row likely")


if __name__ == "__main__":
    unittest.main()
