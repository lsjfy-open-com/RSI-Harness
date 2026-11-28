"""Every `SandboxError` the sandbox package raises carries a canonical `reason`.

Checked statically: the package source is parsed and every `SandboxError(...)` (and subclass)
construction is inspected, so a raise site on a path no test exercises cannot go unclassified.

The same scan covers the one fact that rides beside the reason: a sandbox destroyed because
something else failed puts `cleanup_verified` in the error's `detail`. Every call to a cleanup
helper must hand its result to that detail, and every "cleanup_unverified" error must say so in
`detail` too.

This is a check about error classification only. It says nothing about providers. Whether the
code branches on messages instead of reasons is left to review: a text-matching heuristic here
would both miss cases and cry wolf.
"""
from __future__ import annotations

import ast
import importlib
from pathlib import Path
from types import ModuleType
import unittest

from rsi_harness.core.errors import SANDBOX_REASONS, SandboxError
from rsi_harness.sandbox import reasons

PACKAGE = Path(reasons.__file__).parent
# Modules of the package that raise a SandboxError. The others (reasons, probe, __init__) raise none.
RAISING_MODULES = {"provider", "fake", "docker", "firecracker", "levels", "fleet", "inventory"}
# The reasons the runner branches on. `exec_timeout` is the one this package never raises (see reasons.py).
RUNNER_CRITICAL = ("unsupported_level", "probe_failed", "exec_timeout", "cleanup_unverified")
# Stands for a reason that a helper forwards; it is checked where the helper is called, not where it raises.
FORWARDED = "<forwarded>"
_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)

# ---- cleanup after a failure ------------------------------------------------------------------------------
# Functions that destroy a sandbox because something else failed. Each returns whether the cleanup was
# verified, and every caller must put that on the error it raises (CleanupDetailTests).
CLEANUP_HELPERS = {"provider._cleanup_after_failure", "firecracker._discard"}
# What such a function calls to reclaim. The handle's own `destroy` and a provider's `release` are the
# reclaim itself, called on any path, so a function with either name is not "after a failure".
RECLAIMERS = ("destroy", "release", "terminate")
# How many times each (module, function) calls a cleanup helper. A site that disappears, or a new one,
# has to be reflected here.
CLEANUP_CALLS = {("provider", "restore_and_probe"): 2, ("firecracker", "acquire"): 1, ("firecracker", "prepare"): 2}
# ... and of those, which put the result on the SandboxError they raise,
STAMPED = {("provider", "restore_and_probe"), ("firecracker", "acquire"), ("firecracker", "prepare")}
# ... which call one and then return (the template VM is handed back on the success path: no error follows),
RETURNED = {("firecracker", "prepare")}
# ... and which drop the result and re-raise at once. That is right only for an exception that is not a
# SandboxError, which has no `detail`: the outcome of that cleanup cannot be reported to anyone.
# One site, the interrupt path of restore_and_probe; test_an_interrupt_keeps_its_type_but_still_releases.
RERAISED = {("provider", "restore_and_probe")}
_CLEANUP_FACT = "cleanup_verified"


