from __future__ import annotations
import dataclasses
import unittest

from rsi_harness.core import ContractError
from rsi_harness.eval import checks as C
from rsi_harness.eval.checks import CheckResult, available, register, run_all, run_check
from . import task, trial

ALL = available()


def nlq_trial(output, score=1.0, **changes) -> object:
    return trial("t1", score=score, output=output, **changes)


def query(start="2026-01-01", end="2026-01-07", grain="day", level=None, ids=None):
    scope = None if level is None else {"level": level, "ids": ids}
    return {"time_window": None if start is None else {"start": start, "end": end}, "grain": grain, "scope": scope}


def answer(value=None, unit=None, kind=None):
    return {"value": value, "unit": unit, "kind": kind}


def base_output(**changes):
    value = {"sql": None, "columns": [], "rows": [], "answer": None, "abstained": False, "clarification": None,
             "error": None, "query": None}
    value.update(changes)
    return value


def check(name, output, expected=None, gold=None, **trial_changes):
    return run_check(name, task(expected=expected, gold=gold), nlq_trial(output, **trial_changes))


class RegistryTests(unittest.TestCase):
    def test_expected_checks_are_registered(self):
        self.assertEqual(ALL, ("hierarchy_completeness", "kpi_range", "no_truncation", "time_window_coverage",
                               "unit_consistency"))

    def test_duplicate_name_refused(self):
        with self.assertRaises(ContractError):
            register("kpi_range")

    def test_unknown_name_and_types_refused(self):
        with self.assertRaises(ContractError):
            run_check("no_such_check", task(), trial())
        with self.assertRaises(ContractError):
            run_check("kpi_range", "not a task", trial())
        with self.assertRaises(ContractError):
            run_check("kpi_range", task(), "not a trial")

    def test_invalid_status_refused(self):
        with self.assertRaises(ContractError):
            CheckResult("x", "probably fine", {})
        self.assertFalse(CheckResult("x", "unknown").ok)
        self.assertFalse(CheckResult("x", "failed").ok)
        self.assertTrue(CheckResult("x", "passed").ok)

    def test_check_result_is_frozen(self):
        result = CheckResult("x", "passed", {"a": 1})
        with self.assertRaises(dataclasses.FrozenInstanceError):
            result.status = "failed"

    def test_a_crashing_check_degrades_to_unknown(self):
        register("_test_boom")(lambda t, tr: 1 / 0)
        try:
            result = run_check("_test_boom", task(), trial())
            self.assertEqual(result.status, "unknown")
            self.assertIn("ZeroDivisionError", result.detail["reason"])
        finally:
            del C._REGISTRY["_test_boom"]

    def test_run_all_is_ordered_and_deterministic(self):
        one = run_all(ALL, task(), trial())
        self.assertEqual([r.name for r in one], list(ALL))
        self.assertEqual(one, run_all(ALL, task(), trial()))


class UnknownOnMissingFieldsTests(unittest.TestCase):
    """No check may pass on an output or task that carries no information."""

    OUTPUTS = {
        "empty": {},
        "nulls": base_output(),
        "abstained": base_output(abstained=True, clarification="口径不明：是忙时还是全天？"),
        "clarification": base_output(answer=answer(), clarification="哪个地市？"),
        "error": base_output(error="database unavailable"),
        "wrong_types": {"sql": 5, "columns": "a,b", "rows": "rows", "answer": "42", "abstained": "no", "query": "x"},
        "answer_only": base_output(answer=answer(value=42)),
    }

    def test_every_check_is_unknown_on_every_degenerate_output(self):
        for label, output in self.OUTPUTS.items():
            for name in ALL:
                with self.subTest(output=label, check=name):
                    self.assertEqual(check(name, output).status, "unknown")
                    self.assertEqual(check(name, output, expected={}).status, "unknown")

    def test_gold_alone_does_not_make_a_check_pass(self):
        for name in ALL:
            with self.subTest(check=name):
                self.assertEqual(check(name, base_output(), gold={"result": [], "value": 1, "sql": "SELECT 1"}).status,
                                 "unknown")

    def test_expected_alone_does_not_make_a_check_pass(self):
        expected = {"time_window": {"start": "2026-01-01", "end": "2026-01-07"}, "grain": "day", "kind": "count",
                    "scope": {"level": "city", "ids": ["a", "b"]}, "unit": "条", "range": [0, 100], "min_rows": 2}
        for name in ALL:
            with self.subTest(check=name):
                self.assertEqual(check(name, base_output(), expected=expected).status, "unknown")


