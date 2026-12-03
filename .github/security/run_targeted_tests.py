#!/usr/bin/env python3
"""Run ONLY the Gate 0/A security inventory from the sanitized tree.

The target list is explicit: no directory-wide discovery and no full-suite run.
The JUnit report is parsed afterwards to prove that every expected file ran at
least one test, that the exact AI-run isolation node did NOT run in the
A-09-only inventory, and that nothing was skipped (a skipped security test is
not evidence).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

MEMBER_NODE = (
    "tests/integration/test_gate0a_secret_isolation.py::"
    "test_member_login_role_is_non_bypassing_app_member"
)
WORKER_NODE = (
    "tests/integration/test_gate0a_secret_isolation.py::"
    "test_worker_login_role_resolves_to_the_bypassing_group"
)

TARGETS = [
    "tests/integration/test_tenant_isolation_rls.py",
    MEMBER_NODE,
    WORKER_NODE,
]

EXPECTED_FILES = {
    "tests/integration/test_tenant_isolation_rls.py",
    "tests/integration/test_gate0a_secret_isolation.py",
}

EXACT_NODES = [MEMBER_NODE, WORKER_NODE]

AI_RUN_FILE = "tests/integration/test_m11_ai_run.py"
AI_RUN_NODE = "test_ai_run_isolated_by_organization"
AI_RUN_NODE_ID = f"{AI_RUN_FILE}::{AI_RUN_NODE}"


def _module_file_from_classname(classname: str) -> str | None:
    """Map a pytest JUnit ``classname`` to its source test module path.

    pytest derives ``classname`` from the module dotted path with the test
    module stem as the final segment (``tests.integration.test_x`` ->
    ``tests/integration/test_x.py``). The ``name`` segment carries the exact
    test function (and optional parametrization), so node identity must be
    composed as ``<module_file>::<name>``.
    """
    parts = classname.split(".")
    if len(parts) < 3:
        return None
    stem = parts[-1]
    if not stem.startswith("test_") or not stem[len("test_"):]:
        return None
    module_path = "/".join(parts[:-1])
    return f"{module_path}/{stem}.py"


def _parse_junit(path: Path) -> dict[str, object]:
    root = ET.parse(path).getroot()
    cases = list(root.iter("testcase"))

    files: dict[str, int] = {}
    node_ids: list[str] = []
    skipped: list[str] = []
    failures: list[str] = []
    errors: list[str] = []
    ai_run_matches = 0
    ai_run_ids: set[str] = set()

    for case in cases:
        classname = case.get("classname") or ""
        file_attr = (case.get("file") or "").replace("\\", "/")
        if not file_attr:
            file_attr = _module_file_from_classname(classname) or ""
        name = case.get("name") or ""
        files[file_attr] = files.get(file_attr, 0) + 1
        node_id = f"{file_attr}::{name}"
        node_ids.append(node_id)

        if file_attr == AI_RUN_FILE and (name == AI_RUN_NODE or name.startswith(AI_RUN_NODE)):
            ai_run_matches += 1
            ai_run_ids.add(node_id)
        if case.find("skipped") is not None:
            skipped.append(node_id)
        if case.find("failure") is not None:
            failures.append(node_id)
        if case.find("error") is not None:
            errors.append(node_id)

    return {
        "total": len(cases),
        "files": files,
        "node_ids": node_ids,
        "skipped": skipped,
        "failures": failures,
        "errors": errors,
        "ai_run_matches": ai_run_matches,
        "ai_run_ids": sorted(ai_run_ids),
    }


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: run_targeted_tests.py <sanitized-root>", file=sys.stderr)
        return 2

    secure_root = Path(argv[1]).resolve()
    backend = secure_root / "backend"
    if not (backend / "tests" / "integration").is_dir():
        print(f"sanitized backend tree is missing: {backend}", file=sys.stderr)
        return 2

    runner_temp = Path(os.environ.get("RUNNER_TEMP", secure_root.parent))
    junit = runner_temp / "security-junit.xml"
    summary_path = runner_temp / "security-test-summary.json"
    log_path = runner_temp / "security-pytest.log"

    command = [
        sys.executable,
        "-m",
        "pytest",
        *TARGETS,
        "-rA",
        "--tb=short",
        "-p",
        "no:cacheprovider",
        f"--junitxml={junit}",
    ]

    print("Running explicit security inventory:")
    for target in TARGETS:
        print(f"  - {target}")

    environment = dict(os.environ)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    completed = subprocess.run(
        command,
        cwd=backend,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    combined = completed.stdout + completed.stderr
    log_path.write_text(combined, encoding="utf-8")
    print(combined)

    if not junit.is_file():
        print("pytest did not produce a JUnit report", file=sys.stderr)
        return 1

    parsed = _parse_junit(junit)
    files = parsed["files"]  # type: ignore[assignment]
    node_ids = parsed["node_ids"]  # type: ignore[assignment]
    problems: list[str] = []

    if completed.returncode != 0:
        problems.append(f"pytest exited with {completed.returncode}")
    if set(files) != EXPECTED_FILES:
        missing = sorted(EXPECTED_FILES - set(files))
        unexpected = sorted(set(files) - EXPECTED_FILES)
        problems.append(f"inventory file mismatch (missing={missing}, unexpected={unexpected})")
    for expected in sorted(EXPECTED_FILES):
        if files.get(expected, 0) < 1:
            problems.append(f"no tests executed for {expected}")
    for node_id in EXACT_NODES:
        if node_ids.count(node_id) != 1:
            problems.append(
                f"expected exactly one execution of {node_id}, saw {node_ids.count(node_id)}"
            )
    if parsed["ai_run_matches"] != 0:
        problems.append(
            "A-09-only inventory must not execute the AI-run isolation node; "
            f"found {parsed['ai_run_matches']} in {parsed['ai_run_ids']}"
        )
    if parsed["skipped"]:
        problems.append(f"security tests were skipped: {parsed['skipped']}")
    if parsed["failures"]:
        problems.append(f"failed tests: {parsed['failures']}")
    if parsed["errors"]:
        problems.append(f"errored tests: {parsed['errors']}")

    summary = {
        "inventory": TARGETS,
        "total_testcases": parsed["total"],
        "per_file": files,
        "ai_run_matches": parsed["ai_run_matches"],
        "ai_run_ids": parsed["ai_run_ids"],
        "skipped": parsed["skipped"],
        "failures": parsed["failures"],
        "errors": parsed["errors"],
        "pytest_exit_code": completed.returncode,
        "problems": problems,
    }
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))

    if problems:
        for problem in problems:
            print(f"SECURITY VERIFICATION PROBLEM: {problem}", file=sys.stderr)
        return 1

    print("SECURITY INVENTORY OK: all expected files ran, nothing skipped")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
