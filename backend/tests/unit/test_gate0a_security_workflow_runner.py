"""Unit tests for the Gate 0/A security workflow inventory runner parser.

These run WITHOUT a live database. They cover the JUnit mapping regression that
failed the previous security workflow run (GitHub Actions run 46823701628), where
pytest ``classname`` attributes were not correctly mapped back to source test
module files and exact test node identities.
"""
from __future__ import annotations

import importlib.util
import xml.etree.ElementTree as ET
from pathlib import Path

_RUNNER_PATH = (
    Path(__file__).resolve().parents[3]
    / ".github"
    / "security"
    / "run_targeted_tests.py"
)


def _load_runner():
    spec = importlib.util.spec_from_file_location("gate0_security_runner", _RUNNER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_junit(path: Path, cases: list[tuple[str, str, bool]]) -> None:
    testsuites = ET.Element("testsuites")
    suite = ET.SubElement(testsuites, "testsuite", name="pytest", tests=str(len(cases)))
    for classname, name, skipped in cases:
        case = ET.SubElement(suite, "testcase", classname=classname, name=name, file="")
        if skipped:
            ET.SubElement(case, "skipped", message="skipped")
    ET.ElementTree(testsuites).write(path, encoding="utf-8", xml_declaration=True)


def test_module_file_mapping_from_classname() -> None:
    runner = _load_runner()
    assert (
        runner._module_file_from_classname("tests.integration.test_tenant_isolation_rls")
        == "tests/integration/test_tenant_isolation_rls.py"
    )
    assert (
        runner._module_file_from_classname("tests.integration.test_m11_ai_run")
        == "tests/integration/test_m11_ai_run.py"
    )
    assert (
        runner._module_file_from_classname("tests.integration.test_gate0a_secret_isolation")
        == "tests/integration/test_gate0a_secret_isolation.py"
    )
    assert runner._module_file_from_classname("tests.intelligence.not_a_test") is None


def test_junit_classname_maps_to_module_files_and_node_ids(tmp_path) -> None:
    runner = _load_runner()
    junit = tmp_path / "security-junit.xml"
    _write_junit(
        junit,
        [
            (
                "tests.integration.test_tenant_isolation_rls",
                "test_0033_roles_exist_with_expected_attributes",
                False,
            ),
            (
                "tests.integration.test_gate0a_secret_isolation",
                "test_member_login_role_is_non_bypassing_app_member",
                False,
            ),
            (
                "tests.integration.test_gate0a_secret_isolation",
                "test_worker_login_role_resolves_to_the_bypassing_group",
                False,
            ),
            ("tests.integration.test_m11_ai_run", "test_ai_run_isolated_by_organization", False),
        ],
    )
    parsed = runner._parse_junit(junit)
    assert parsed["files"]["tests/integration/test_tenant_isolation_rls.py"] == 1
    assert parsed["files"]["tests/integration/test_gate0a_secret_isolation.py"] == 2
    assert parsed["ai_run_matches"] == 1
    assert (
        "tests/integration/test_m11_ai_run.py::test_ai_run_isolated_by_organization"
        in parsed["node_ids"]
    )


def test_junit_skip_detection_uses_module_and_node_identity(tmp_path) -> None:
    runner = _load_runner()
    junit = tmp_path / "security-junit.xml"
    _write_junit(
        junit,
        [
            (
                "tests.integration.test_gate0a_secret_isolation",
                "test_member_login_role_is_non_bypassing_app_member",
                False,
            ),
            (
                "tests.integration.test_resend_cooldown_redis",
                "test_two_instances_share_one_window",
                True,
            ),
        ],
    )
    parsed = runner._parse_junit(junit)
    assert parsed["skipped"] == [
        "tests/integration/test_resend_cooldown_redis.py::test_two_instances_share_one_window",
    ]
    assert (
        "tests/integration/test_gate0a_secret_isolation.py"
        "::test_member_login_role_is_non_bypassing_app_member"
        not in parsed["skipped"]
    )