class KpiRangeTests(unittest.TestCase):
    def test_rate_above_100_fails(self):
        result = check("kpi_range", base_output(answer=answer(value=120.0, unit="%", kind="rate")))
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.detail["value"], 120.0)

    def test_default_ranges(self):
        self.assertEqual(check("kpi_range", base_output(answer=answer(value=99.5, kind="rate"))).status, "passed")
        self.assertEqual(check("kpi_range", base_output(answer=answer(value=0.0, kind="rate"))).status, "passed")
        self.assertEqual(check("kpi_range", base_output(answer=answer(value=12, kind="count"))).status, "passed")
        self.assertEqual(check("kpi_range", base_output(answer=answer(value=-1, kind="count"))).status, "failed")
        self.assertEqual(check("kpi_range", base_output(answer=answer(value=float("nan"), kind="rate"))).status, "unknown")

    def test_expected_range_wins(self):
        expected = {"range": [0, 1]}
        self.assertEqual(check("kpi_range", base_output(answer=answer(value=0.5, kind="rate")), expected).status, "passed")
        result = check("kpi_range", base_output(answer=answer(value=50.0, kind="rate")), expected)
        self.assertEqual(result.status, "failed")
        self.assertEqual(check("kpi_range", base_output(answer=answer(value=7, kind="table")), {"range": [5, 9]}).status,
                         "passed")

    def test_kind_falls_back_to_expected(self):
        result = check("kpi_range", base_output(answer=answer(value=120.0)), {"kind": "rate"})
        self.assertEqual(result.status, "failed")


class TimeWindowTests(unittest.TestCase):
    EXPECTED = {"time_window": {"start": "2026-01-01", "end": "2026-01-07"}, "grain": "day"}

    def test_mismatch_fails(self):
        result = check("time_window_coverage", base_output(query=query(end="2026-01-06")), self.EXPECTED)
        self.assertEqual(result.status, "failed")
        self.assertFalse(result.detail["checks"]["window"]["end_matches"])
        self.assertEqual(check("time_window_coverage", base_output(query=query(start="2025-12-31")), self.EXPECTED).status,
                         "failed")

    def test_match_and_format_tolerance_pass(self):
        for start, end in (("2026-01-01", "2026-01-07"), ("2026-01-01 00:00:00", "2026-01-07 23:59:59"),
                           ("2026-01-01T00:00:00", "2026-01-07T00:00:00"), ("2026/01/01", "2026/01/07")):
            with self.subTest(window=(start, end)):
                result = check("time_window_coverage", base_output(query=query(start=start, end=end)), self.EXPECTED)
                self.assertEqual(result.status, "passed", result.detail)

    def test_partial_window_or_start_shift_fails(self):
        self.assertEqual(check("time_window_coverage", base_output(query=query(end="2026-01-07 12:00:00")), self.EXPECTED).status,
                         "failed")
        self.assertEqual(check("time_window_coverage", base_output(query=query(start="2026-01-01 08:00:00")), self.EXPECTED).status,
                         "failed")
        # The end-of-day tolerance is for ends only; a start must be midnight.
        self.assertEqual(check("time_window_coverage", base_output(query=query(start="2026-01-01 23:59:59")), self.EXPECTED).status,
                         "failed")

    def test_unparseable_bounds_are_unknown(self):
        self.assertEqual(check("time_window_coverage", base_output(query=query(start="Jan 1")), self.EXPECTED).status, "unknown")
        no_start = {"time_window": {"end": "2026-01-07"}, "grain": "day"}
        self.assertEqual(check("time_window_coverage", base_output(query=no_start), self.EXPECTED).status, "unknown")

    def test_answer_without_query_fails(self):
        output = base_output(answer=answer(value=3, kind="count"))
        result = check("time_window_coverage", output, self.EXPECTED)
        self.assertEqual(result.status, "failed")
        self.assertIn("no parseable time window", result.detail["checks"]["window"]["reason"])

    def test_grain_mismatch_fails(self):
        result = check("time_window_coverage", base_output(query=query(grain="hour")), self.EXPECTED)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.detail["checks"]["grain"]["got"], "hour")

    def test_series_must_span_window(self):
        hours = ["2026-01-01 %02d:00:00" % h for h in range(24)]
        full = base_output(answer=answer(kind="series"), query=query(start="2026-01-01 00:00:00", end="2026-01-01 23:00:00", grain="hour"),
                           columns=["time", "value"], rows=[[h, 1] for h in hours])
        expected = {"time_window": {"start": "2026-01-01 00:00:00", "end": "2026-01-01 23:00:00"}, "grain": "hour"}
        result = check("time_window_coverage", full, expected)
        self.assertEqual(result.status, "passed", result.detail)
        self.assertEqual(result.detail["checks"]["series"]["n_points"], 24)
        truncated = dict(full, rows=full["rows"][:10])
        result = check("time_window_coverage", truncated, expected)
        self.assertEqual(result.status, "failed")
        self.assertLess(result.detail["checks"]["series"]["n_points"], result.detail["checks"]["series"]["expected_points"])
        # No time-named column: the time column is found by parsing the cell contents.
        unnamed = dict(full, columns=["a", "b"])
        self.assertEqual(check("time_window_coverage", unnamed, expected).status, "passed")
        self.assertEqual(check("time_window_coverage", dict(unnamed, rows=[[i, 1] for i in range(24)]), expected).status, "unknown")
        dict_rows = dict(full, rows=[{"time": h, "value": 1} for h in hours])
        self.assertEqual(check("time_window_coverage", dict_rows, expected).status, "passed")

    def test_series_without_grain_is_unknown(self):
        output = base_output(answer=answer(kind="series"), query=query(grain=None), columns=["time", "value"],
                             rows=[["2026-01-01", 1], ["2026-01-07", 1]])
        self.assertEqual(check("time_window_coverage", output, {"time_window": self.EXPECTED["time_window"]}).status, "unknown")


