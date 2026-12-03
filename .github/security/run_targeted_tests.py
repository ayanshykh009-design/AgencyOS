#!/usr/bin/env python3
"""Run ONLY the Gate 0/A security inventory from the sanitized tree.

The target list is explicit: no directory-wide discovery and no full-suite run.

Stage selection:

* ``--stage a09`` -> A-09 inventory (tenant isolation + member login probes).
* ``--stage a14`` -> A-14 inventory (AI run isolation, outreach authorization,
  Redis cooldown and credential secret isolation).
* ``--stage a17`` -> A-17 per-batch acceptance inventory (the union of the
  documented A-09 and A-14 runtime limbs).

The JUnit report is parsed afterwards to prove that the selected inventory's
expected files/nodes executed correctly, that nothing was skipped (a skipped
security test is not evidence), and that the run stayed within the stage.

Expected node inventories are explicit, including expanded pytest node ids
(parametrized ids included), so the strict enforcement validates every expected
test exactly once, rejects unexpected variants and counts the real testcases.
"""

from __future__ import annotations

import argparse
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

A09_MODULE = "tests/integration/test_tenant_isolation_rls.py"
GATE0A_MODULE = "tests/integration/test_gate0a_secret_isolation.py"
M11_MODULE = "tests/integration/test_m11_ai_run.py"
OUTREACH_MODULE = "tests/integration/test_outreach_authorization.py"
RESEND_MODULE = "tests/integration/test_resend_cooldown_redis.py"

A09_TARGETS = [
    A09_MODULE,
    MEMBER_NODE,
    WORKER_NODE,
]

MEMBER_TENANT_NODE = (
    "tests/integration/test_gate0a_secret_isolation.py::"
    "test_member_role_sees_only_the_active_tenant_credentials"
)
SERVICE_NODE = (
    "tests/integration/test_gate0a_secret_isolation.py::"
    "test_service_secret_access_is_tenant_scoped"
)

M11_AI_RUN_NODE = f"{M11_MODULE}::test_ai_run_isolated_by_organization"

OUTREACH_MODULE_EXPECTED_NODES = [
    ("tests/integration/test_outreach_authorization.py::"
    "test_viewer_writes_are_rejected_without_side_effects"),
    ("tests/integration/test_outreach_authorization.py::"
    "test_viewer_cannot_mutate_existing_rows"),
    ("tests/integration/test_outreach_authorization.py::"
    "test_authorized_roles_can_write_outreach_records[owner]"),
    ("tests/integration/test_outreach_authorization.py::"
    "test_authorized_roles_can_write_outreach_records[admin]"),
    ("tests/integration/test_outreach_authorization.py::"
    "test_authorized_roles_can_write_outreach_records[manager]"),
    ("tests/integration/test_outreach_authorization.py::"
    "test_authorized_roles_can_write_outreach_records[member]"),
    ("tests/integration/test_outreach_authorization.py::"
    "test_authorized_roles_can_write_outreach_records[sales_agent]"),
    ("tests/integration/test_outreach_authorization.py::"
    "test_viewer_keeps_read_access"),
    ("tests/integration/test_outreach_authorization.py::"
    "test_cross_tenant_updates_are_not_possible"
    "[_seed_attempt-/api/v1/outreach/attempts/{id}]"),
    ("tests/integration/test_outreach_authorization.py::"
    "test_cross_tenant_updates_are_not_possible"
    "[_seed_follow_up-/api/v1/outreach/follow-ups/{id}]"),
    ("tests/integration/test_outreach_authorization.py::"
    "test_cross_tenant_updates_are_not_possible"
    "[_seed_manual_task-/api/v1/outreach/manual/{id}]"),
    ("tests/integration/test_outreach_authorization.py::"
    "test_admin_only_writes_stay_admin_only"),
]

RESEND_MODULE_EXPECTED_NODES = [
    "tests/integration/test_resend_cooldown_redis.py::test_two_instances_share_one_window",
    ("tests/integration/test_resend_cooldown_redis.py::"
    "test_concurrent_reservations_have_exactly_one_winner"),
    "tests/integration/test_resend_cooldown_redis.py::test_expiry_allows_another_attempt",
    ("tests/integration/test_resend_cooldown_redis.py::"
    "test_normalized_forms_share_one_key"),
    ("tests/integration/test_resend_cooldown_redis.py::"
    "test_redis_keys_never_contain_the_raw_address"),
    ("tests/integration/test_resend_cooldown_redis.py::"
    "test_unreachable_store_raises_instead_of_failing_open"),
]

A09_MODULE_EXPECTED_NODES = [
    f"{A09_MODULE}::{name}"
    for name in [
        "test_0033_roles_exist_with_expected_attributes",
        "test_owner_connection_unaffected_without_tenant_context",
        "test_app_role_sees_nothing_without_tenant_context",
        "test_app_role_sees_only_guc_tenant",
        "test_cross_org_insert_rejected_same_org_insert_allowed",
        "test_cross_org_update_and_delete_are_invisible",
        "test_worker_role_bypasses_rls_and_sees_all_tenants",
        "test_definer_lookups_see_through_rls_without_tenant_context",
        "test_tenant_org_id_semantics",
        "test_guc_does_not_leak_across_connections",
        "test_async_auth_flow_enforced_by_rls",
    ]
]

