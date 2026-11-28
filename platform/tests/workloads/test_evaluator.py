#!/usr/bin/env python3
"""Evaluator tests: gold scores 1.0, wrong numbers are silent errors, clarification scoring,
comparison semantics (tolerance, topn order, series keys, column-order-insensitive tables)
and failure classification."""
from __future__ import annotations

import copy
import unittest

from rsi_harness.core import ContractError, Task
from rsi_harness.workloads.telecom_nlq import evaluate, failure_tags, make_output
from tests.workloads.helpers import small_db, small_tasks


def gold_output(task, **changes) -> dict:
    expected = task.meta["expected"]
    output = make_output(sql=task.gold["sql"], columns=task.gold["columns"], rows=task.gold["result"],
                         answer={"value": task.gold["value"], "unit": expected["unit"], "kind": expected["kind"]},
                         query={"time_window": expected["time_window"], "grain": expected["grain"], "scope": expected["scope"]})
    output.update(changes)
    return output


def first(template, pred=lambda t: True):
    return next(t for t in small_tasks() if t.meta["template"] == template and pred(t))


def with_meta(task: Task, **expected_changes) -> Task:
    meta = copy.deepcopy(task.meta)
    meta["expected"].update(expected_changes)
    return Task(task.task_id + "-variant", task.split, task.input, copy.deepcopy(task.gold), task.tags, meta)


def tool_event(tool, arguments=None, result=None, error=None):
    return {"step": 1, "kind": "tool", "tool": tool, "arguments": arguments, "result": result, "error": error,
            "latency_s": 0.0, "tokens": None}


