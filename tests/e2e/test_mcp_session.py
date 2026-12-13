"""A whole agent session over MCP stdio, including real JUnit tests and the confirm flow."""

from __future__ import annotations

import time

import pytest

from .harness.mcp import McpClient


@pytest.fixture
def session(box):
    project = box.project()
    client = McpClient(box, project)
    yield client, project
    client.close()


def test_handshake_and_discovery(session):
    client, project = session
    assert client.server["serverInfo"]["name"]
    tools = {t["name"]: t for t in client.request("tools/list")["tools"]}
    assert {"run_task", "run_test", "get_failures", "get_run_output", "cancel_run", "resolve_test"} <= set(tools)
    assert all(t["inputSchema"]["type"] == "object" and t["description"] for t in tools.values())

    tasks = client.tool("list_tasks", project=str(project), filter="compile")
    assert {t["name"] for t in tasks["tasks"]} == {"compileJava", "compileTestJava"}
    assert client.tool("describe_project", project=str(project))["root_project"] == "orders-service"


def test_run_test_against_real_junit(session):
    client, project = session
    test_file = str(project / "src/test/java/com/example/CalcTest.java")

    target = client.tool("resolve_test", project=str(project), file=test_file, line=15)
    assert target["class"] == "com.example.CalcTest" and target["method"] == "addsWrong"

    failed = client.tool("run_test", project=str(project), file=test_file, wait_seconds=300)
    assert failed["status"] == "failed", failed
    failures = client.tool("get_failures", run_id=failed["run_id"])["failures"]
    (failure,) = failures["test_failures"]
    assert (failure["file"], failure["line"]) == (test_file, 15)
    assert failures["tests"] == {"total": 2, "failed": 1, "skipped": 0}

    passed = client.tool("run_test", project=str(project), file=test_file, method="addsSmallNumbers", wait_seconds=300)
    assert passed["status"] == "success", passed

    grep = client.tool("get_run_output", run_id=failed["run_id"], grep="CalcTest > ")
    assert any("addsWrong" in line for line in grep["lines"])
    assert [r["run_id"] for r in client.tool("list_runs", project=str(project))["runs"]][:2] == [passed["run_id"], failed["run_id"]]


def test_confirm_flow_and_cancel(session):
    client, project = session
    refused = client.tool("run_task", project=str(project), task="publish", wait_seconds=60)
    assert refused["_is_error"] and "confirm" in str(refused).lower()
    assert client.tool("list_runs", project=str(project))["runs"] == []

    approved = client.tool("run_task", project=str(project), task="publish", confirm=True, wait_seconds=120)
    assert approved["status"] == "success", approved
    assert any("PUBLISHED-MARKER" in line for line in client.tool("get_run_output", run_id=approved["run_id"])["lines"])

    started = client.tool("run_task", project=str(project), task="slow")
    assert started["status"] == "running"
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if any(line.startswith("tick") for line in client.tool("get_run_output", run_id=started["run_id"])["lines"]):
            break
        time.sleep(0.3)
    client.tool("cancel_run", run_id=started["run_id"])
    assert client.tool("get_run_status", run_id=started["run_id"])["status"] == "cancelled"


def test_project_flag_pins_the_default_project(box):
    project = box.project()
    elsewhere = box.root / "elsewhere"
    elsewhere.mkdir()
    client = McpClient(box, elsewhere, "--project", str(project))
    try:
        assert client.tool("list_tasks", filter="hello")["project_dir"] == str(project)
    finally:
        assert client.close() == 0
