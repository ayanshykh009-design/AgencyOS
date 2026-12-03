"""Unit tests for the Gate 0/A security workflow inventory runner.

These run WITHOUT a live database. They cover the JUnit mapping regression that
failed the previous security workflow run (GitHub Actions run 46823701628), the
stage-aware inventory selection, and the strict JUnit enforcement checks.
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


def _make_parsed(**overrides: object) -> dict[str, object]:
    parsed: dict[str, object] = {
        "total": 0,
        "files": {},
        "node_ids": [],
        "skipped": [],
        "failures": [],
        "errors": [],
        "ai_run_matches": 0,
        "ai_run_ids": [],
        "pytest_exit_code": 0,
    }
    parsed.update(overrides)
    return parsed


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
        runner._module_file_from_classname(
            "tests.integration.test_gate0a_secret_isolation"
        )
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
        "tests/integration/test_resend_cooldown_redis.py::"
        "test_two_instances_share_one_window"
    ]
    assert (
        "tests/integration/test_gate0a_secret_isolation.py"
        "::test_member_login_role_is_non_bypassing_app_member"
        not in parsed["skipped"]
    )


def test_stage_a09_inventory_configuration() -> None:
    runner = _load_runner()
    config = runner._resolve_stage("a09")
    assert config["stage"] == "a09"
    assert config["ai_run_allowed"] is False
    assert config["ai_run_required_count"] == 0
    assert config["expected_nodes"]
    for node in config["expected_nodes"]:
        assert "::test_" in str(node)
    assert config["module_expected_nodes"] == {}


def test_stage_a14_inventory_configuration() -> None:
    runner = _load_runner()
    config = runner._resolve_stage("a14")
    assert config["stage"] == "a14"
    assert config["ai_run_allowed"] is True
    assert config["ai_run_required_count"] == 1
    # Every expected node must carry exact ``module::test_name`` identity so the
    # strict exactly-once enforcement can actually match JUnit node ids.
    for node in config["expected_nodes"]:
        assert "::test_" in str(node)
    module_nodes = config["module_expected_nodes"]
    assert set(module_nodes) == {
        "tests/integration/test_outreach_authorization.py",
        "tests/integration/test_resend_cooldown_redis.py",
    }
    for module, nodes in module_nodes.items():
        assert nodes
        for node in nodes:
            assert node.startswith(f"{module}::test_")
    # Stage 2 must never execute the Stage 1 A-09 login/worker probes.
    assert (
        "tests/integration/test_gate0a_secret_isolation.py::"
        "test_member_login_role_is_non_bypassing_app_member"
        in config["forbidden_nodes"]
    )


def _a14_clean_parsed() -> dict[str, object]:
    return _make_parsed(
        total=21,
        files={
            "tests/integration/test_m11_ai_run.py": 1,
            "tests/integration/test_outreach_authorization.py": 12,
            "tests/integration/test_resend_cooldown_redis.py": 6,
            "tests/integration/test_gate0a_secret_isolation.py": 2,
        },
        node_ids=[
            "tests/integration/test_m11_ai_run.py::test_ai_run_isolated_by_organization",
            "tests/integration/test_outreach_authorization.py::"
            "test_viewer_writes_are_rejected_without_side_effects",
            "tests/integration/test_outreach_authorization.py::"
            "test_viewer_cannot_mutate_existing_rows",
            "tests/integration/test_outreach_authorization.py::"
            "test_authorized_roles_can_write_outreach_records[owner]",
            "tests/integration/test_outreach_authorization.py::"
            "test_authorized_roles_can_write_outreach_records[admin]",
            "tests/integration/test_outreach_authorization.py::"
            "test_authorized_roles_can_write_outreach_records[manager]",
            "tests/integration/test_outreach_authorization.py::"
            "test_authorized_roles_can_write_outreach_records[member]",
            "tests/integration/test_outreach_authorization.py::"
            "test_authorized_roles_can_write_outreach_records[sales_agent]",
            "tests/integration/test_outreach_authorization.py::"
            "test_viewer_keeps_read_access",
            "tests/integration/test_outreach_authorization.py::"
            "test_cross_tenant_updates_are_not_possible"
            "[_seed_attempt-/api/v1/outreach/attempts/{id}]",
            "tests/integration/test_outreach_authorization.py::"
            "test_cross_tenant_updates_are_not_possible"
            "[_seed_follow_up-/api/v1/outreach/follow-ups/{id}]",
            "tests/integration/test_outreach_authorization.py::"
            "test_cross_tenant_updates_are_not_possible"
            "[_seed_manual_task-/api/v1/outreach/manual/{id}]",
            "tests/integration/test_outreach_authorization.py::"
            "test_admin_only_writes_stay_admin_only",
            "tests/integration/test_resend_cooldown_redis.py::test_two_instances_share_one_window",
            "tests/integration/test_resend_cooldown_redis.py::"
            "test_concurrent_reservations_have_exactly_one_winner",
            "tests/integration/test_resend_cooldown_redis.py::test_expiry_allows_another_attempt",
            "tests/integration/test_resend_cooldown_redis.py::test_normalized_forms_share_one_key",
            "tests/integration/test_resend_cooldown_redis.py::"
            "test_redis_keys_never_contain_the_raw_address",
            "tests/integration/test_resend_cooldown_redis.py::"
            "test_unreachable_store_raises_instead_of_failing_open",
            "tests/integration/test_gate0a_secret_isolation.py::"
            "test_member_role_sees_only_the_active_tenant_credentials",
            "tests/integration/test_gate0a_secret_isolation.py::"
            "test_service_secret_access_is_tenant_scoped",
        ],
        ai_run_matches=1,
        pytest_exit_code=0,
    )


def test_enforce_passes_for_complete_a14_inventory() -> None:
    """A complete A-14 inventory must produce zero enforcement problems."""
    runner = _load_runner()
    config = runner._resolve_stage("a14")
    problems = runner._enforce(_a14_clean_parsed(), config)
    assert problems == []


def test_enforce_flags_missing_expected_node_execution() -> None:
    runner = _load_runner()
    config = runner._resolve_stage("a14")
    parsed = _make_parsed(
        files={
            "tests/integration/test_m11_ai_run.py": 1,
            "tests/integration/test_outreach_authorization.py": 5,
            "tests/integration/test_resend_cooldown_redis.py": 6,
            "tests/integration/test_gate0a_secret_isolation.py": 2,
        },
        node_ids=[
            "tests/integration/test_m11_ai_run.py::test_ai_run_isolated_by_organization",
            "tests/integration/test_outreach_authorization.py::"
            "test_viewer_writes_are_rejected_without_side_effects",
        ],
        ai_run_matches=1,
        pytest_exit_code=0,
    )
    problems = runner._enforce(parsed, config)
    assert any(
        "expected exactly one execution of" in problem
        and "test_admin_only_writes_stay_admin_only" in problem
        for problem in problems
    )


def test_enforce_flags_unexpected_variant_and_total_mismatch() -> None:
    runner = _load_runner()
    config = runner._resolve_stage("a14")
    parsed = _make_parsed(
        files={
            "tests/integration/test_m11_ai_run.py": 1,
            "tests/integration/test_outreach_authorization.py": 1,
            "tests/integration/test_resend_cooldown_redis.py": 0,
            "tests/integration/test_gate0a_secret_isolation.py": 2,
        },
        node_ids=[
            "tests/integration/test_m11_ai_run.py::test_ai_run_isolated_by_organization",
            "tests/integration/test_outreach_authorization.py::"
            "test_authorized_roles_can_write_outreach_records[hacker]",
            "tests/integration/test_gate0a_secret_isolation.py::"
            "test_member_role_sees_only_the_active_tenant_credentials",
            "tests/integration/test_gate0a_secret_isolation.py::"
            "test_service_secret_access_is_tenant_scoped",
        ],
        ai_run_matches=1,
        pytest_exit_code=0,
    )
    problems = runner._enforce(parsed, config)
    assert any(
        "unexpected test executed in" in problem for problem in problems
    )
    assert any("expected 21" in problem for problem in problems)


def test_enforce_flags_forbidden_stage2_probe_execution() -> None:
    runner = _load_runner()
    config = runner._resolve_stage("a14")
    parsed = _make_parsed(
        files={
            "tests/integration/test_gate0a_secret_isolation.py": 1,
            "tests/integration/test_tenant_isolation_rls.py": 1,
        },
        node_ids=[
            "tests/integration/test_gate0a_secret_isolation.py::"
            "test_member_login_role_is_non_bypassing_app_member",
            "tests/integration/test_tenant_isolation_rls.py::"
            "test_0033_roles_exist_with_expected_attributes",
        ],
        ai_run_matches=0,
        pytest_exit_code=0,
    )
    problems = runner._enforce(parsed, config)
    assert any("forbidden test executed for this stage" in problem for problem in problems)
    assert any("inventory file mismatch" in problem for problem in problems)


def _a17_clean_parsed() -> dict[str, object]:
    runner = _load_runner()
    config = runner._resolve_stage("a17")
    module_nodes = dict(config["module_expected_nodes"])  # type: ignore[arg-type]
    node_ids: list[str] = []
    files: dict[str, int] = {}
    for module, nodes in module_nodes.items():
        node_ids.extend(nodes)
        files[module] = len(nodes)
    node_ids.extend(config["expected_nodes"])  # type: ignore[arg-type]
    files["tests/integration/test_m11_ai_run.py"] = 1
    return _make_parsed(
        total=len(node_ids),
        files=files,
        node_ids=node_ids,
        ai_run_matches=1,
        pytest_exit_code=0,
    )


def test_stage_a17_inventory_configuration() -> None:
    runner = _load_runner()
    config = runner._resolve_stage("a17")
    assert config["stage"] == "a17"
    assert config["expected_total"] == 34
    assert config["ai_run_allowed"] is True
    assert config["ai_run_required_count"] == 1
    assert config["forbidden_nodes"] == []
    assert set(config["expected_files"]) == {  # type: ignore[arg-type]
        "tests/integration/test_tenant_isolation_rls.py",
        "tests/integration/test_gate0a_secret_isolation.py",
        "tests/integration/test_m11_ai_run.py",
        "tests/integration/test_outreach_authorization.py",
        "tests/integration/test_resend_cooldown_redis.py",
    }
    module_nodes = config["module_expected_nodes"]  # type: ignore[assignment]
    assert len(module_nodes["tests/integration/test_tenant_isolation_rls.py"]) == 11
    assert len(module_nodes["tests/integration/test_gate0a_secret_isolation.py"]) == 4
    assert len(module_nodes["tests/integration/test_outreach_authorization.py"]) == 12
    assert len(module_nodes["tests/integration/test_resend_cooldown_redis.py"]) == 6
    for module, nodes in module_nodes.items():
        for node in nodes:
            assert node.startswith(f"{module}::test_")


def test_enforce_passes_for_complete_a17_inventory() -> None:
    runner = _load_runner()
    config = runner._resolve_stage("a17")
    problems = runner._enforce(_a17_clean_parsed(), config)
    assert problems == []


def test_enforce_flags_missing_a17_rls_node() -> None:
    runner = _load_runner()
    config = runner._resolve_stage("a17")
    parsed = _a17_clean_parsed()
    module = "tests/integration/test_tenant_isolation_rls.py"
    removed = f"{module}::test_guc_does_not_leak_across_connections"
    parsed["node_ids"] = [
        node for node in parsed["node_ids"] if node != removed  # type: ignore[union-attr]
    ]
    parsed["total"] = int(parsed["total"]) - 1
    files = dict(parsed["files"])  # type: ignore[arg-type]
    files[module] -= 1
    parsed["files"] = files
    problems = runner._enforce(parsed, config)
    assert any(
        "expected exactly one execution of" in problem and removed in problem
        for problem in problems
    )
    assert any("expected 34" in problem for problem in problems)