def _called_name(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else None


def _reason_argument(call: ast.Call):
    """The expression passed as `reason`: the `reason=` keyword, else the second positional argument."""
    for keyword in call.keywords:
        if keyword.arg == "reason":
            return keyword.value
    return call.args[1] if len(call.args) >= 2 else None


def _resolve(expression, module, parameters: set[str]):
    """The reason string; FORWARDED when the expression is a helper's own `reason` parameter.

    Accepted forms: a string literal, a module-level name, `reasons.NAME` (a name of the
    reasons module imported into the raising module). Anything else is reported as unresolvable.
    """
    if expression is None:
        return None
    if isinstance(expression, ast.Constant) and isinstance(expression.value, str):
        return expression.value
    if isinstance(expression, ast.Name) and expression.id in parameters:
        return FORWARDED  # handed on by a helper; the helper's callers are scanned, see constructions()
    if isinstance(expression, ast.Name):
        return getattr(module, expression.id, None)
    if isinstance(expression, ast.Attribute) and isinstance(expression.value, ast.Name):
        owner = getattr(module, expression.value.id, None)
        if isinstance(owner, ModuleType):
            return getattr(owner, expression.attr, None)
    return "<not a plain string>"


def _parameters(function) -> set[str]:
    return {arg.arg for arg in function.args.args + function.args.kwonlyargs}


def _parse(name: str, source: str | None = None):
    """(tree, parents) for one module of the package; `source` overrides the file, for the mutation checks."""
    path = PACKAGE / (name + ".py")
    tree = ast.parse(path.read_text(encoding="utf-8") if source is None else source, filename=str(path))
    return tree, {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}


def _enclosing(node, parents, kinds):
    while node in parents:
        node = parents[node]
        if isinstance(node, kinds):
            return node
    return None


def constructions(sources: dict[str, str] | None = None):
    """Yield `(module, call, called, reason)` for every place in the package that produces a reason.

    `called` is the SandboxError (sub)class being constructed, or the helper being handed a
    `reason`. A helper that forwards its own `reason` parameter cannot be resolved where it
    raises, so its callers are scanned instead; there the value is a literal or a name.
    `sources` replaces a module's file, for the mutation checks.
    """
    for path in sorted(PACKAGE.glob("*.py")):
        name = path.stem
        if name == "__init__":
            continue
        module = importlib.import_module("rsi_harness.sandbox." + name)
        tree, parents = _parse(name, None if sources is None else sources.get(name))
        functions = [node for node in ast.walk(tree) if isinstance(node, _FUNCTION)]
        subclasses = {node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef)
                      and any(isinstance(base, ast.Name) and base.id == "SandboxError" for base in node.bases)}
        # Helpers that take a `reason` and pass it on to a SandboxError they raise.
        forwarders = {node.name for node in functions if "reason" in _parameters(node)} - subclasses
        for call in ast.walk(tree):
            if not isinstance(call, ast.Call):
                continue
            called = _called_name(call)
            function = _enclosing(call, parents, _FUNCTION)
            parameters = _parameters(function) if function is not None else set()
            argument = _reason_argument(call)
            if called in {"SandboxError"} | subclasses:
                if argument is None and called != "SandboxError":
                    # A subclass may define its own default: raised bare, it must still carry a reason.
                    reason = getattr(module, called)("x").reason
                else:
                    reason = _resolve(argument, module, parameters)
                yield name, call, called, reason
            elif called in forwarders and argument is not None:
                yield name, call, "call to " + called, _resolve(argument, module, parameters)


def raise_sites() -> dict[str, list[tuple[int, str, str]]]:
    """`{module: [(line, what, reason), ...]}` for every place in the package that produces a reason."""
    sites: dict[str, list[tuple[int, str, str]]] = {}
    for module, call, what, reason in constructions():
        sites.setdefault(module, []).append((call.lineno, what, reason))
    return sites


def cleanup_sites(name: str, source: str | None = None) -> list[tuple[int, str, str]]:
    """`[(line, function, outcome)]` for every call to a cleanup helper in one module.

    outcome is "stamped" when the helper's result reaches the `cleanup_verified` of a `detail`
    or `attach_cleanup`; "returned" when the call is followed by a `return` (nothing is raised
    after it); "re-raised" when the result is dropped and a bare `raise` follows at once, which
    is right only for an exception that is not a SandboxError; "lost" for anything else.
    """
    tree, parents = _parse(name, source)
    sites: list[tuple[int, str, str]] = []
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or name + "." + str(_called_name(call)) not in CLEANUP_HELPERS:
            continue
        function = _enclosing(call, parents, _FUNCTION)
        statement = call
        while not isinstance(statement, ast.stmt):
            statement = parents[statement]
        following = _next_statement(statement, parents)
        if _reaches_the_error(call, parents):
            outcome = "stamped"  # the result goes straight into the error
        elif isinstance(statement, ast.Assign) and len(statement.targets) == 1 and isinstance(statement.targets[0], ast.Name) \
                and statement.targets[0].id in _fact_names(function, parents):
            outcome = "stamped"
        elif following is not None and isinstance(following, ast.Return):
            outcome = "returned"
        elif isinstance(statement, ast.Expr) and isinstance(following, ast.Raise) and following.exc is None:
            outcome = "re-raised"
        else:
            outcome = "lost"
        sites.append((call.lineno, function.name, outcome))
    return sites


