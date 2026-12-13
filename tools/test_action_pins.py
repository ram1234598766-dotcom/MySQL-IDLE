"""Regression tests for GitHub Actions supply-chain pin validation."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tools.check_action_pins import (
    check_workflows,
    find_unpinned_actions,
    is_pinned_reference,
)


class ActionReferenceTests(unittest.TestCase):
    SHA = "0123456789abcdef0123456789abcdef01234567"

    def test_rejects_mutable_tags_branches_and_short_shas(self):
        for reference in (
            "actions/checkout@v4",
            "actions/checkout@main",
            "actions/checkout@0123456",
        ):
            with self.subTest(reference=reference):
                self.assertFalse(is_pinned_reference(reference))

    def test_accepts_full_commit_sha(self):
        self.assertTrue(is_pinned_reference(f"actions/checkout@{self.SHA}"))

    def test_accepts_quoted_full_commit_sha(self):
        self.assertTrue(is_pinned_reference(f'"actions/checkout@{self.SHA}"'))

    def test_accepts_repository_local_action(self):
        self.assertTrue(is_pinned_reference("./.github/actions/build"))

    def test_accepts_container_digest_but_not_container_tag(self):
        digest = "a" * 64
        self.assertTrue(is_pinned_reference(f"docker://alpine@sha256:{digest}"))
        self.assertFalse(is_pinned_reference("docker://alpine:latest"))

    def test_reports_each_unpinned_reference_with_exact_line(self):
        content = (
            "name: test\n"
            "steps:\n"
            "  - uses: actions/checkout@v4\n"
            "  - uses: actions/setup-python@" + self.SHA + "\n"
            "  - uses: vendor/action@main\n"
        )
        failures = find_unpinned_actions(content, ".github/workflows/test.yml")
        self.assertEqual(len(failures), 2)
        self.assertIn(".github/workflows/test.yml:3:", failures[0])
        self.assertIn("actions/checkout@v4", failures[0])
        self.assertIn(".github/workflows/test.yml:5:", failures[1])
        self.assertIn("vendor/action@main", failures[1])

    def test_workflow_scan_checks_yaml_and_ignores_non_yaml_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workflow_dir = root / ".github" / "workflows"
            workflow_dir.mkdir(parents=True)
            (workflow_dir / "ci.yml").write_text(
                f"steps:\n  - uses: actions/checkout@{self.SHA}\n",
                encoding="utf-8",
            )
            (workflow_dir / "legacy.yaml").write_text(
                "steps:\n  - uses: vendor/action@v1\n",
                encoding="utf-8",
            )
            (workflow_dir / "notes.txt").write_text(
                "uses: vendor/action@v1\n",
                encoding="utf-8",
            )
            failures = check_workflows(workflow_dir)
            self.assertEqual(len(failures), 1)
            self.assertIn(".github/workflows/legacy.yaml:2:", failures[0])

    def test_empty_workflow_directory_fails_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            self.assertTrue(check_workflows(Path(temporary)))


if __name__ == "__main__":
    unittest.main()
