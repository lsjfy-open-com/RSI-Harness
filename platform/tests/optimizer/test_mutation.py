from __future__ import annotations

import unittest

from rsi_harness.core import AgentBundle, ContractError
from rsi_harness.optimizer.mutation import (apply_mutation, child_artifacts, glob_match, mutation_digest, validate_mutation)

from .fakes import baseline_files, bundle_files, sha, write_quality


def bundle(**changes):
    value = {"schema_version": 1, "kind": "agent", "id": "nlq", "version": "baseline", "root": "agent/",
             "entrypoint": ["python", "-m", "agent"], "files": bundle_files(),
             "evolvable": ["agent/skills/**", "agent/prompt.md"], "frozen": ["agent/submit.py", "agent/skills/frozen_*"]}
    value.update(changes)
    return AgentBundle.from_dict(value)


def write(path, content="x"):
    return [{"op": "write", "path": path, "content": content}]


class GlobTests(unittest.TestCase):
    def test_double_star_crosses_slashes_and_single_star_does_not(self):
        self.assertTrue(glob_match("agent/skills/**", "agent/skills/nlq.md"))
        self.assertTrue(glob_match("agent/skills/**", "agent/skills/a/b/c.md"))
        self.assertFalse(glob_match("agent/skills/*", "agent/skills/a/b.md"))
        self.assertTrue(glob_match("**/x.md", "x.md"))
        self.assertTrue(glob_match("**/x.md", "a/b/x.md"))
        self.assertTrue(glob_match("agent/skills/", "agent/skills/deep/x.md"))
        self.assertTrue(glob_match("agent/prompt.md", "agent/prompt.md"))
        self.assertFalse(glob_match("agent/prompt.md", "agent/prompt.md.bak"))
        self.assertTrue(glob_match("agent/[ps]*", "agent/skills"))
        self.assertFalse(glob_match("agent/[!p]*", "agent/prompt.md"))


class MutationValidationTests(unittest.TestCase):
    def test_frozen_path_is_refused_even_when_evolvable_matches(self):
        frozen_also_evolvable = bundle(evolvable=["agent/**"], frozen=["agent/submit.py"])
        with self.assertRaises(ContractError):
            validate_mutation(write("agent/submit.py"), frozen_also_evolvable)
        with self.assertRaises(ContractError):
            validate_mutation(write("agent/skills/frozen_rule.md"), bundle())

    def test_outside_root_and_non_evolvable_paths_are_refused(self):
        for path in ("../escape.md", "agent/../../x.md", "/etc/passwd", "agent//x.md", "agent/./x.md", "C:\\x.md", "agent\\x.md"):
            with self.assertRaises(ContractError, msg=path):
                validate_mutation(write(path), bundle())
        for path in ("agent/submit.py", "agent/other.md", "docs/readme.md", "agent/skillsx/a.md"):
            with self.assertRaises(ContractError, msg=path):
                validate_mutation(write(path), bundle())

    def test_write_without_content_delete_with_content_and_unknown_keys_are_refused(self):
        for mutation in ([{"op": "write", "path": "agent/prompt.md"}], [{"op": "write", "path": "agent/prompt.md", "content": None}],
                         [{"op": "write", "path": "agent/prompt.md", "content": 3}],
                         [{"op": "delete", "path": "agent/skills/nlq.md", "content": "x"}],
                         [{"op": "chmod", "path": "agent/prompt.md"}], [{"op": "write", "path": "agent/prompt.md", "content": "x", "mode": 1}],
                         [{"op": "write", "path": "agent/prompt.md", "content": "x"}, {"op": "delete", "path": "agent/prompt.md"}],
                         [], "write", [{"op": "write", "path": "agent/prompt.md", "content": "x"}, "nope"]):
            with self.assertRaises(ContractError, msg=repr(mutation)):
                validate_mutation(mutation, bundle())

    def test_delete_of_unknown_file_is_refused_but_new_files_in_surface_are_allowed(self):
        with self.assertRaises(ContractError):
            validate_mutation([{"op": "delete", "path": "agent/skills/missing.md"}], bundle())
        validate_mutation(write("agent/skills/new_skill.md", ""), bundle())
        validate_mutation([{"op": "delete", "path": "agent/skills/nlq.md"}], bundle())


class ApplyTests(unittest.TestCase):
    def test_apply_is_pure_and_ordered(self):
        files = baseline_files()
        mutation = write_quality(0.9) + [{"op": "delete", "path": "agent/prompt.md"}, {"op": "write", "path": "agent/skills/extra.md", "content": "new"}]
        result = apply_mutation(files, mutation)
        self.assertEqual(baseline_files(), files)
        self.assertNotIn("agent/prompt.md", result)
        self.assertEqual("new", result["agent/skills/extra.md"])
        self.assertIn("quality=0.9", result["agent/skills/nlq.md"])
        with self.assertRaises(ContractError):
            apply_mutation(files, [{"op": "delete", "path": "agent/skills/nope.md"}])

    def test_digest_is_order_sensitive_and_artifacts_match_contents(self):
        a = write_quality(0.7) + write("agent/prompt.md", "p")
        b = write("agent/prompt.md", "p") + write_quality(0.7)
        self.assertNotEqual(mutation_digest(a), mutation_digest(b))
        self.assertEqual(mutation_digest(a), mutation_digest(list(a)))
        artifacts = child_artifacts(bundle_files(), write_quality(0.7))
        self.assertEqual(sha("# skill\nquality=0.7\n"), artifacts["agent/skills/nlq.md"])
        self.assertEqual(bundle_files()["agent/prompt.md"], artifacts["agent/prompt.md"])
        with self.assertRaises(ContractError):
            child_artifacts(bundle_files(), [{"op": "delete", "path": "agent/skills/nlq.md"}] * 3)


if __name__ == "__main__":
    unittest.main()