def unregistered_reclaimers(sources: dict[str, str] | None = None) -> list[tuple[str, str]]:
    """`(module, function)` for every function that reclaims something on some path and is neither the
    handle's `destroy`, a provider's `release`, nor a registered cleanup helper."""
    found = []
    for path in sorted(PACKAGE.glob("*.py")):
        name = path.stem
        if name == "__init__":
            continue
        tree, _ = _parse(name, None if sources is None else sources.get(name))
        for function in (node for node in ast.walk(tree) if isinstance(node, _FUNCTION)):
            if function.name in ("destroy", "release") or name + "." + function.name in CLEANUP_HELPERS:
                continue
            if any(isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr in RECLAIMERS
                   for call in ast.walk(function)):
                found.append((name, function.name))
    return found


def cleanup_unverified_without_detail(sources: dict[str, str] | None = None) -> list[tuple[str, int, str]]:
    """`(module, line, what)` for every "cleanup_unverified" error whose detail does not say
    `cleanup_verified: false`. A reason that a helper forwards is checked where it is handed over."""
    found = []
    for module, call, what, reason in constructions(sources):
        if reason != "cleanup_unverified":
            continue
        detail = _detail_argument(call)
        facts = dict(zip((key.value for key in detail.keys if isinstance(key, ast.Constant)), detail.values)) \
            if isinstance(detail, ast.Dict) else {}
        if not isinstance(facts.get(_CLEANUP_FACT), ast.Constant) or facts[_CLEANUP_FACT].value is not False:
            found.append((module, call.lineno, what))
    return found


def _detail_argument(call: ast.Call):
    """The expression passed as `detail`: the `detail=` keyword, else the third positional argument."""
    for keyword in call.keywords:
        if keyword.arg == "detail":
            return keyword.value
    return call.args[2] if len(call.args) >= 3 else None


def _reaches_the_error(call, parents) -> bool:
    """True when a cleanup helper's result goes straight into the error: it is the value of the
    `cleanup_verified` key in a `detail`, or an argument of `attach_cleanup`."""
    holder = parents.get(call)
    if isinstance(holder, ast.Dict) and _is_detail(holder, parents):
        return any(value is call and isinstance(key, ast.Constant) and key.value == _CLEANUP_FACT
                   for key, value in zip(holder.keys, holder.values))
    return isinstance(holder, ast.Call) and _called_name(holder) == "attach_cleanup"


def _is_detail(node, parents) -> bool:
    """True when `node` is what a call was given as its `detail`."""
    holder = parents.get(node)
    if isinstance(holder, ast.keyword):
        return holder.arg == "detail"
    return isinstance(holder, ast.Call) and len(holder.args) >= 3 and holder.args[2] is node


def _fact_names(function, parents) -> set[str]:
    """Names through which a cleanup result can reach an error: inside the `cleanup_verified` fact of a
    `detail`, or handed to `attach_cleanup`."""
    names: set[str] = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Dict) and _is_detail(node, parents):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and key.value == _CLEANUP_FACT:
                    names |= {item.id for item in ast.walk(value) if isinstance(item, ast.Name)}
        elif isinstance(node, ast.Call) and _called_name(node) == "attach_cleanup":
            names |= {item.id for item in ast.walk(node) if isinstance(item, ast.Name)} - {"attach_cleanup"}
    return names


def _next_statement(statement, parents):
    """The statement after `statement` in its block, or None when it is the last one."""
    holder = parents.get(statement)
    blocks = [getattr(holder, field, None) for field in ("body", "orelse", "finalbody")]
    blocks += [handler.body for handler in getattr(holder, "handlers", [])]
    for block in blocks:
        if isinstance(block, list) and any(item is statement for item in block):
            index = next(index for index, item in enumerate(block) if item is statement)
            return block[index + 1] if index + 1 < len(block) else None
    return None