class HierarchyTests(unittest.TestCase):
    ROWS = {"sql": "SELECT city_id, count(*) FROM alarms GROUP BY city_id", "columns": ["city_id", "cnt"],
            "rows": [["hz", 3], ["nb", 2]], "answer": answer(value=None, kind="table")}

    def test_missing_child_fails(self):
        result = check("hierarchy_completeness", base_output(**self.ROWS), {"children_ids": ["hz", "nb", "wz"]})
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.detail["checks"]["children"]["n_missing"], 1)

    def test_all_children_present_passes(self):
        self.assertEqual(check("hierarchy_completeness", base_output(**self.ROWS), {"children_ids": ["hz", "nb"]}).status,
                         "passed")
        scoped = base_output(**dict(self.ROWS, query=query(level="city", ids=["hz", "nb"])))
        self.assertEqual(check("hierarchy_completeness", scoped, {"scope": {"level": "city", "ids": ["hz", "nb"]}}).status,
                         "passed")

    def test_row_count_against_gold(self):
        result = check("hierarchy_completeness", base_output(**self.ROWS), {"kind": "table"},
                       gold={"result": [["hz", 3], ["nb", 2], ["wz", 1]]})
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.detail["checks"]["row_count"], {"status": "failed", "got": 2, "expected": 3})
        self.assertEqual(check("hierarchy_completeness", base_output(**self.ROWS), {"kind": "table"},
                               gold={"result": [["hz", 3], ["nb", 2]]}).status, "passed")

    def test_gold_first_column_is_the_children_set(self):
        result = check("hierarchy_completeness", base_output(**self.ROWS), {"kind": "count"},
                       gold={"result": [["hz", 3], ["nb", 2], ["wz", 1]]})
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.detail["checks"]["children"]["source"], "gold.result[first column]")
        self.assertEqual(result.detail["checks"]["children"]["n_missing"], 1)

    def test_dict_rows_and_named_gold_columns(self):
        output = base_output(columns=["city_name", "n"], rows=[{"city_name": "hz", "n": 3}], answer=answer(kind="table"))
        result = check("hierarchy_completeness", output, {"scope": {"level": "city"}},
                       gold={"columns": ["city_name", "n"], "result": [{"city_name": "hz", "n": 3}, {"city_name": "nb", "n": 1}]})
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.detail["checks"]["children"]["n_missing"], 1)

    def test_no_children_and_no_gold_is_unknown(self):
        self.assertEqual(check("hierarchy_completeness", base_output(**self.ROWS)).status, "unknown")
        self.assertEqual(check("hierarchy_completeness", base_output(**self.ROWS), {"kind": "table"}, gold={"value": 5}).status,
                         "unknown")

    def test_series_kind_skips_row_count(self):
        output = base_output(answer=answer(kind="series"), columns=["time", "v"], rows=[[1, 2]])
        self.assertEqual(check("hierarchy_completeness", output, gold={"result": [[1, 2], [3, 4]]}).status, "unknown")


