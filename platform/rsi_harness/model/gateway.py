#!/usr/bin/env python3
"""Model pool gateway: pinned identities, budgets, accounting.

What this module guarantees:
- every call is attributed to a (name, fingerprint) identity declared in the catalog;
- a provider that serves a model outside the declared set fails the call with EvidenceError;
- tokens and cost are accounted per call; unmeasured usage is reported as such, never as 0;
- limits (tokens, calls, concurrency) are enforced before and after every call.

What it does not guarantee: that a fingerprint describes the weights. A fingerprint is an
operator declaration (a digest, a build date, a deployment tag). Nothing here can detect a
silent provider-side upgrade, except through the served-model string when the provider
reports one and the catalog declares the accepted set.

`HttpChatClient` speaks the OpenAI-compatible chat-completions wire format with stdlib only.
It has never been run against a real model service here: STATE = "需节点验证".
"""
from __future__ import annotations

from dataclasses import dataclass, field
import http.client
import json
import os
import random
import threading
import time
import urllib.error
import urllib.request

from ..core.errors import BudgetError, ContractError, EvidenceError, ModelError

_RETRYABLE_STATUS = {408, 409, 425, 429}


def _count(value):
    """A non-negative integer token count, or None when not measured."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


@dataclass(frozen=True)
class ModelResponse:
    """Normalised reply. `model` is {name, fingerprint, served}. `served` is what the
    provider reported, or None when it reported nothing."""

    content: str | None
    tool_calls: list
    usage: dict
    model: dict
    latency_s: float
    finish_reason: str | None = None


def parse_chat_response(raw, latency_s: float, identity: dict) -> ModelResponse:
    """OpenAI-compatible response dict -> ModelResponse. Malformed replies are ModelError (not retryable)."""
    if not isinstance(raw, dict) or not isinstance(raw.get("choices"), list) or not raw["choices"]:
        raise ModelError("malformed chat response: no choices")
    choice = raw["choices"][0]
    message = choice.get("message") if isinstance(choice, dict) else None
    if not isinstance(message, dict):
        raise ModelError("malformed chat response: no message")
    content = message.get("content")
    if content is not None and not isinstance(content, str):
        raise ModelError("malformed chat response: content is not a string")
    calls = []
    for item in message.get("tool_calls") or []:
        function = item.get("function") if isinstance(item, dict) else None
        if not isinstance(function, dict) or not isinstance(function.get("name"), str):
            raise ModelError("malformed chat response: bad tool call")
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except ValueError:
                # Keep the raw text so the caller can show the model its own mistake; never auto-repair.
                arguments = {"_raw": arguments, "_parse_error": "invalid JSON"}
        if not isinstance(arguments, dict):
            arguments = {"_raw": arguments, "_parse_error": "arguments is not an object"}
        calls.append({"id": item.get("id"), "name": function["name"], "arguments": arguments})
    served = raw.get("model")
    identity = dict(identity)
    identity["served"] = served if isinstance(served, str) and served else None
    usage_raw = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
    prompt, completion = _count(usage_raw.get("prompt_tokens")), _count(usage_raw.get("completion_tokens"))
    usage = {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": _count(usage_raw.get("total_tokens"))}
    if usage["total_tokens"] is None and prompt is not None and completion is not None:
        usage["total_tokens"] = prompt + completion
    return ModelResponse(content, calls, usage, identity, latency_s, choice.get("finish_reason") if isinstance(choice.get("finish_reason"), str) else None)


@dataclass
class TokenBudget:
    """Hard limits. None means unlimited. `charge` records first and then raises, so the
    accounting after a BudgetError is complete."""

    max_calls: int | None = None
    max_prompt_tokens: int | None = None
    max_completion_tokens: int | None = None
    max_total_tokens: int | None = None
    calls: int = 0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    unmeasured_calls: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def __post_init__(self):
        for name in ("max_calls", "max_prompt_tokens", "max_completion_tokens", "max_total_tokens"):
            value = getattr(self, name)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 1):
                raise ContractError("token budget " + name + " must be a positive integer or null")

    def _exceeded(self) -> str | None:
        if self.max_calls is not None and self.calls >= self.max_calls:
            return "max_calls"
        for name, current in (("max_prompt_tokens", self.prompt_tokens), ("max_completion_tokens", self.completion_tokens),
                              ("max_total_tokens", self.total_tokens)):
            limit = getattr(self, name)
            if limit is not None and current is not None and current > limit:
                return name
        return None

    def check(self):
        """Raise BudgetError if no further call can be made."""
        with self._lock:
            exceeded = self._exceeded()
        if exceeded:
            raise BudgetError("model budget exhausted: " + exceeded)

    def charge(self, usage: dict):
        with self._lock:
            self.calls += 1
            prompt, completion = _count(usage.get("prompt_tokens")), _count(usage.get("completion_tokens"))
            total = _count(usage.get("total_tokens"))
            if total is None and prompt is not None and completion is not None:
                total = prompt + completion
            if prompt is None and completion is None and total is None:
                self.unmeasured_calls += 1
            if prompt is not None:
                self.prompt_tokens = (self.prompt_tokens or 0) + prompt
            if completion is not None:
                self.completion_tokens = (self.completion_tokens or 0) + completion
            if total is not None:
                self.total_tokens = (self.total_tokens or 0) + total
            exceeded = self._exceeded()
        if exceeded:
            raise BudgetError("model budget exhausted: " + exceeded)

    def snapshot(self) -> dict:
        with self._lock:
            return {"calls": self.calls, "prompt_tokens": self.prompt_tokens, "completion_tokens": self.completion_tokens,
                    "total_tokens": self.total_tokens, "unmeasured_calls": self.unmeasured_calls,
                    "limits": {"max_calls": self.max_calls, "max_prompt_tokens": self.max_prompt_tokens,
                               "max_completion_tokens": self.max_completion_tokens, "max_total_tokens": self.max_total_tokens}}


@dataclass(frozen=True)
class CatalogEntry:
    name: str
    fingerprint: str
    provider_name: str
    served_names: tuple | None
    cost_per_mtok: dict | None


class Catalog:
    """Declared model pool: name -> {fingerprint (required), provider_name, served_names, cost_per_mtok}."""

    def __init__(self, entries: dict):
        if not isinstance(entries, dict) or not entries:
            raise ContractError("model catalog must be a non-empty object")
        self._entries = {}
        for name, raw in entries.items():
            if not isinstance(name, str) or not name or not isinstance(raw, dict):
                raise ContractError("catalog entries must map a model name to an object")
            fingerprint = raw.get("fingerprint")
            if not isinstance(fingerprint, str) or not fingerprint.strip():
                raise ContractError("catalog entry " + name + " needs a fingerprint (a pinned version identity)")
            served = raw.get("served_names")
            if served is not None and (not isinstance(served, list) or not served or not all(isinstance(s, str) for s in served)):
                raise ContractError("catalog entry " + name + " served_names must be a non-empty list of strings")
            cost = raw.get("cost_per_mtok")
            if cost is not None:
                if not isinstance(cost, dict) or set(cost) - {"prompt", "completion"}:
                    raise ContractError("catalog entry " + name + " cost_per_mtok must only have prompt / completion")
                for key, value in cost.items():
                    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                        raise ContractError("catalog entry " + name + " cost_per_mtok values must be non-negative numbers")
            self._entries[name] = CatalogEntry(name, fingerprint, raw.get("provider_name") or name,
                                               tuple(served) if served is not None else None, dict(cost) if cost else None)

    def get(self, name: str) -> CatalogEntry:
        try:
            return self._entries[name]
        except KeyError:
            raise ContractError("model is not in the catalog: " + str(name)) from None

    def names(self) -> list:
        return sorted(self._entries)


def _cost(entry: CatalogEntry, usage: dict):
    if not entry.cost_per_mtok:
        return None
    prompt, completion = _count(usage.get("prompt_tokens")), _count(usage.get("completion_tokens"))
    parts = []
    for key, count in (("prompt", prompt), ("completion", completion)):
        rate = entry.cost_per_mtok.get(key)
        if rate is None:
            continue
        if count is None:
            return None
        parts.append(count / 1e6 * rate)
    return sum(parts)


class ModelGateway:
    """The only object rollouts use to talk to models.

    `client` is any object with `complete(provider_name, messages, tools, seed, temperature, timeout_s) -> dict`.
    `slot` is an optional callable returning a context manager that holds a model-pool
    concurrency slot (e.g. `fleet.model_slot`).
    """

    def __init__(self, client, catalog: Catalog, budget: TokenBudget | None = None, slot=None, max_attempts: int = 4,
                 base_backoff_s: float = 0.5, rng: random.Random | None = None, sleep=time.sleep, clock=time.monotonic):
        if isinstance(catalog, dict):
            catalog = Catalog(catalog)
        if not isinstance(catalog, Catalog):
            raise ContractError("gateway needs a Catalog")
        if max_attempts < 1:
            raise ContractError("gateway max_attempts must be >= 1")
        self.client = client
        self.catalog = catalog
        self.budget = budget or TokenBudget()
        self._slot = slot
        self._max_attempts = max_attempts
        self._base_backoff_s = base_backoff_s
        self._rng = rng or random.Random(0)
        self._sleep = sleep
        self._clock = clock
        self._lock = threading.Lock()
        self._calls = 0
        self._retries = 0
        self._cost = 0.0
        self._cost_known = True
        self._by_model: dict = {}

    def identity(self, model: str) -> dict:
        entry = self.catalog.get(model)
        return {"name": entry.name, "fingerprint": entry.fingerprint}

    def chat(self, model: str, messages: list, tools: list | None = None, seed: int = 0, temperature: float | None = None,
             timeout_s: float | None = None) -> ModelResponse:
        entry = self.catalog.get(model)
        if not isinstance(messages, list) or not messages:
            raise ContractError("messages must be a non-empty list")
        for message in messages:
            if not isinstance(message, dict) or not isinstance(message.get("role"), str):
                raise ContractError("every message must be an object with a string role")
        if tools is not None and not isinstance(tools, list):
            raise ContractError("tools must be a list or null")
        self.budget.check()
        attempt = 0
        try:
            for attempt in range(self._max_attempts):
                started = self._clock()
                try:
                    if self._slot is not None:
                        with self._slot():
                            raw = self.client.complete(entry.provider_name, messages, tools=tools, seed=seed, temperature=temperature,
                                                       timeout_s=timeout_s)
                    else:
                        raw = self.client.complete(entry.provider_name, messages, tools=tools, seed=seed, temperature=temperature,
                                                   timeout_s=timeout_s)
                    latency = self._clock() - started
                except ModelError as exc:
                    if not exc.retryable or attempt == self._max_attempts - 1:
                        raise
                    self._sleep(self._base_backoff_s * (2 ** attempt) + self._rng.uniform(0, self._base_backoff_s))
                    continue
                served = raw.get("model") if isinstance(raw, dict) else None
                if entry.served_names is not None:
                    if not isinstance(served, str) or served not in entry.served_names:
                        raise EvidenceError("provider served a model outside the pinned set for " + model + ": " + repr(served))
                response = parse_chat_response(raw, latency, {"name": entry.name, "fingerprint": entry.fingerprint})
                self._record(entry, response.usage)
                self.budget.charge(response.usage)
                return response
        finally:
            # Count the attempts that had to be repeated, whatever the outcome of the call.
            with self._lock:
                self._retries += attempt
        raise ModelError("unreachable")  # pragma: no cover

    def _record(self, entry: CatalogEntry, usage: dict):
        cost = _cost(entry, usage)
        with self._lock:
            self._calls += 1
            if cost is None:
                self._cost_known = False
            else:
                self._cost += cost
            bucket = self._by_model.setdefault(entry.name, {"calls": 0, "prompt_tokens": None, "completion_tokens": None, "unmeasured_calls": 0})
            bucket["calls"] += 1
            prompt, completion = _count(usage.get("prompt_tokens")), _count(usage.get("completion_tokens"))
            if prompt is None and completion is None:
                bucket["unmeasured_calls"] += 1
            if prompt is not None:
                bucket["prompt_tokens"] = (bucket["prompt_tokens"] or 0) + prompt
            if completion is not None:
                bucket["completion_tokens"] = (bucket["completion_tokens"] or 0) + completion

    def usage(self) -> dict:
        """Accounting since construction. `cost` is None when any call had no declared price or unmeasured tokens."""
        with self._lock:
            return {"calls": self._calls, "retries": self._retries, "cost": self._cost if self._cost_known else None,
                    "budget": self.budget.snapshot(), "by_model": {name: dict(bucket) for name, bucket in sorted(self._by_model.items())}}


class HttpChatClient:
    """OpenAI-compatible chat completions over HTTPS/HTTP with stdlib only.

    STATE = "需节点验证": written from the wire format, never run against a real model service.
    Environment proxies are ignored by default (on-site model pools are internal); pass
    `use_env_proxy=True` to honour them. The API key is read from the environment at call
    time and never appears in errors or logs.
    """

    STATE = "需节点验证"

    def __init__(self, endpoint: str, api_key: str | None = None, timeout_s: float = 120.0, use_env_proxy: bool = False,
                 urlopen=None, extra_body: dict | None = None):
        if not isinstance(endpoint, str) or not endpoint.startswith(("http://", "https://")):
            raise ContractError("model endpoint must be an http(s) URL")
        if timeout_s <= 0:
            raise ContractError("model timeout must be positive")
        self.endpoint = endpoint.rstrip("/")
        self._api_key = api_key
        self.timeout_s = timeout_s
        self._urlopen = urlopen or self._default_urlopen(use_env_proxy)
        self._extra_body = dict(extra_body or {})

    @classmethod
    def from_env(cls, endpoint_env: str = "RSI_MODEL_ENDPOINT", key_env: str = "RSI_MODEL_KEY", **options) -> "HttpChatClient":
        endpoint = os.environ.get(endpoint_env)
        if not endpoint:
            raise ContractError("environment variable " + endpoint_env + " is not set")
        return cls(endpoint, os.environ.get(key_env) or None, **options)

    @staticmethod
    def _default_urlopen(use_env_proxy: bool):
        handlers = [] if use_env_proxy else [urllib.request.ProxyHandler({})]
        opener = urllib.request.build_opener(*handlers)

        def open_(request, timeout):
            with opener.open(request, timeout=timeout) as reply:
                return reply.read()

        return open_

    def complete(self, provider_name: str, messages: list, tools: list | None = None, seed: int = 0, temperature: float | None = None,
                 timeout_s: float | None = None) -> dict:
        body = {"model": provider_name, "messages": messages, "stream": False, "seed": seed}
        if tools:
            body["tools"] = tools
        if temperature is not None:
            body["temperature"] = temperature
        body.update(self._extra_body)
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self._api_key:
            headers["Authorization"] = "Bearer " + self._api_key
        request = urllib.request.Request(self.endpoint + "/chat/completions", data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        try:
            payload = self._urlopen(request, timeout_s or self.timeout_s)
        except urllib.error.HTTPError as exc:
            retryable = exc.code in _RETRYABLE_STATUS or exc.code >= 500
            raise ModelError("model service returned HTTP " + str(exc.code), retryable=retryable) from None
        except (urllib.error.URLError, http.client.HTTPException, ConnectionError, TimeoutError, OSError) as exc:
            raise ModelError("model service unreachable: " + type(exc).__name__, retryable=True) from None
        try:
            raw = json.loads(payload)
        except (ValueError, TypeError):
            raise ModelError("model service returned a non-JSON body") from None
        if not isinstance(raw, dict):
            raise ModelError("model service returned unexpected JSON")
        return raw