GATE0A_MODULE_EXPECTED_NODES = [
    MEMBER_NODE,
    MEMBER_TENANT_NODE,
    SERVICE_NODE,
    WORKER_NODE,
]

# A-17 is the aggregate per-batch acceptance criterion. The documented
# runtime-testable limbs (verified endpoints/permissions plus no
# secret/cross-tenant leakage) are the exact A-09 and A-14 inventories, so the
# Stage 3 stage executes their union: 11 RLS + 4 credential + 1 AI-run + 12
# outreach + 6 Redis = 34 testcases.
A17_EXPECTED_TOTAL = 34

A09_EXPECTED_FILES = {A09_MODULE, GATE0A_MODULE}

A14_EXPECTED_FILES = {
    M11_MODULE,
    OUTREACH_MODULE,
    RESEND_MODULE,
    GATE0A_MODULE,
}

A09_EXPECTED_NODES = [
    f"{A09_MODULE}::test_0033_roles_exist_with_expected_attributes",
    MEMBER_NODE,
    WORKER_NODE,
]

A14_EXPECTED_NODES = [
    M11_AI_RUN_NODE,
    MEMBER_TENANT_NODE,
    SERVICE_NODE,
]

A14_EXPECTED_TOTAL = 21

SECURITY_STAGES: dict[str, dict[str, object]] = {
    "a09": {
        "targets": list(A09_TARGETS),
        "expected_files": set(A09_EXPECTED_FILES),
        "module_expected_nodes": {},
        "expected_nodes": list(A09_EXPECTED_NODES),
        "expected_total": None,
        # A-14-only secret-isolation nodes must not run inside the A-09 stage.
        "forbidden_nodes": [MEMBER_TENANT_NODE, SERVICE_NODE],
        "ai_run_allowed": False,
        "ai_run_required_count": 0,
    },
    "a14": {
        "targets": [
            M11_AI_RUN_NODE,
            OUTREACH_MODULE,
            RESEND_MODULE,
            MEMBER_TENANT_NODE,
            SERVICE_NODE,
        ],
        "expected_files": set(A14_EXPECTED_FILES),
        "module_expected_nodes": {
            OUTREACH_MODULE: list(OUTREACH_MODULE_EXPECTED_NODES),
            RESEND_MODULE: list(RESEND_MODULE_EXPECTED_NODES),
        },
        "expected_nodes": list(A14_EXPECTED_NODES),
        "expected_total": A14_EXPECTED_TOTAL,
        # Stage 2 must never execute the Stage 1 A-09 login/worker probes.
        "forbidden_nodes": [MEMBER_NODE, WORKER_NODE],
        "ai_run_allowed": True,
        "ai_run_required_count": 1,
    },
    "a17": {
        "targets": [
            A09_MODULE,
            MEMBER_NODE,
            WORKER_NODE,
            M11_AI_RUN_NODE,
            OUTREACH_MODULE,
            RESEND_MODULE,
            MEMBER_TENANT_NODE,
            SERVICE_NODE,
        ],
        "expected_files": {
            A09_MODULE,
            GATE0A_MODULE,
            M11_MODULE,
            OUTREACH_MODULE,
            RESEND_MODULE,
        },
        "module_expected_nodes": {
            A09_MODULE: list(A09_MODULE_EXPECTED_NODES),
            GATE0A_MODULE: list(GATE0A_MODULE_EXPECTED_NODES),
            OUTREACH_MODULE: list(OUTREACH_MODULE_EXPECTED_NODES),
            RESEND_MODULE: list(RESEND_MODULE_EXPECTED_NODES),
        },
        "expected_nodes": [M11_AI_RUN_NODE],
        "expected_total": A17_EXPECTED_TOTAL,
        # Stage 3 is the union of the documented A-09 and A-14 runtime limbs;
        # no documented node is forbidden.
        "forbidden_nodes": [],
        "ai_run_allowed": True,
        "ai_run_required_count": 1,
    },
}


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

        if file_attr == M11_MODULE and (
            name == "test_ai_run_isolated_by_organization"
            or name.startswith("test_ai_run_isolated_by_organization")
        ):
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


def _resolve_stage(stage: str) -> dict[str, object]:
    """Resolve the strict inventory configuration for a security stage."""
    if stage not in SECURITY_STAGES:
        raise ValueError(f"unknown security stage: {stage}")
    config = SECURITY_STAGES[stage]
    return {
        "stage": stage,
        "targets": list(config["targets"]),  # type: ignore[arg-type]
        "expected_files": set(config["expected_files"]),  # type: ignore[arg-type]
        "module_expected_nodes": dict(config["module_expected_nodes"]),  # type: ignore[arg-type]
        "expected_nodes": list(config["expected_nodes"]),  # type: ignore[arg-type]
        "expected_total": config["expected_total"],
        "forbidden_nodes": list(config["forbidden_nodes"]),  # type: ignore[arg-type]
        "ai_run_allowed": bool(config["ai_run_allowed"]),
        "ai_run_required_count": int(config["ai_run_required_count"]),  # type: ignore[arg-type]
    }


