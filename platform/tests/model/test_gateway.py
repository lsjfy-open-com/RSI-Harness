from __future__ import annotations

import json
import os
import threading
import unittest
import unittest.mock
import urllib.error

from rsi_harness.core import BudgetError, ContractError, EvidenceError, ModelError
from rsi_harness.model import Catalog, HttpChatClient, ModelGateway, ModelResponse, TokenBudget, parse_chat_response

IDENTITY = {"name": "m", "fingerprint": "fp1"}


def raw(content="ok", served="m-2026-11", prompt=10, completion=5, calls=None):
    message = {"role": "assistant", "content": content}
    if calls is not None:
        message["tool_calls"] = [{"id": "c1", "type": "function", "function": {"name": "query", "arguments": calls}}]
    return {"model": served, "choices": [{"message": message, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion}}


class FakeClient:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def complete(self, provider_name, messages, tools=None, seed=0, temperature=None, timeout_s=None):
        self.calls.append({"provider_name": provider_name, "messages": messages, "tools": tools, "seed": seed, "temperature": temperature})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


CATALOG = {"m": {"fingerprint": "fp1", "provider_name": "m-2026-11", "served_names": ["m-2026-11"]},
           "n": {"fingerprint": "fp2", "cost_per_mtok": {"prompt": 1.0, "completion": 2.0}}}


def gateway(client, **options):
    options.setdefault("base_backoff_s", 0.0)
    return ModelGateway(client, Catalog(CATALOG), **options)


class ParseTests(unittest.TestCase):
    def test_tool_call_arguments_are_parsed_and_bad_json_is_kept_not_repaired(self):
        response = parse_chat_response(raw(calls='{"sql": "select 1"}'), 0.2, IDENTITY)
        self.assertEqual({"sql": "select 1"}, response.tool_calls[0]["arguments"])
        self.assertEqual("m-2026-11", response.model["served"])
        self.assertEqual({"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}, response.usage)
        broken = parse_chat_response(raw(calls="{not json"), 0.2, IDENTITY)
        self.assertEqual("invalid JSON", broken.tool_calls[0]["arguments"]["_parse_error"])
        self.assertIn("_raw", broken.tool_calls[0]["arguments"])

    def test_malformed_replies_are_model_errors(self):
        for bad in ({}, {"choices": []}, {"choices": [{"message": "x"}]}, {"choices": [{"message": {"content": 3}}]}):
            with self.assertRaises(ModelError):
                parse_chat_response(bad, 0.1, IDENTITY)

    def test_unmeasured_usage_is_none_not_zero(self):
        no_usage = raw()
        del no_usage["usage"]
        self.assertEqual({"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}, parse_chat_response(no_usage, 0.1, IDENTITY).usage)
        negative = raw()
        negative["usage"]["prompt_tokens"] = -1
        self.assertIsNone(parse_chat_response(negative, 0.1, IDENTITY).usage["prompt_tokens"])


class CatalogTests(unittest.TestCase):
    def test_fingerprint_is_mandatory_and_validated(self):
        with self.assertRaises(ContractError):
            Catalog({"m": {}})
        with self.assertRaises(ContractError):
            Catalog({"m": {"fingerprint": " "}})
        with self.assertRaises(ContractError):
            Catalog({})
        with self.assertRaises(ContractError):
            Catalog({"m": {"fingerprint": "x", "served_names": []}})
        with self.assertRaises(ContractError):
            Catalog({"m": {"fingerprint": "x", "cost_per_mtok": {"prompt": -1}}})

    def test_unknown_model_is_refused(self):
        with self.assertRaises(ContractError):
            Catalog(CATALOG).get("latest")


class GatewayTests(unittest.TestCase):
    def test_identity_and_attribution(self):
        client = FakeClient([raw()])
        gw = gateway(client)
        self.assertEqual(IDENTITY, gw.identity("m"))
        response = gw.chat("m", [{"role": "user", "content": "hi"}], tools=[{"type": "function"}], seed=7, temperature=0.0)
        self.assertEqual("m-2026-11", client.calls[0]["provider_name"])
        self.assertEqual(7, client.calls[0]["seed"])
        self.assertEqual([{"type": "function"}], client.calls[0]["tools"])
        self.assertEqual(IDENTITY | {"served": "m-2026-11"}, response.model)
        self.assertEqual({"calls": 1, "retries": 0, "cost": None}, {k: gw.usage()[k] for k in ("calls", "retries", "cost")})

    def test_served_model_outside_pinned_set_is_evidence_error(self):
        gw = gateway(FakeClient([raw(served="m-2026-12")]))
        with self.assertRaises(EvidenceError):
            gw.chat("m", [{"role": "user", "content": "hi"}])
        # The unverified call is not charged.
        self.assertEqual(0, gw.budget.snapshot()["calls"])

    def test_without_a_declared_set_the_served_string_is_recorded_in_the_identity(self):
        gw = gateway(FakeClient([raw(served="n-v3")]))
        response = gw.chat("n", [{"role": "user", "content": "hi"}])
        self.assertEqual("n-v3", response.model["served"])
        self.assertEqual("fp2", response.model["fingerprint"])

    def test_retryable_errors_are_retried_and_non_retryable_are_not(self):
        sleeps = []
        gw = gateway(FakeClient([ModelError("down", retryable=True), ModelError("down", retryable=True), raw()]), sleep=sleeps.append)
        self.assertEqual("ok", gw.chat("m", [{"role": "user", "content": "hi"}]).content)
        self.assertEqual(2, len(sleeps))
        self.assertEqual(2, gw.usage()["retries"])
        with self.assertRaises(ModelError):
            gateway(FakeClient([ModelError("bad request", retryable=False)]), sleep=sleeps.append).chat("m", [{"role": "user", "content": "hi"}])
        self.assertEqual(2, len(sleeps))

    def test_retries_are_bounded(self):
        client = FakeClient([ModelError("down", retryable=True)] * 4)
        with self.assertRaises(ModelError):
            gateway(client, max_attempts=3, sleep=lambda _s: None).chat("m", [{"role": "user", "content": "hi"}])
        self.assertEqual(3, len(client.calls))

    def test_budget_stops_calls_and_records_the_call_that_exceeded(self):
        gw = gateway(FakeClient([raw(prompt=60), raw(prompt=60)]), budget=TokenBudget(max_prompt_tokens=100))
        gw.chat("m", [{"role": "user", "content": "hi"}])
        with self.assertRaises(BudgetError):
            gw.chat("m", [{"role": "user", "content": "hi"}])
        snapshot = gw.budget.snapshot()
        self.assertEqual(2, snapshot["calls"])
        self.assertEqual(120, snapshot["prompt_tokens"])
        with self.assertRaises(BudgetError):
            _second_call()

    def test_cost_and_per_model_accounting_unmeasured_is_not_zero(self):
        unmeasured = raw()
        del unmeasured["usage"]
        gw = gateway(FakeClient([raw(), unmeasured]))
        gw.chat("m", [{"role": "user", "content": "hi"}])
        gw.chat("n", [{"role": "user", "content": "hi"}])
        usage = gw.usage()
        self.assertIsNone(usage["cost"])  # m has no declared price and n had an unmeasured call
        self.assertEqual(0, usage["by_model"]["m"]["unmeasured_calls"])
        self.assertEqual(1, usage["by_model"]["n"]["unmeasured_calls"])
        self.assertIsNone(usage["by_model"]["n"]["prompt_tokens"])
        priced = gateway(FakeClient([raw(prompt=1_000_000, completion=500_000)]))
        priced.chat("n", [{"role": "user", "content": "hi"}])
        self.assertAlmostEqual(2.0, priced.usage()["cost"])

    def test_slot_is_held_exactly_during_the_call(self):
        held = []

        class Slot:
            def __enter__(self):
                held.append(True)

            def __exit__(self, *exc):
                held.append(False)

        gw = gateway(FakeClient([raw()]), slot=Slot)
        gw.chat("m", [{"role": "user", "content": "hi"}])
        self.assertEqual([True, False], held)

    def test_bad_requests_are_contract_errors_before_any_call(self):
        client = FakeClient([raw()])
        gw = gateway(client)
        for bad in ([], "x", [{}], [{"role": "user", "content": "hi"}] * 0):
            with self.assertRaises(ContractError):
                gw.chat("m", bad)
        with self.assertRaises(ContractError):
            gw.chat("m", [{"role": "user", "content": "hi"}], tools={})
        self.assertEqual([], client.calls)

    def test_thread_safety_of_counters(self):
        client = FakeClient([raw() for _ in range(64)])
        gw = gateway(client)

        def work():
            for _ in range(8):
                gw.chat("m", [{"role": "user", "content": "hi"}])

        threads = [threading.Thread(target=work) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(64, gw.usage()["calls"])
        self.assertEqual(960, gw.budget.snapshot()["total_tokens"])


def _second_call():
    gw = gateway(FakeClient([raw(), raw()]), budget=TokenBudget(max_calls=1))
    gw.chat("m", [{"role": "user", "content": "hi"}])
    return gw.chat("m", [{"role": "user", "content": "hi"}])


class TokenBudgetTests(unittest.TestCase):
    def test_validation(self):
        for bad in ({"max_calls": 0}, {"max_calls": True}, {"max_prompt_tokens": -1}):
            with self.assertRaises(ContractError):
                TokenBudget(**bad)

    def test_unmeasured_calls_are_counted_separately(self):
        budget = TokenBudget()
        budget.charge({})
        budget.charge({"prompt_tokens": 3, "completion_tokens": 4})
        snapshot = budget.snapshot()
        self.assertEqual((2, 1, 3, 4, 7), (snapshot["calls"], snapshot["unmeasured_calls"], snapshot["prompt_tokens"],
                                          snapshot["completion_tokens"], snapshot["total_tokens"]))


class HttpChatClientTests(unittest.TestCase):
    def client(self, reply, **options):
        seen = {}

        def urlopen(request, timeout):
            seen["body"] = json.loads(request.data)
            seen["headers"] = dict(request.header_items())
            seen["timeout"] = timeout
            if isinstance(reply, Exception):
                raise reply
            return reply if isinstance(reply, bytes) else json.dumps(reply).encode("utf-8")

        return HttpChatClient("http://pool.internal/v1/", **options, urlopen=urlopen), seen

    def test_request_shape(self):
        client, seen = self.client(raw())
        out = client.complete("m-2026-11", [{"role": "user", "content": "hi"}], tools=[{"type": "function"}], seed=7, temperature=0.0, timeout_s=5)
        self.assertEqual("ok", out["choices"][0]["message"]["content"])
        self.assertEqual("m-2026-11", seen["body"]["model"])
        self.assertEqual(7, seen["body"]["seed"])
        self.assertEqual(0.0, seen["body"]["temperature"])
        self.assertFalse(seen["body"]["stream"])
        self.assertEqual(5, seen["timeout"])
        self.assertNotIn("Authorization", seen["headers"])

    def test_key_goes_in_header_only(self):
        client, seen = self.client(raw(), api_key="secret-key")
        client.complete("m-2026-11", [{"role": "user", "content": "hi"}])
        self.assertEqual("Bearer secret-key", seen["headers"]["Authorization"])
        client, _ = self.client(urllib.error.HTTPError("http://x", 401, "unauthorized", None, None), api_key="secret-key")
        with self.assertRaises(ModelError) as caught:
            client.complete("m-2026-11", [{"role": "user", "content": "hi"}])
        self.assertNotIn("secret-key", str(caught.exception))
        self.assertFalse(caught.exception.retryable)

    def test_retryable_classification(self):
        for status, retryable in ((429, True), (503, True), (400, False), (404, False)):
            client, _ = self.client(urllib.error.HTTPError("http://x", status, "err", None, None))
            with self.assertRaises(ModelError) as caught:
                client.complete("m-2026-11", [{"role": "user", "content": "hi"}])
            self.assertEqual(retryable, caught.exception.retryable, status)
        client, _ = self.client(urllib.error.URLError("no route"))
        with self.assertRaises(ModelError) as caught:
            client.complete("m-2026-11", [{"role": "user", "content": "hi"}])
        self.assertTrue(caught.exception.retryable)
        client, _ = self.client(b"<html>")
        with self.assertRaises(ModelError) as caught:
            client.complete("m-2026-11", [{"role": "user", "content": "hi"}])
        self.assertFalse(caught.exception.retryable)

    def test_endpoint_validation(self):
        with self.assertRaises(ContractError):
            HttpChatClient("pool.internal:8000")
        with self.assertRaises(ContractError):
            HttpChatClient("http://x", timeout_s=0)
        self.assertEqual("需节点验证", HttpChatClient.STATE)

    def test_end_to_end_through_gateway(self):
        client, _ = self.client(raw(calls='{"q": 1}'))
        response = ModelGateway(client, Catalog(CATALOG)).chat("m", [{"role": "user", "content": "hi"}], seed=1)
        self.assertIsInstance(response, ModelResponse)
        self.assertEqual({"q": 1}, response.tool_calls[0]["arguments"])


class FromEnvTests(unittest.TestCase):
    """The constructor a real node calls first. It had no caller in the tests and was missing an import."""

    def test_from_env_reads_the_endpoint_and_key_and_refuses_without_an_endpoint(self):
        from rsi_harness.model.gateway import HttpChatClient

        with unittest.mock.patch.dict(os.environ, {"RSI_TEST_ENDPOINT": "http://127.0.0.1:9/v1", "RSI_TEST_KEY": "k"}):
            client = HttpChatClient.from_env("RSI_TEST_ENDPOINT", "RSI_TEST_KEY")
            self.assertEqual(("http://127.0.0.1:9/v1", "k"), (client.endpoint, client._api_key))
        with unittest.mock.patch.dict(os.environ, {"RSI_TEST_ENDPOINT": "http://127.0.0.1:9/v1"}):
            os.environ.pop("RSI_TEST_KEY", None)
            self.assertIsNone(HttpChatClient.from_env("RSI_TEST_ENDPOINT", "RSI_TEST_KEY")._api_key)
        with unittest.mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("RSI_TEST_ENDPOINT", None)
            with self.assertRaises(ContractError) as caught:
                HttpChatClient.from_env("RSI_TEST_ENDPOINT", "RSI_TEST_KEY")
            self.assertIn("RSI_TEST_ENDPOINT", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
