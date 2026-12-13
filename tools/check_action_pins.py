"""Fail CI when a workflow references an external action by a mutable tag or branch.

Third-party GitHub Actions must be pinned to a full 40-character commit SHA.
Keep a human-readable upstream release tag in a trailing YAML comment.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

WORKFLOWS_DIR = Path(__file__).resolve().parents[1] / ".github" / "workflows"
USES_PATTERN = re.compile(r"^[ \t]*(?:-[ \t]*)?uses:[ \t]*(\S+)", re.MULTILINE)
COMMIT_REFERENCE = re.compile(r"^[^@\s]+@[0-9a-fA-F]{40}$")
DOCKER_REFERENCE = re.compile(r"^docker://[^@\s]+@sha256:[0-9a-fA-F]{64}$")


def is_pinned_reference(reference: str) -> bool:
    """Return whether a uses: reference is immutable or repository-local."""
    reference = reference.strip("'\"")
    return (
        reference.startswith("./")
        or COMMIT_REFERENCE.fullmatch(reference) is not None
        or DOCKER_REFERENCE.fullmatch(reference) is not None
    )


def find_unpinned_actions(content: str, source_name: str = "<workflow>") -> list[str]:
    """Report every external action reference that is not pinned immutably."""
    failures: list[str] = []
    for match in USES_PATTERN.finditer(content):
        reference = match.group(1)
        if is_pinned_reference(reference):
            continue
        line = content.count("\n", 0, match.start()) + 1
        failures.append(
            f"{source_name}:{line}: mutable or unpinned action reference: {reference}"
        )
    return failures


def check_workflows(workflows_dir: Path = WORKFLOWS_DIR) -> list[str]:
    """Validate every YAML workflow in the supplied workflow directory."""
    try:
        workflow_files = sorted(
            path for path in workflows_dir.iterdir()
            if path.is_file() and path.suffix.lower() in {".yml", ".yaml"}
        )
    except OSError as exc:
        return [f"Could not read workflow directory {workflows_dir}: {exc}"]
    if not workflow_files:
        return [f"No workflow YAML files found in {workflows_dir}."]

    repository_root = workflows_dir.parent.parent
    failures: list[str] = []
    for path in workflow_files:
        try:
            source_name = str(path.relative_to(repository_root))
        except ValueError:
            source_name = path.name
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            failures.append(f"{source_name}: could not read workflow: {exc}")
            continue
        failures.extend(find_unpinned_actions(content, source_name))
    return failures


if __name__ == "__main__":
    problems = check_workflows()
    if problems:
        print("\n".join(problems), file=sys.stderr)
        print("Pin external actions to immutable full commit SHAs.", file=sys.stderr)
        raise SystemExit(1)
    print("All external GitHub Actions are pinned to immutable commit SHAs.")