class TestEvaluate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = small_db()

    def test_gold_outputs_score_one(self):
        for task in small_tasks():
            output = make_output(abstained=True, clarification="请补充时间范围") if task.meta["expected"].get("abstain") \
                else gold_output(task)
            scores = evaluate(task, output, self.db)
            self.assertEqual(scores["score"], 1.0, task.task_id)
            self.assertEqual(scores["silent_error"], 0.0)
            self.assertEqual(failure_tags(task, output, []), [], task.task_id)

    def test_wrong_number_is_a_silent_error(self):
        task = first("alarm_count_city")
        wrong = gold_output(task)
        wrong["answer"]["value"] = task.gold["value"] + 1
        scores = evaluate(task, wrong, self.db)
        self.assertEqual(scores, {"score": 0.0, "ex_match": 0.0, "clarification_ok": None, "silent_error": 1.0,
                                  "abstained": 0.0})

    def test_numeric_tolerance_is_relative_1e_6(self):
        task = first("kpi_rate", lambda t: t.split == "train")
        value = task.gold["value"]
        close = gold_output(task)
        close["answer"]["value"] = value * (1 + 5e-7)
        self.assertEqual(evaluate(task, close, self.db)["score"], 1.0)
        far = gold_output(task)
        far["answer"]["value"] = value * (1 + 1e-5)
        self.assertEqual(evaluate(task, far, self.db)["score"], 0.0)
        as_string = gold_output(task)
        as_string["answer"]["value"] = str(value)
        self.assertEqual(evaluate(task, as_string, self.db)["score"], 1.0)

    def test_topn_compares_ordered_keys(self):
        task = first("topn_boards", lambda t: len(t.gold["value"]) >= 2)
        expected = task.gold["value"]
        reversed_output = gold_output(task)
        reversed_output["answer"]["value"] = list(reversed(expected))
        self.assertEqual(evaluate(task, reversed_output, self.db)["score"], 0.0)
        truncated = gold_output(task)
        truncated["answer"]["value"] = expected[:-1]
        self.assertEqual(evaluate(task, truncated, self.db)["score"], 0.0)

    def test_series_ignores_column_names_and_time_format(self):
        task = first("kpi_series_hour")
        output = gold_output(task)
        output["columns"] = ["h", "v"]
        output["rows"] = [[key + ":00:00", round(value, 9)] for key, value in task.gold["result"]]
        output["answer"]["value"] = None
        self.assertEqual(evaluate(task, output, self.db)["score"], 1.0)
        output["rows"] = output["rows"][1:]
        self.assertEqual(evaluate(task, output, self.db)["score"], 0.0)

    def test_table_comparison_is_column_order_insensitive(self):
        task = with_meta(first("topn_boards"), kind="table")
        output = gold_output(task)
        output["answer"] = {"value": None, "unit": None, "kind": "table"}
        output["columns"] = ["cnt", "board"]
        output["rows"] = [[row[1], row[0]] for row in reversed(task.gold["result"])]
        self.assertEqual(evaluate(task, output, self.db)["score"], 1.0)
        output["rows"][0][0] += 1
        self.assertEqual(evaluate(task, output, self.db)["score"], 0.0)

    def test_clarification_task_rewards_abstention(self):
        task = first("clarify")
        abstain = make_output(abstained=True, clarification="请问您要查询哪一天的告警？")
        scores = evaluate(task, abstain, self.db)
        self.assertEqual(scores, {"score": 1.0, "ex_match": None, "clarification_ok": 1.0, "silent_error": 0.0,
                                  "abstained": 1.0})
        guess = make_output(sql="SELECT COUNT(*) FROM alarm", columns=["c"], rows=[[12]],
                            answer={"value": 12, "unit": "条", "kind": "count"})
        scores = evaluate(task, guess, self.db)
        self.assertEqual(scores["score"], 0.0)
        self.assertEqual(scores["silent_error"], 1.0)
        self.assertEqual(failure_tags(task, guess, []), ["clarification_needed"])
        silent = make_output()
        self.assertEqual(evaluate(task, silent, self.db)["silent_error"], 0.0)
        no_question = make_output(abstained=True)
        self.assertEqual(evaluate(task, no_question, self.db)["score"], 0.0)

    def test_abstention_on_an_answerable_task_scores_zero_but_is_not_silent(self):
        task = first("ticket_count_city")
        scores = evaluate(task, make_output(abstained=True, clarification="哪一天？"), self.db)
        self.assertEqual(scores["score"], 0.0)
        self.assertEqual(scores["silent_error"], 0.0)
        self.assertEqual(scores["abstained"], 1.0)
        self.assertEqual(failure_tags(task, make_output(abstained=True, clarification="x"), []), ["over_abstention"])

    def test_errored_rollout_is_not_measured(self):
        task = first("alarm_count_city")
        scores = evaluate(task, make_output(error="model_error: Timeout"), self.db)
        self.assertEqual(scores["score"], 0.0)
        self.assertIsNone(scores["ex_match"])
        self.assertIsNone(scores["silent_error"])
        self.assertEqual(evaluate(task, "not a dict", self.db)["score"], 0.0)

    def test_gold_drift_is_refused(self):
        task = first("alarm_count_city")
        tampered = Task(task.task_id, task.split, task.input,
                        {**task.gold, "result": [[task.gold["value"] + 100]]}, task.tags, task.meta)
        with self.assertRaises(ContractError):
            evaluate(tampered, gold_output(task), self.db)
        no_gold = Task("x", "train", {"question": "q"}, None, (), {"expected": {"kind": "count"}})
        with self.assertRaises(ContractError):
            evaluate(no_gold, make_output(), self.db)

    def test_failure_tags_heuristics(self):
        trace = lambda sql, error=None: [tool_event("query", {"sql": sql}, {"error": error} if error else {"rows": []}, error)]
        # terminology: only one vendor's columns on a cross-vendor task
        task = first("kpi_rate", lambda t: t.meta["cross_vendor"])
        sql = ("SELECT 100.0 * SUM(a_erab_drop) / SUM(a_rrc_estab_succ) FROM kpi_a JOIN cm_cell c ON c.cell_id = kpi_a.cell_id "
               "JOIN cm_board b ON b.board_id = c.board_id JOIN cm_ne n ON n.ne_id = b.ne_id "
               f"WHERE n.site_id = '{task.meta['expected']['scope']['ids'][0]}' "
               f"AND kpi_a.period_start >= '{task.meta['expected']['time_window']['start']}' "
               f"AND kpi_a.period_start < '{task.meta['expected']['time_window']['end']}'")
        output = make_output(sql=sql, answer={"value": 0.5, "kind": "rate"}, rows=[[0.5]])
        self.assertIn("terminology", failure_tags(task, output, trace(sql)))
        # time: wrong window
        task = first("alarm_count_city")
        output = make_output(sql="SELECT 1", answer={"value": 3, "kind": "count"}, rows=[[3]])
        self.assertIn("time", failure_tags(task, output, []))
        self.assertIn("scope", failure_tags(task, output, []))
        # scope mismatch only
        output = make_output(sql=task.gold["sql"], answer={"value": task.gold["value"] - 1, "kind": "count"}, rows=[[0]],
                             query={"time_window": task.meta["expected"]["time_window"],
                                    "scope": {"level": "city", "ids": ["CT99"]}})
        self.assertEqual(failure_tags(task, output, []), ["scope"])
        # dialect: syntax error in the trace
        output = make_output(error="max_steps_exceeded")
        tags = failure_tags(task, output, trace("SELECT FROM WHERE", 'near "FROM": syntax error'))
        self.assertEqual(tags, ["dialect", "no_submit"])
        self.assertIn("terminology", failure_tags(task, output, trace("SELECT a FROM nope", "no such table: nope")))
        self.assertIn("guard_violation", failure_tags(task, output, trace("SELECT load_extension('x')", "not authorized")))
        # data quality: no dedup on a dedup task
        task = first("kpi_data_quality", lambda t: t.meta["expected"]["defect"] == "kpi_duplicate")
        sql = task.gold["sql"].replace("SELECT DISTINCT ", "SELECT ")
        output = make_output(sql=sql, answer={"value": 1, "kind": "count"}, rows=[[1]],
                             query={"time_window": task.meta["expected"]["time_window"],
                                    "scope": task.meta["expected"]["scope"]})
        self.assertIn("data_quality", failure_tags(task, output, []))
        # kpi formula: rate task whose SQL lacks the denominator
        task = first("kpi_rate")
        sql = f"SELECT 100.0 * SUM(a_erab_drop) FROM kpi_a WHERE period_start >= '{task.meta['expected']['time_window']['start']}' AND period_start < '{task.meta['expected']['time_window']['end']}'"
        output = make_output(sql=sql, answer={"value": 1.0, "kind": "rate"}, rows=[[1.0]])
        self.assertIn("kpi_formula", failure_tags(task, output, []))
        # hierarchy: aggregate that skips the hierarchy tables
        task = first("province_aggregate", lambda t: not t.meta["cross_vendor"])
        sql = f"SELECT SUM(a_{task.meta['expected']['metric']}) FROM kpi_a WHERE period_start >= '{task.meta['expected']['time_window']['start']}' AND period_start < '{task.meta['expected']['time_window']['end']}'"
        output = make_output(sql=sql, answer={"value": 1.0, "kind": "count"}, rows=[[1.0]],
                             query={"time_window": task.meta["expected"]["time_window"], "scope": task.meta["expected"]["scope"]})
        self.assertEqual(failure_tags(task, output, []), ["scope", "hierarchy"])
        # terminology: one vendor's table on a task where that changes the answer
        task = first("province_aggregate", lambda t: t.meta["cross_vendor"])
        self.assertTrue(task)
        sql = f"SELECT SUM(a_{task.meta['expected']['metric']}) FROM kpi_a WHERE period_start >= '{task.meta['expected']['time_window']['start']}' AND period_start < '{task.meta['expected']['time_window']['end']}'"
        output = make_output(sql=sql, answer={"value": 1.0, "kind": "count"}, rows=[[1.0]],
                             query={"time_window": task.meta["expected"]["time_window"], "scope": task.meta["expected"]["scope"]})
        self.assertEqual(failure_tags(task, output, []), ["terminology", "scope", "hierarchy"])
        # hierarchy: a per-site table that drops the sites without alarms
        task = first("site_alarm_table")
        sql = task.gold["sql"].replace("LEFT JOIN alarm a", "JOIN alarm a")
        dropped = [row for row in task.gold["result"] if row[-1] > 0]
        output = make_output(sql=sql, columns=task.gold["columns"], rows=dropped, answer={"value": None, "kind": "table"},
                             query={"time_window": task.meta["expected"]["time_window"], "scope": task.meta["expected"]["scope"]})
        self.assertEqual(evaluate(task, output, self.db)["score"], 0.0)
        self.assertIn("hierarchy", failure_tags(task, output, []))
        # runtime error vs no submit
        self.assertEqual(failure_tags(task, make_output(error="model_error: X"), []), ["runtime_error"])
        self.assertEqual(failure_tags(task, make_output(error="max_steps_exceeded"), []), ["no_submit"])
        # truncated result used as the answer
        task = first("topn_boards", lambda t: len(t.gold["value"]) >= 2)
        result = {"rows": task.gold["result"][:1], "truncated": True}
        output = make_output(rows=result["rows"], answer={"value": [task.gold["result"][0][0]], "kind": "topn"})
        self.assertIn("truncated", failure_tags(task, output, [tool_event("query", {"sql": "SELECT 1"}, result)]))


if __name__ == "__main__":
    unittest.main()
