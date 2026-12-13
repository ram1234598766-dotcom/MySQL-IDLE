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


def check_workflows() -> list[str]:
    failures: list[str] = []
    workflow_files = sorted(
        path for path in WORKFLOWS_DIR.iterdir()
        if path.is_file() and path.suffix.lower() in {".yml", ".yaml"}
    )
    if not workflow_files:
        return [f"No workflow YAML files found in {WORKFLOWS_DIR}."]
    for path in workflow_files:
        content = path.read_text(encoding="utf-8")
        for match in USES_PATTERN.finditer(content):
            reference = match.group(1).strip("'\"")
            if reference.startswith("./"):
                continue
            if COMMIT_REFERENCE.fullmatch(reference) or DOCKER_REFERENCE.fullmatch(reference):
                continue
            line = content.count("\n", 0, match.start()) + 1
            failures.append(
                f"{path.relative_to(WORKFLOWS_DIR.parent.parent)}:{line}: "
                f"mutable or unpinned action reference: {reference}"
            )
    return failures


if __name__ == "__main__":
    problems = check_workflows()
    if problems:
        print("\n".join(problems), file=sys.stderr)
        print("Pin external actions to immutable full commit SHAs.", file=sys.stderr)
        raise SystemExit(1)
    print("All external GitHub Actions are pinned to immutable commit SHAs.")