class CleanupDetailTests(unittest.TestCase):
    """A sandbox destroyed because something else failed: the error says whether that destroy was verified."""

    def _outcomes(self):
        """`{(module, function): [outcome, ...]}` over every cleanup helper call in the package."""
        found: dict[tuple[str, str], list[str]] = {}
        for path in sorted(PACKAGE.glob("*.py")):
            if path.stem != "__init__":
                for _, function, outcome in cleanup_sites(path.stem):
                    found.setdefault((path.stem, function), []).append(outcome)
        return found

    def test_only_registered_helpers_reclaim_on_a_failure_path(self):
        # A new function that destroys or releases a sandbox must be registered here, and then its callers
        # are held to the rule below. The handle's destroy and a provider's release are the reclaim itself.
        self.assertEqual([], unregistered_reclaimers())

    def test_every_cleanup_helper_call_is_accounted_for(self):
        self.assertEqual(CLEANUP_CALLS, {site: len(outcomes) for site, outcomes in self._outcomes().items()},
                         "a cleanup site that appeared or disappeared must be reflected here")

    def test_the_result_of_every_cleanup_reaches_the_error_or_is_explicitly_excused(self):
        outcomes = self._outcomes()
        self.assertEqual([], [(site, "lost") for site, found in outcomes.items() if "lost" in found],
                         "assign the helper's result and put it in the detail, or hand it to attach_cleanup")
        self.assertEqual(STAMPED, {site for site, found in outcomes.items() if "stamped" in found})
        self.assertEqual(RETURNED, {site for site, found in outcomes.items() if "returned" in found})
        self.assertEqual(RERAISED, {site for site, found in outcomes.items() if "re-raised" in found})
        self.assertEqual(["re-raised", "stamped"], sorted(outcomes[("provider", "restore_and_probe")]),
                         "the interrupt path re-raises; the probe failure is stamped")
        self.assertEqual(["returned", "stamped"], sorted(outcomes[("firecracker", "prepare")]),
                         "the not-ready template VM is stamped; the finished-with one is handed back, then prepare returns")

    def test_a_cleanup_unverified_error_says_so_in_detail_too(self):
        # The reason names the cause; the detail names what became of the sandbox. Both are checked.
        sites = [(module, reason) for module, found in raise_sites().items() for _, _, reason in found]
        self.assertIn(("docker", "cleanup_unverified"), sites)
        self.assertIn(("firecracker", "cleanup_unverified"), sites)
        self.assertEqual([], cleanup_unverified_without_detail())

    def test_the_cleanup_scan_notices_a_result_that_never_reaches_the_error(self):
        # Mutation checks on the real source, in memory. Each must turn one stamped site into something else.
        def outcomes(name, source=None):
            return sorted((line, outcome) for line, _, outcome in cleanup_sites(name, source))

        def changed(name, source):
            return {(before[1], after[1]) for before, after in zip(outcomes(name), outcomes(name, source)) if before != after}

        provider = (PACKAGE / "provider.py").read_text(encoding="utf-8")
        dropped = provider.replace('detail={"cleanup_verified": cleanup["cleanup_verified"]}', "detail=None")
        self.assertNotEqual(provider, dropped)
        self.assertEqual({("stamped", "lost")}, changed("provider", dropped))

        firecracker = (PACKAGE / "firecracker.py").read_text(encoding="utf-8")
        detached = firecracker.replace("attach_cleanup(exc, self._discard(socket_path, name, rootfs))",
                                       "self._discard(socket_path, name, rootfs)")
        self.assertNotEqual(firecracker, detached)
        self.assertEqual({("stamped", "re-raised")}, changed("firecracker", detached))
        # Deleting the cleanup itself: no outcome to inspect, so it is the pinned number of calls that catches it.
        removed = firecracker.replace('detail={"cleanup_verified": self._discard(socket_path, name, None)}', "detail=None")
        self.assertNotEqual(firecracker, removed)
        before = len(cleanup_sites("firecracker")) + len(cleanup_sites("provider"))
        self.assertEqual((sum(CLEANUP_CALLS.values()), sum(CLEANUP_CALLS.values()) - 1),
                         (before, len(cleanup_sites("firecracker", removed)) + len(cleanup_sites("provider"))))

    def test_the_detail_scan_notices_a_cleanup_unverified_error_that_drops_its_detail(self):
        docker = (PACKAGE / "docker.py").read_text(encoding="utf-8")
        stripped = docker.replace(', detail={"cleanup_verified": False})', ")")
        self.assertNotEqual(docker, stripped)
        self.assertEqual([("docker", "call to _call")],
                         [(module, what) for module, _, what in cleanup_unverified_without_detail({"docker": stripped})])

    def test_the_reclaimer_scan_sees_a_function_that_is_not_registered(self):
        # In memory: teach the fake a "rollback" that destroys a sandbox. It is not a cleanup helper, so it is flagged.
        fake = (PACKAGE / "fake.py").read_text(encoding="utf-8")
        sneaky = fake + "\n\ndef _rollback(sandbox):\n    sandbox.destroy()\n"
        self.assertEqual([("fake", "_rollback")], unregistered_reclaimers({"fake": sneaky}))
        self.assertEqual([], unregistered_reclaimers())

    def test_core_keeps_a_non_object_detail_out(self):
        from rsi_harness.core.errors import ContractError

        with self.assertRaises(ContractError):
            SandboxError("x", "probe_failed", [("cleanup_verified", True)])