class UnitTests(unittest.TestCase):
    def test_unit_mismatch_fails_and_match_passes(self):
        result = check("unit_consistency", base_output(answer=answer(value=3, unit="次", kind="count")), {"unit": "条"})
        self.assertEqual(result.status, "failed")
        self.assertEqual(check("unit_consistency", base_output(answer=answer(value=3, unit="条", kind="count")), {"unit": "条"}).status,
                         "passed")
        percent = base_output(answer=answer(value=3, unit="Percent", kind="rate"))
        self.assertEqual(check("unit_consistency", percent, {"unit": "%"}).status, "unknown")  # unit ok, SQL not inspectable
        self.assertEqual(check("unit_consistency", dict(percent, sql="SELECT a / b FROM x"), {"unit": "%"}).status, "passed")
        self.assertEqual(check("unit_consistency", base_output(answer=answer(value=3, unit=None, kind="count")), {"unit": "条"}).status,
                         "unknown")

    def test_rate_sql_mixing_count_and_rate_fails(self):
        sql = "SELECT city, COUNT(*) AS cnt, alarm_rate FROM kpi WHERE day = '2026-01-01'"
        result = check("unit_consistency", base_output(sql=sql, answer=answer(value=3, unit="%", kind="rate")))
        self.assertEqual(result.status, "failed")
        self.assertTrue(result.detail["checks"]["sql"]["count_aggregates"])

    def test_rate_sql_with_division_passes(self):
        for sql in ("SELECT SUM(erl)/SUM(att) AS rate FROM kpi", "select 100.0 * a / b from x -- comments /",
                    "SELECT a DIV b FROM x"):
            with self.subTest(sql=sql):
                self.assertEqual(check("unit_consistency", base_output(sql=sql, answer=answer(value=3, kind="rate"))).status,
                                 "passed")

    def test_rate_column_alone_passes_and_undeterminable_is_unknown(self):
        self.assertEqual(check("unit_consistency", base_output(sql="SELECT alarm_rate FROM kpi", answer=answer(kind="rate"))).status,
                         "passed")
        only_counts = base_output(sql="SELECT city, COUNT(*) FROM alarms GROUP BY city", answer=answer(kind="rate"))
        self.assertEqual(check("unit_consistency", only_counts).status, "unknown")
        # A rate word inside a string literal or comment is not a rate column.
        sneaky = base_output(sql="SELECT COUNT(*) FROM t WHERE note = 'rate' /* ratio */", answer=answer(kind="rate"))
        self.assertEqual(check("unit_consistency", sneaky).status, "unknown")
        # A division sign inside a string literal or comment is not a division.
        self.assertEqual(check("unit_consistency", base_output(sql="SELECT alarm_rate FROM t -- x / y", answer=answer(kind="rate"))).status,
                         "passed")
        self.assertEqual(check("unit_consistency", base_output(sql="SELECT COUNT(*) FROM t WHERE u = 'a / b'", answer=answer(kind="rate"))).status,
                         "unknown")

    def test_not_a_rate_and_no_expected_unit_is_unknown(self):
        self.assertEqual(check("unit_consistency", base_output(sql="SELECT 1", answer=answer(value=1, kind="count"))).status,
                         "unknown")


