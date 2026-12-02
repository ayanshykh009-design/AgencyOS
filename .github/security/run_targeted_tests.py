#!/usr/bin/env python3
"""Run ONLY the Gate 0/A security inventory from the sanitized tree.

The target list is explicit: no directory-wide discovery and no full-suite run.
The JUnit report is parsed afterwards to prove that every expected file ran at
least one test, that the exact AI-run isolation node ran exactly once, and that
nothing was skipped (a skipped security test is not evidence).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

TARGETS = [
    "tests/integration/test_tenant_isolation_rls.py",
    "tests/integration/test_m11_ai_run.py::test_ai_run_isolated_by_organization",
    "tests/integration/test_outreach_authorization.py",
    "tests/integration/test_resend_cooldown_redis.py",
    "tests/integration/test_gate0a_secret_isolation.py",
]

EXPECTED_FILES = {
    "tests/integration/test_tenant_isolation_rls.py",
    "tests/integration/test_m11_ai_run.py",
    "tests/integration/test_outreach_authorization.py",
    "tests/integration/test_resend_cooldown_redis.py",
    "tests/integration/test_gate0a_secret_isolation.py",
}

AI_RUN_FILE = "tests/integration/test_m11_ai_run.py"
AI_RUN_NODE = "test_ai_run_isolated_by_organization"


def _parse_junit(path: Path) -> dict[str, object]:
    root = ET.parse(path).getroot()
    cases = list(root.iter("testcase"))

    files: dict[str, int] = {}
    skipped: list[str] = []
    failures: list[str] = []
    errors: list[str] = []
    ai_run_matches = 0

    for case in cases:
        file = case.get("file", "")
        name = case.get("name", "")
        files[file] = files.get(file, 0) + 1

        nodeid = f"{file}::{name}"
        if file == AI_RUN_FILE and name.startswith(AI_RUN_NODE):
            ai_run_matches += 1
        if case.find("skipped") is not None:
            skipped.append(nodeid)
        if case.find("failure") is not None:
            failures.append(nodeid)
        if case.find("error") is not None:
            errors.append(nodeid)

    return {
        "total": len(cases),
        "files": files,
        "skipped": skipped,
        "failures": failures,
        "errors": errors,
        "ai_run_matches": ai_run_matches,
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
    observed_files = set(parsed["files"])  # type: ignore[arg-type]
    problems: list[str] = []

    if completed.returncode != 0:
        problems.append(f"pytest exited with {completed.returncode}")
    if observed_files != EXPECTED_FILES:
        missing = sorted(EXPECTED_FILES - observed_files)
        unexpected = sorted(observed_files - EXPECTED_FILES)
        problems.append(f"inventory file mismatch (missing={missing}, unexpected={unexpected})")
    for expected in sorted(EXPECTED_FILES):
        if parsed["files"].get(expected, 0) < 1:  # type: ignore[union-attr]
            problems.append(f"no tests executed for {expected}")
    if parsed["ai_run_matches"] != 1:  # type: ignore[comparison-overlap]
        problems.append(
            "expected exactly one "
            f"{AI_RUN_FILE}::{AI_RUN_NODE} testcase, saw {parsed['ai_run_matches']}"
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
        "per_file": parsed["files"],
        "ai_run_isolation_matches": parsed["ai_run_matches"],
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