class ReasonVocabularyTests(unittest.TestCase):
    def test_the_names_are_core_s_vocabulary(self):
        self.assertEqual(len(set(reasons.NAMES)), len(reasons.NAMES), "a reason is named once")
        self.assertLessEqual(set(reasons.NAMES), set(SANDBOX_REASONS))
        self.assertEqual({"unsupported_level", "probe_failed", "cleanup_unverified"}, set(RUNNER_CRITICAL) & set(reasons.NAMES))
        self.assertNotIn("exec_timeout", reasons.NAMES, "nothing in this package raises it: a guest timeout is a result")

    def test_core_publishes_the_critical_four(self):
        self.assertLessEqual(set(RUNNER_CRITICAL), set(SANDBOX_REASONS))


class RaiseSiteTests(unittest.TestCase):
    def test_the_scan_sees_every_module_that_raises(self):
        self.assertEqual(RAISING_MODULES, set(raise_sites()), "a module that stopped raising, or started to, must be reflected here")

    def test_every_raise_site_carries_a_canonical_reason(self):
        unclassified = [(module, line, what, reason)
                        for module, found in raise_sites().items() for line, what, reason in found
                        if reason != FORWARDED and reason not in SANDBOX_REASONS]
        self.assertEqual([], unclassified, "every SandboxError, and every reason handed to a helper, must be a core reason")

    def test_forwarded_reasons_are_checked_at_the_caller(self):
        # docker._call takes a `reason` and raises with it. The forwarding site itself cannot be resolved,
        # so each of its callers must be, and there must be at least one of them per method the adapter uses.
        found = raise_sites()["docker"]
        callers = [reason for _, what, reason in found if what.startswith("call to _call")]
        self.assertGreaterEqual(len(callers), 4)
        self.assertLessEqual(set(callers), set(SANDBOX_REASONS))
        self.assertLessEqual({"acquire_failed", "guest_failed", "cleanup_unverified"}, set(callers))
        self.assertIn(FORWARDED, [reason for _, what, reason in found if what == "SandboxError"])

    def test_the_reasons_the_runner_branches_on_come_from_real_raise_sites(self):
        used = {reason for found in raise_sites().values() for _, _, reason in found} - {FORWARDED}
        self.assertLessEqual({"unsupported_level", "probe_failed", "cleanup_unverified"}, used)
        self.assertLessEqual({"unsupported", "acquire_failed", "guest_failed", "protocol"}, used)

    def test_subclasses_raised_bare_still_carry_a_reason(self):
        from rsi_harness.sandbox.fleet import SlotTimeout
        from rsi_harness.sandbox.provider import _ProbeFailed

        self.assertEqual("acquire_failed", SlotTimeout("x").reason)
        self.assertEqual("probe_failed", _ProbeFailed("x").reason)
        self.assertIsInstance(SlotTimeout("x"), (SandboxError, TimeoutError))
        self.assertIsNone(SandboxError("x").reason, "core keeps None for a raiser that did not classify")


if __name__ == "__main__":
    unittest.main()