class NoTruncationTests(unittest.TestCase):
    def test_limit_below_expected_rows_fails(self):
        result = check("no_truncation", base_output(sql="SELECT * FROM t ORDER BY x LIMIT 5"), {"min_rows": 10})
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.detail["checks"]["limit_size"]["limits"], [5])
        self.assertEqual(check("no_truncation", base_output(sql="SELECT * FROM t LIMIT 10"), {"min_rows": 10}).status, "passed")
        self.assertEqual(check("no_truncation", base_output(sql="SELECT * FROM t LIMIT 10 OFFSET 3"), {"min_rows": 10}).status,
                         "passed")
        self.assertEqual(check("no_truncation", base_output(sql="SELECT * FROM t LIMIT 20, 5"), {"min_rows": 10}).status, "failed")
        self.assertEqual(check("no_truncation", base_output(sql="SELECT * FROM t FETCH FIRST 5 ROWS ONLY"), {"min_rows": 10}).status,
                         "failed")
        self.assertEqual(check("no_truncation", base_output(sql="SELECT * FROM t LIMIT 2"), {"min_rows": 10}).status, "failed")

    def test_gold_row_count_is_the_default_expectation(self):
        sql = "SELECT * FROM t LIMIT 2"
        self.assertEqual(check("no_truncation", base_output(sql=sql), gold={"result": [[1], [2], [3]]}).status, "failed")
        self.assertEqual(check("no_truncation", base_output(sql=sql), gold={"result": [[1], [2]]}).status, "passed")

    def test_no_limit_passes_and_no_expectation_is_unknown(self):
        self.assertEqual(check("no_truncation", base_output(sql="SELECT * FROM t")).status, "passed")
        self.assertEqual(check("no_truncation", base_output(sql="SELECT * FROM t LIMIT 5")).status, "unknown")

    def test_limit_on_aggregate_refused_unless_gold_has_it(self):
        output = base_output(sql="SELECT city, COUNT(*) FROM t GROUP BY city LIMIT 5", answer=answer(value=5, kind="count"))
        self.assertEqual(check("no_truncation", output, gold={"sql": "SELECT city, COUNT(*) FROM t GROUP BY city"}).status, "failed")
        self.assertEqual(check("no_truncation", output, gold={"sql": "SELECT city, COUNT(*) FROM t GROUP BY city LIMIT 5"}).status,
                         "passed")
        self.assertEqual(check("no_truncation", output).status, "failed")  # GROUP BY present: a dropped group is silent
        sanctioned = check("no_truncation", output, {"min_rows": 5}, gold={"sql": "SELECT 1 FROM t GROUP BY city LIMIT 5"})
        self.assertEqual(sanctioned.status, "passed", sanctioned.detail)
        single = base_output(sql="SELECT COUNT(*) FROM t LIMIT 1", answer=answer(value=5, kind="count"))
        self.assertEqual(check("no_truncation", single).status, "unknown")
        self.assertEqual(check("no_truncation", single, gold={"sql": "SELECT COUNT(*) FROM t"}).status, "failed")

    def test_subquery_limit_counts_and_literals_are_ignored(self):
        sneaky = base_output(sql="SELECT * FROM (SELECT * FROM t LIMIT 3) x", answer=answer(kind="table"))
        self.assertEqual(check("no_truncation", sneaky, {"min_rows": 10}).status, "failed")
        literal = base_output(sql="SELECT * FROM t WHERE note = 'no limit 1 please' -- limit 2", answer=answer(kind="table"))
        self.assertEqual(check("no_truncation", literal, {"min_rows": 10}).status, "passed")

    def test_abstention_without_sql_is_unknown(self):
        self.assertEqual(check("no_truncation", base_output(abstained=True)).status, "unknown")


class DetailHygieneTests(unittest.TestCase):
    def test_detail_never_carries_gold_rows(self):
        gold = {"result": [["secret-site", 3]], "sql": "SELECT secret FROM private", "value": 99}
        for name in ALL:
            with self.subTest(check=name):
                output = base_output(sql="SELECT x FROM y LIMIT 1", answer=answer(value=50, unit="%", kind="rate"), query=query())
                detail = run_check(name, task(gold=gold), nlq_trial(output)).detail
                self.assertNotIn("secret", str(detail))
                self.assertNotIn("private", str(detail))


if __name__ == "__main__":
    unittest.main()
