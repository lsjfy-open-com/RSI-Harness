#!/usr/bin/env python3
"""Read-only guard tests and agent-loop tests with a scripted fake model client."""
from __future__ import annotations

import json
import unittest

from rsi_harness.core import ContractError
from rsi_harness.core.errors import BudgetError, ModelError, SandboxError
from rsi_harness.core.io import digest_file
from rsi_harness.workloads.telecom_nlq import QueryError, ReadOnlyDB, evaluate, failure_tags, infer_query, load_harness, make_output, run_agent
from rsi_harness.workloads.telecom_nlq.harness import parse_harness
from rsi_harness.workloads.telecom_nlq.workload import TelecomNlqWorkload
from tests.workloads.helpers import ScriptedClient, baseline_harness, call, gold_client, small_db, small_tasks

OUTPUT_KEYS = {"sql", "columns", "rows", "answer", "abstained", "clarification", "error", "query"}
EVENT_KEYS = {"step", "kind", "tool", "arguments", "result", "error", "latency_s", "tokens"}
BAD_STATEMENTS = (
    "INSERT INTO alarm VALUES ('x','y','z','w','1',1,'vendorA','2026-10-01 00:00:00',NULL)",
    "UPDATE alarm SET severity = 1",
    "DELETE FROM alarm",
    "REPLACE INTO cm_city VALUES ('CT99','P01','x')",
    "ATTACH DATABASE '/tmp/tnlq-attach.sqlite' AS x",
    "DETACH DATABASE main",
    "PRAGMA journal_mode = OFF",
    "CREATE TABLE t (x INTEGER)",
    "CREATE TEMP TABLE t (x INTEGER)",
    "DROP TABLE alarm",
    "CREATE VIEW v AS SELECT 1",
    "WITH x AS (SELECT 1) INSERT INTO cm_city VALUES ('CT98','P01','x')",
    "WITH x AS (SELECT 1) DELETE FROM alarm",
    "WITH x AS (SELECT 1) UPDATE alarm SET severity = 1",
    "SELECT 1; SELECT 2",
    "SELECT 1 -- comment\n; SELECT 2",
    "/* c */ DELETE FROM alarm",
    "EXPLAIN SELECT 1",
    "VACUUM",
    "BEGIN",
    "SELECT * FROM faults",
    "SELECT root_cause FROM faults WHERE kind = 'incident'",
    "SELECT * FROM x_alarm_codes",
    "SELECT value FROM x_meta",
    "SELECT name FROM sqlite_master",
    "SELECT sql FROM sqlite_master WHERE name = 'faults'",
    "SELECT load_extension('/tmp/x')",
    "SELECT randomblob(1000000)",
    "SELECT writefile('/tmp/x', 'y')",
    "SELECT a.alarm_id, f.root_cause FROM alarm a JOIN faults f ON f.cell_id = a.cell_id",
    "SELECT * FROM kpi_a; INSERT INTO kpi_a SELECT * FROM kpi_a",
)


class TestReadOnlyGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db_path = small_db()

    def test_select_works(self):
        with ReadOnlyDB(self.db_path) as db:
            result = db.execute("SELECT COUNT(*) AS n FROM alarm")
        self.assertEqual(result["columns"], ["n"])
        self.assertEqual(result["row_count"], 1)
        self.assertFalse(result["truncated"])

    def test_writes_and_hidden_tables_are_rejected(self):
        before = digest_file(self.db_path)
        with ReadOnlyDB(self.db_path) as db:
            for sql in BAD_STATEMENTS:
                with self.assertRaises(QueryError, msg=sql):
                    db.execute(sql)
        self.assertEqual(digest_file(self.db_path), before, "the database file must not change")
        self.assertEqual(digest_file(self.db_path), digest_file(self.db_path))

    def test_row_cap_and_truncation_flag(self):
        with ReadOnlyDB(self.db_path, max_rows=7) as db:
            result = db.execute("SELECT cell_id FROM kpi_a", limit=3)
            self.assertEqual(result["row_count"], 3)
            self.assertTrue(result["truncated"])
            result = db.execute("SELECT cell_id FROM kpi_a")
            self.assertEqual(result["row_count"], 7)
            self.assertTrue(result["truncated"])
            result = db.execute("SELECT cell_id FROM kpi_a LIMIT 2")
            self.assertEqual(result["row_count"], 2)
            self.assertFalse(result["truncated"])

    def test_statement_timeout(self):
        heavy = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 200000000) SELECT sum(x) FROM c"
        with ReadOnlyDB(self.db_path, timeout_s=0.05) as db:
            with self.assertRaises(QueryError) as ctx:
                db.execute(heavy)
        self.assertIn("timeout", str(ctx.exception))

    def test_missing_file_is_refused(self):
        with self.assertRaises(QueryError):
            ReadOnlyDB("/nonexistent/telecom.sqlite")