def _enforce(parsed: dict[str, object], config: dict[str, object]) -> list[str]:
    """Return a list of enforcement problems for a parsed JUnit result."""
    problems: list[str] = []

    pytest_exit_code = parsed.get("pytest_exit_code")
    if pytest_exit_code != 0:
        problems.append(f"pytest exited with {pytest_exit_code}")

    files = parsed.get("files") or {}
    expected_files = set(config["expected_files"])  # type: ignore[arg-type]
    if set(files) != expected_files:
        missing = sorted(expected_files - set(files))
        unexpected = sorted(set(files) - expected_files)
        problems.append(f"inventory file mismatch (missing={missing}, unexpected={unexpected})")
    for expected in sorted(expected_files):
        if files.get(expected, 0) < 1:  # type: ignore[union-attr]
            problems.append(f"no tests executed for {expected}")

    node_ids = list(parsed.get("node_ids") or [])  # type: ignore[arg-type]
    module_expected_nodes = dict(config.get("module_expected_nodes") or {})
    for module, expected_nodes in sorted(module_expected_nodes.items()):
        expected_set = set(expected_nodes)
        executed = sorted(
            {n for n in node_ids if str(n).split("::", 1)[0] == module}
        )
        for node in executed:
            if node not in expected_set:
                problems.append(f"unexpected test executed in {module}: {node}")
        for node in expected_nodes:
            if node_ids.count(node) != 1:
                problems.append(
                    f"expected exactly one execution of {node}, saw {node_ids.count(node)}"
                )

    expected_nodes = list(config["expected_nodes"])  # type: ignore[arg-type]
    for node in expected_nodes:
        if node_ids.count(node) != 1:
            problems.append(f"expected exactly one execution of {node}, saw {node_ids.count(node)}")

    for node in list(config.get("forbidden_nodes") or []):  # type: ignore[arg-type]
        if node in node_ids:
            problems.append(f"forbidden test executed for this stage: {node}")

    ai_run_matches = int(parsed.get("ai_run_matches") or 0)
    if bool(config["ai_run_allowed"]):
        required_ai_run_count = int(config["ai_run_required_count"])
        if ai_run_matches != required_ai_run_count:
            message = (
                f"expected {required_ai_run_count} AI-run isolation "
                f"executions, saw {ai_run_matches}"
            )
            problems.append(message)
    elif ai_run_matches != 0:
        problems.append(
            "stage must not execute the AI-run isolation node; "
            f"found {ai_run_matches}"
        )

    expected_total = config.get("expected_total")
    if expected_total is not None and parsed.get("total") != expected_total:
        problems.append(
            f"expected {expected_total} executed testcases, saw {parsed.get('total')}"
        )

    skipped = list(parsed.get("skipped") or [])  # type: ignore[arg-type]
    if skipped:
        problems.append(f"security tests were skipped: {skipped}")
    failures = list(parsed.get("failures") or [])  # type: ignore[arg-type]
    if failures:
        problems.append(f"failed tests: {failures}")
    errors = list(parsed.get("errors") or [])  # type: ignore[arg-type]
    if errors:
        problems.append(f"errored tests: {errors}")

    return problems


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=sorted(SECURITY_STAGES), default="a14")
    parser.add_argument("secure_root", type=Path)
    args = parser.parse_args(argv)

    config = _resolve_stage(args.stage)
    targets = list(config["targets"])  # type: ignore[arg-type]

    secure_root = args.secure_root.resolve()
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
        *targets,
        "-rA",
        "--tb=short",
        "-p",
        "no:cacheprovider",
        f"--junitxml={junit}",
    ]

    print(f"Running explicit security inventory for stage {args.stage}:")
    for target in targets:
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
    parsed["pytest_exit_code"] = completed.returncode
    problems = _enforce(parsed, config)

    summary = {
        "stage": args.stage,
        "inventory": targets,
        "total_testcases": parsed.get("total"),
        "per_file": parsed.get("files"),
        "ai_run_matches": parsed.get("ai_run_matches"),
        "ai_run_ids": parsed.get("ai_run_ids"),
        "skipped": parsed.get("skipped"),
        "failures": parsed.get("failures"),
        "errors": parsed.get("errors"),
        "pytest_exit_code": completed.returncode,
        "problems": problems,
    }
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))

    if problems:
        for problem in problems:
            print(f"SECURITY VERIFICATION PROBLEM: {problem}", file=sys.stderr)
        return 1

    print(f"SECURITY INVENTORY OK for stage {args.stage}: all expected tests ran, nothing skipped")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