class TestAgentLoop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db_path = small_db()
        cls.harness = baseline_harness()
        cls.tasks = small_tasks()

    def _task(self, template):
        return next(t for t in self.tasks if t.meta["template"] == template and t.gold["sql"])

    def test_gold_submitting_client_scores_one_on_every_template(self):
        for template in sorted({t.meta["template"] for t in self.tasks}):
            task = next(t for t in self.tasks if t.meta["template"] == template and t.split == "train")
            client = gold_client(task)
            trace, output = run_agent(task.input, self.db_path, self.harness, client, model="fake", seed=0)
            self.assertEqual(set(output), OUTPUT_KEYS, template)
            self.assertEqual(set(output["answer"]), {"value", "unit", "kind"})
            self.assertEqual(set(output["query"]), {"time_window", "grain", "scope"})
            self.assertTrue(all(set(event) == EVENT_KEYS for event in trace), template)
            self.assertEqual([e["kind"] for e in trace][:2], ["model", "tool"])
            self.assertIsNone(output["error"], template)
            scores = evaluate(task, output, self.db_path)
            self.assertEqual(scores["score"], 1.0, template)
            self.assertEqual(failure_tags(task, output, trace), [], template)
            expected = task.meta["expected"]
            self.assertEqual(output["abstained"], bool(expected.get("abstain")), template)
            if expected.get("abstain"):
                continue  # no window or scope to compare on clarification tasks
            self.assertEqual(output["query"]["time_window"], expected["time_window"], template)
            self.assertEqual(output["query"]["scope"], expected["scope"], template)
            if expected["grain"]:
                self.assertEqual(output["query"]["grain"], expected["grain"], template)
            self.assertEqual(client.calls[0]["model"], "fake")
            self.assertIn("schema", [t["function"]["name"] for t in client.calls[0]["tools"]])
            system = client.calls[0]["messages"][0]["content"]
            self.assertIn("掉线率", system, "the harness knowledge must be visible to the model")
            self.assertNotIn("root_cause", system)
            self.assertNotIn(task.gold["sql"], system, "gold must never be shown")

    def test_tool_errors_are_fed_back_to_the_model(self):
        task = self._task("alarm_count_city")
        client = ScriptedClient([
            {"tool_calls": [call("query", {"sql": "SELECT nope FROM alarm"}, "c1")]},
            {"tool_calls": [call("query", {"sql": "SELECT * FROM faults"}, "c2")]},
            {"tool_calls": [call("query", {"sql": task.gold["sql"]}, "c3")]},
            {"tool_calls": [call("submit", {"answer_json": {"sql": task.gold["sql"], "answer": {"value": task.gold["value"], "kind": "count", "unit": "条"}}}, "c4")]},
        ])
        trace, output = run_agent(task.input, self.db_path, self.harness, client)
        self.assertIn("no such column", client.calls[1]["messages"][-1]["content"])
        self.assertIn("not authorized", client.calls[2]["messages"][-1]["content"])
        self.assertEqual(output["answer"]["value"], task.gold["value"])
        self.assertEqual(trace[1]["error"], trace[1]["result"]["error"])
        self.assertEqual(trace[3]["error"], trace[3]["result"]["error"])
        self.assertIsNone(trace[5]["error"])
        self.assertIsNone(trace[7]["error"])

    def test_rejected_submit_keeps_the_loop_going(self):
        task = self._task("ticket_count_city")
        client = ScriptedClient([
            {"tool_calls": [call("submit", {"answer_json": {"sql": "SELECT 1", "answer": {"kind": "guess"}}}, "c1")]},
            {"tool_calls": [call("submit", {"answer_json": {"sql": "SELECT nope", "answer": {"kind": "count"}}}, "c2")]},
            {"tool_calls": [call("submit", {"answer_json": {"sql": task.gold["sql"], "answer": {"value": task.gold["value"], "kind": "count"}}}, "c3")]},
        ])
        _trace, output = run_agent(task.input, self.db_path, self.harness, client)
        self.assertIn("answer.kind", client.calls[1]["messages"][-1]["content"])
        self.assertIn("submit sql failed", client.calls[2]["messages"][-1]["content"])
        self.assertEqual(output["answer"]["value"], task.gold["value"])

    def test_ask_user_finishes_with_abstention(self):
        client = ScriptedClient([
            {"tool_calls": [call("query", {"sql": "SELECT COUNT(*) FROM alarm WHERE start_time >= '2026-10-01 00:00:00' AND start_time < '2026-10-02 00:00:00'"}, "c1")]},
            {"tool_calls": [call("ask_user", {"clarification": "请问要查哪一天、哪个城市？"}, "c2")]},
        ])
        _trace, output = run_agent({"question": "告警总数是多少？"}, self.db_path, self.harness, client)
        self.assertTrue(output["abstained"])
        self.assertEqual(output["clarification"], "请问要查哪一天、哪个城市？")
        self.assertIsNone(output["sql"])
        self.assertEqual(output["query"]["time_window"]["start"], "2026-10-01 00:00:00")
        self.assertEqual(output["query"]["scope"], {"level": "province", "ids": ["P01"]})
        empty = ScriptedClient([{"tool_calls": [call("ask_user", {"clarification": "  "}, "c1")]},
                                {"tool_calls": [call("ask_user", {"clarification": "哪一天？"}, "c2")]}])
        _trace, output = run_agent({"question": "告警总数是多少？"}, self.db_path, self.harness, empty)
        self.assertTrue(output["abstained"])

    def test_transport_error_sets_output_error(self):
        client = ScriptedClient([RuntimeError("connection reset")])
        trace, output = run_agent({"question": "q"}, self.db_path, self.harness, client)
        self.assertEqual(output["error"], "model_error: RuntimeError")
        self.assertEqual(trace[-1]["kind"], "model")
        self.assertEqual(trace[-1]["error"], "model_error: RuntimeError")
        self.assertEqual(set(output), OUTPUT_KEYS)
        mid = ScriptedClient([
            {"tool_calls": [call("query", {"sql": "SELECT 1 AS x"}, "c1")]},
            ConnectionError("dropped"),
        ])
        trace, output = run_agent({"question": "q"}, self.db_path, self.harness, mid)
        self.assertEqual(output["error"], "model_error: ConnectionError")
        self.assertIsNone(output["answer"]["value"])

    def test_controlled_harness_errors_propagate_for_the_runner(self):
        """D11: a ModelError / SandboxError / BudgetError from the client is an infrastructure
        failure and must not come back as a scored agent output."""
        task = self._task("alarm_count_city")
        for exc in (ModelError("model service unreachable", retryable=True), SandboxError("no sandbox"), BudgetError("budget")):
            with self.assertRaises(type(exc)):
                run_agent(task.input, self.db_path, self.harness, ScriptedClient([exc]))
        with self.assertRaises(BudgetError):
            TelecomNlqWorkload(self.db_path).run(task, TelecomNlqWorkload.baseline_files(), ScriptedClient([BudgetError("x")]))

    def test_budget_exhaustion_and_missing_tool_calls(self):
        looping = ScriptedClient([{"tool_calls": [call("query", {"sql": f"SELECT {i} AS x"}, f"c{i}")]} for i in range(20)])
        trace, output = run_agent({"question": "q"}, self.db_path, self.harness, looping, max_steps=4)
        self.assertEqual(output["error"], "max_steps_exceeded")
        self.assertEqual(len([e for e in trace if e["kind"] == "model"]), 4)
        self.assertLessEqual(len(looping.calls), 4)
        talker = ScriptedClient([{"content": "我觉得答案是 5。"}, {"content": "答案是 5。"}])
        trace, output = run_agent({"question": "q"}, self.db_path, self.harness, talker)
        self.assertEqual(output["error"], "no_tool_call")
        self.assertEqual(output["answer"]["value"], None)
        tiny = ScriptedClient([{"content": None}])
        _trace, output = run_agent({"question": "q"}, self.db_path, self.harness, tiny)
        self.assertEqual(output["error"], "no_tool_call")

    def test_text_json_answer_is_accepted_as_submit(self):
        task = self._task("alarm_count_city")
        payload = {"sql": task.gold["sql"], "answer": {"value": task.gold["value"], "kind": "count", "unit": "条"}}
        client = ScriptedClient([{"content": "结果如下：\n" + json.dumps(payload, ensure_ascii=False)}])
        _trace, output = run_agent(task.input, self.db_path, self.harness, client)
        self.assertIsNone(output["error"])
        self.assertEqual(output["answer"]["value"], task.gold["value"])
        self.assertEqual(evaluate(task, output, self.db_path)["score"], 1.0)

    def test_harness_config_caps_steps_and_rows(self):
        files = dict(TelecomNlqWorkload.baseline_files())
        files["config.json"] = json.dumps({"max_steps": 2, "row_limit": 3, "query_timeout_s": 5})
        harness = parse_harness(files)
        client = ScriptedClient([{"tool_calls": [call("query", {"sql": "SELECT cell_id FROM kpi_a"}, "c1")]},
                                 {"tool_calls": [call("query", {"sql": "SELECT cell_id FROM kpi_a"}, "c2")]},
                                 {"tool_calls": [call("query", {"sql": "SELECT cell_id FROM kpi_a"}, "c3")]}])
        trace, output = run_agent({"question": "q"}, self.db_path, harness, client, max_steps=12)
        self.assertEqual(output["error"], "max_steps_exceeded")
        self.assertEqual(len(client.calls), 2)
        self.assertTrue(trace[1]["result"]["truncated"])
        self.assertLessEqual(trace[1]["result"]["row_count"], 3)

    def test_disabled_tools_are_refused(self):
        files = dict(TelecomNlqWorkload.baseline_files())
        files["tools.json"] = json.dumps({"enabled": ["query", "submit"]})
        harness = parse_harness(files)
        client = ScriptedClient([{"tool_calls": [call("query", {"sql": "SELECT 1 AS x"}, f"c{i}")]} for i in range(12)])
        client.steps[0] = {"tool_calls": [call("schema", {}, "c1"), call("ask_user", {"clarification": "x"}, "c2")]}
        client.steps[1] = {"tool_calls": [call("query", {"sql": "SELECT 1 AS x"}, "c3")]}
        trace, output = run_agent({"question": "q"}, self.db_path, harness, client)
        self.assertEqual(trace[1]["result"]["error"], "tool schema is not enabled")
        self.assertEqual(trace[2]["result"]["error"], "tool ask_user is not enabled")
        self.assertEqual([t["function"]["name"] for t in client.calls[0]["tools"]], ["query", "submit"])
        self.assertEqual(output["error"], "max_steps_exceeded")
        files["tools.json"] = json.dumps({"enabled": ["query"]})
        with self.assertRaises(ContractError):
            parse_harness(files)
        files["tools.json"] = json.dumps({"enabled": ["query", "drop_table"]})
        with self.assertRaises(ContractError):
            parse_harness(files)

    def test_trace_sink_and_invalid_inputs(self):
        sink = []
        client = ScriptedClient([{"tool_calls": [call("query", {"sql": "SELECT 1 AS x"}, "c1")]},
                                 {"tool_calls": [call("submit", {"answer_json": {"answer": {"kind": "count", "value": 1}}}, "c2")]}])
        trace, output = run_agent({"question": "q"}, self.db_path, self.harness, client, trace_sink=sink)
        self.assertEqual(sink, trace)
        self.assertEqual(output["answer"]["value"], 1)
        self.assertEqual(output["rows"], [[1]])
        with self.assertRaises(ValueError):
            run_agent({"question": ""}, self.db_path, self.harness, client)
        with self.assertRaises(ValueError):
            run_agent({"question": "q"}, self.db_path, self.harness, object())
        seen = []
        run_agent({"question": "q"}, self.db_path, self.harness, ScriptedClient(
            [{"tool_calls": [call("submit", {"answer_json": {"answer": {"kind": "count", "value": 1}}}, "c1")]}]), trace_sink=seen.append)
        self.assertEqual(len(seen), 2)

    def test_value_types_follow_answer_kind(self):
        task = self._task("topn_boards")
        payload = {"sql": task.gold["sql"], "answer": {"value": task.gold["value"], "kind": "topn"}}
        client = ScriptedClient([{"tool_calls": [call("submit", {"answer_json": payload}, "c1")]}])
        _trace, output = run_agent(task.input, self.db_path, self.harness, client)
        self.assertIsInstance(output["answer"]["value"], list)
        self.assertEqual(output["answer"]["value"], task.gold["value"])
        task = self._task("alarm_count_city")
        payload = {"sql": task.gold["sql"], "answer": {"kind": "count"}}
        client = ScriptedClient([{"tool_calls": [call("submit", {"answer_json": payload}, "c1")]}])
        _trace, output = run_agent(task.input, self.db_path, self.harness, client)
        self.assertIsInstance(output["answer"]["value"], int)
        self.assertEqual(output["answer"]["value"], task.gold["value"])
        payload = {"sql": task.gold["sql"], "answer": {"value": "12", "kind": "count"}}
        client = ScriptedClient([{"tool_calls": [call("submit", {"answer_json": payload}, "c1")]}])
        _trace, output = run_agent(task.input, self.db_path, self.harness, client)
        self.assertEqual(output["answer"]["value"], 12)

    def test_infer_query(self):
        names = {"province": {"P01": "P01"}, "city": {"CT01": "CT01", "城市1": "CT01"}, "site": {"ST003": "ST003", "站点003": "ST003"},
                 "ne": {}, "board": {}, "cell": {}}
        sql = ("SELECT substr(k.period_start, 1, 13) FROM kpi_a k JOIN cm_site s ON s.site_id = k.cell_id "
               "WHERE s.city_name = '城市1' AND s.site_id = 'ST003' AND k.period_start >= '2026-10-03 08:00:00' AND k.period_start < '2026-10-03 12:00:00'")
        query = infer_query(sql, names)
        self.assertEqual(query, {"time_window": {"start": "2026-10-03 08:00:00", "end": "2026-10-03 12:00:00"},
                                 "grain": "hour", "scope": {"level": "site", "ids": ["ST003"]}})
        self.assertEqual(infer_query("SELECT COUNT(*) FROM alarm WHERE start_time >= '2026-10-03' AND start_time < '2026-10-04'", names),
                         {"time_window": {"start": "2026-10-03 00:00:00", "end": "2026-10-04 00:00:00"}, "grain": None,
                          "scope": {"level": "province", "ids": ["P01"]}})
        self.assertEqual(infer_query("SELECT 1", names)["time_window"], None)
        self.assertIsNone(infer_query(None, names)["time_window"])
        output = make_output()
        self.assertEqual(output["answer"], {"value": None, "unit": None, "kind": None})
        self.assertIsNone(output["query"]["scope"]["ids"])


if __name__ == "__main__":
    unittest.main()
