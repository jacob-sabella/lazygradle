"""MCP server (mcp_server/): JSON-RPC handling, tool schemas, tools, policy flow, real runs.

Most tests drive ``McpServer.handle_message`` in-process; the stdio transport, stdout
hygiene, concurrency and a real Gradle round trip run ``app.py mcp`` as a subprocess.
Config, run state and the user policy file are redirected to tmp paths.
"""

from __future__ import annotations

import io
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from gradle.gradle_manager import GradleManager
from mcp_server import server as mcp
from mcp_server.server import LATEST_PROTOCOL_VERSION, McpServer, package_version
from mcp_server.tools import TOOLS

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE = REPO_ROOT / "tests" / "fixtures" / "sample-project"

EXPECTED_TOOLS = {
    "list_projects", "list_tasks", "describe_project", "resolve_test", "run_task", "run_test",
    "get_run_status", "get_run_output", "get_failures", "list_runs", "cancel_run", "list_saved_executions",
}


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Isolated config/state/policy, cwd outside any Gradle project."""
    paths = types.SimpleNamespace(
        config=tmp_path / "config", state=tmp_path / "state", policy=tmp_path / "policy.json",
        cwd=tmp_path / "cwd",
    )
    paths.cwd.mkdir()
    monkeypatch.setenv("LAZYGRADLE_CONFIG_DIR", str(paths.config))
    monkeypatch.setenv("LAZYGRADLE_STATE_DIR", str(paths.state))
    monkeypatch.setenv("LAZYGRADLE_POLICY", str(paths.policy))
    monkeypatch.chdir(paths.cwd)
    return paths


@pytest.fixture
def project(tmp_path) -> Path:
    """Temp copy of the sample project (real gradlew)."""
    dest = tmp_path / "sample"
    shutil.copytree(FIXTURE, dest)
    return dest


# --------------------------------------------------------------------------- in-process helpers

_ids = iter(range(1, 1_000_000))


def make_server(version: str = LATEST_PROTOCOL_VERSION) -> McpServer:
    srv = McpServer(io.BytesIO())
    response = srv.handle_message(request("initialize", {"protocolVersion": version, "capabilities": {},
                                                         "clientInfo": {"name": "pytest", "version": "0"}}))
    assert "result" in response
    assert srv.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    return srv


def request(method: str, params=None) -> dict:
    msg = {"jsonrpc": "2.0", "id": next(_ids), "method": method}
    if params is not None:
        msg["params"] = params
    return msg


def call(srv: McpServer, name: str, arguments=None):
    """Call a tool; returns (result, payload) where payload is the decoded text content."""
    response = srv.handle_message(request("tools/call", {"name": name, "arguments": arguments or {}}))
    assert "result" in response, response
    result = response["result"]
    payload = json.loads(result["content"][0]["text"])
    return result, payload


def ok(srv: McpServer, name: str, arguments=None) -> dict:
    result, payload = call(srv, name, arguments)
    assert result["isError"] is False, payload
    return payload


def fails(srv: McpServer, name: str, arguments=None) -> str:
    result, payload = call(srv, name, arguments)
    assert result["isError"] is True, payload
    return payload["error"]


def _java_test(project: Path) -> Path:
    src = project / "src" / "test" / "java" / "com" / "x" / "FooTest.java"
    src.parent.mkdir(parents=True)
    src.write_text(
        "package com.x;\n"
        "class FooTest {\n"
        "    @Test\n"
        "    void adds() {\n"
        "        int a = 1;\n"
        "    }\n"
        "    @Test\n"
        "    void other() {}\n"
        "}\n"
    )
    return src


def _wait_finished(srv: McpServer, run_id: str, timeout: float = 120) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = ok(srv, "get_run_status", {"run_id": run_id})
        if status["status"] != "running":
            return status
        time.sleep(0.25)
    pytest.fail(f"run {run_id} did not finish")


# --------------------------------------------------------------------------- protocol


@pytest.mark.parametrize("requested,expected", [
    ("2024-11-05", "2024-11-05"),
    ("2025-03-26", "2025-03-26"),
    ("2025-06-18", "2025-06-18"),
    ("1999-01-01", LATEST_PROTOCOL_VERSION),
])
def test_initialize_negotiates_version(requested, expected):
    srv = McpServer(io.BytesIO())
    response = srv.handle_message(request("initialize", {"protocolVersion": requested, "capabilities": {}}))
    result = response["result"]
    assert result["protocolVersion"] == expected
    assert result["capabilities"] == {"tools": {"listChanged": False}}
    assert result["serverInfo"] == {"name": "lazygradle", "version": package_version()}
    assert package_version() not in ("", "0.0.0")


def test_initialize_requires_protocol_version():
    response = McpServer(io.BytesIO()).handle_message(request("initialize", {}))
    assert response["error"]["code"] == -32602


def test_ping_and_unknown_method():
    srv = make_server()
    ping = request("ping")
    assert srv.handle_message(ping) == {"jsonrpc": "2.0", "id": ping["id"], "result": {}}
    response = srv.handle_message(request("resources/list"))
    assert response["error"]["code"] == -32601


@pytest.mark.parametrize("message,code", [
    ({"id": 1, "method": "ping"}, -32600),                     # missing jsonrpc
    ({"jsonrpc": "2.0", "id": 1, "method": 5}, -32600),          # method not a string
    ({"jsonrpc": "2.0", "id": None, "method": "ping"}, -32600),  # null id
    ({"jsonrpc": "2.0", "id": 1}, -32600),                       # no method, no result
    (["not", "an", "object"][0], -32600),                        # not an object
    ({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": [1]}, -32602),
    ({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "nope"}}, -32602),
    ({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {}}, -32602),
    ({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_runs", "arguments": [1]}},
     -32602),
])
def test_invalid_requests(message, code):
    response = make_server().handle_message(message)
    assert response["error"]["code"] == code


def test_notifications_and_client_responses_get_no_reply():
    srv = make_server()
    assert srv.handle_message({"jsonrpc": "2.0", "method": "notifications/cancelled",
                               "params": {"requestId": 1}}) is None
    assert srv.handle_message({"jsonrpc": "2.0", "method": "some/unknown"}) is None
    assert srv.handle_message({"jsonrpc": "2.0", "id": 9, "result": {}}) is None


def test_handle_line_parse_errors_and_batch():
    out = io.BytesIO()
    srv = McpServer(out)
    srv.handle_line(b"{not json\n")
    srv.handle_line(b"\xff\xfe\n")
    srv.handle_line(b"   \n")  # blank lines are ignored
    srv.handle_line(b"[]\n")
    srv.handle_line(b'[{"jsonrpc":"2.0","id":"a","method":"ping"},{"jsonrpc":"2.0","method":"x"}]\n')
    lines = [json.loads(line) for line in out.getvalue().decode("utf-8").splitlines()]
    assert [m["error"]["code"] for m in lines[:2]] == [-32700, -32700]
    assert lines[0]["id"] is None
    assert lines[2]["error"]["code"] == -32600
    assert lines[3] == [{"jsonrpc": "2.0", "id": "a", "result": {}}]
    assert len(lines) == 4


def test_tools_list_schemas_are_valid():
    response = make_server("2025-06-18").handle_message(request("tools/list"))
    tools = response["result"]["tools"]
    assert {t["name"] for t in tools} == EXPECTED_TOOLS
    for tool in tools:
        assert len(tool["description"]) > 60, tool["name"]
        schema = tool["inputSchema"]
        assert schema["type"] == "object" and schema["additionalProperties"] is False
        assert set(schema.get("required", [])) <= set(schema["properties"])
        for name, prop in schema["properties"].items():
            assert prop.get("type") in ("string", "integer", "number", "boolean", "array"), (tool["name"], name)
            assert prop.get("description"), (tool["name"], name)
            if prop["type"] == "array":
                assert prop["items"] == {"type": "string"}
        assert set(tool["annotations"]) == {"readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"}
        json.dumps(tool)
    by_name = {t["name"]: t for t in tools}
    run = by_name["run_task"]["inputSchema"]
    assert run["required"] == ["task"]
    assert run["properties"]["wait_seconds"]["maximum"] == 600
    assert by_name["get_run_output"]["inputSchema"]["properties"]["tail"]["maximum"] == 2000
    assert by_name["run_task"]["annotations"]["readOnlyHint"] is False
    assert by_name["get_run_status"]["annotations"]["readOnlyHint"] is True


def test_old_protocol_has_no_annotations_or_structured_content(env):
    srv = make_server("2024-11-05")
    tools = srv.handle_message(request("tools/list"))["result"]["tools"]
    assert all("annotations" not in t for t in tools)
    result, payload = call(srv, "list_runs")
    assert "structuredContent" not in result and payload == {"project_dir": None, "runs": []}


def test_structured_content_matches_text(env):
    result, payload = call(make_server("2025-06-18"), "list_runs")
    assert result["structuredContent"] == payload
    assert result["content"][0]["type"] == "text"
    assert "\n" not in result["content"][0]["text"]  # compact JSON


@pytest.mark.parametrize("name,arguments,needle", [
    ("run_task", {}, "missing required argument 'task'"),
    ("run_task", {"task": "hello", "wait_seconds": 601}, "<= 600"),
    ("run_task", {"task": "hello", "args": "-Pfoo=1"}, "type array"),
    ("run_task", {"task": "hello", "args": [1]}, "args[0]"),
    ("run_task", {"task": "hello", "confirm": "yes"}, "type boolean"),
    ("get_run_output", {"run_id": "x", "tail": 0}, ">= 1"),
    ("get_run_output", {"run_id": "x", "tail": True}, "type integer"),
    ("list_runs", {"bogus": 1}, "unknown argument 'bogus'"),
])
def test_invalid_tool_arguments_are_tool_errors(env, name, arguments, needle):
    assert needle in fails(make_server(), name, arguments)


def test_tool_registry_matches_expected():
    assert {t.name for t in TOOLS} == EXPECTED_TOOLS


# --------------------------------------------------------------------------- read-only tools


def test_list_projects_and_saved_executions(env, project):
    srv = make_server()
    assert ok(srv, "list_projects") == {"projects": [], "default_project": None}
    manager = GradleManager()
    manager.add_project(str(project))
    manager.select_project(str(project))
    manager.save_execution_config("withParams", "both", ["-Pfoo=1"], {"SECRET_TOKEN": "s3cr3t"})
    doc = ok(srv, "list_projects")
    assert doc["projects"] == [{"project_dir": str(project), "selected": True, "exists": True,
                                "cached_task_count": 0, "saved_count": 1}]
    assert doc["default_project"] == str(project)  # cwd is outside any project -> selected project
    saved = ok(srv, "list_saved_executions")
    assert saved["project_dir"] == str(project)
    assert saved["saved"][0]["args"] == ["-Pfoo=1"]
    assert saved["saved"][0]["env_var_names"] == ["SECRET_TOKEN"]
    assert "s3cr3t" not in json.dumps(saved)


def test_cwd_project_wins_over_selected(env, project, tmp_path, monkeypatch):
    other = tmp_path / "other"
    shutil.copytree(FIXTURE, other)
    manager = GradleManager()
    manager.add_project(str(other))
    manager.select_project(str(other))
    monkeypatch.chdir(project)
    assert ok(make_server(), "list_projects")["default_project"] == str(project)


def test_no_project_is_tool_error(env):
    assert "no project" in fails(make_server(), "describe_project")
    assert "does not exist" in fails(make_server(), "list_tasks", {"project": str(env.cwd / "missing")})


def test_describe_project(env, project):
    doc = ok(make_server(), "describe_project", {"project": str(project)})
    assert doc["project_dir"] == str(project)
    assert doc["gradlew"]["exists"] is True
    assert doc["modules"][0]["path"] == ":"


def test_list_tasks_real_gradle(env, project):
    srv = make_server()
    doc = ok(srv, "list_tasks", {"project": str(project), "filter": "GRADLEERROR"})
    assert doc["project_dir"] == str(project)
    assert doc["tasks"] == [{"name": "failing", "description": "Exits non-zero — exercises GradleError surface."}]
    doc = ok(srv, "list_tasks", {"project": str(project), "filter": "with"})  # served from the cache now
    assert [t["name"] for t in doc["tasks"]] == ["withParams"]
    assert ok(srv, "list_projects")["projects"][0]["cached_task_count"] > 4


def test_resolve_test(env, project):
    src = _java_test(project)
    srv = make_server()
    doc = ok(srv, "resolve_test", {"file": str(src), "line": 5})  # project found from the file
    assert doc["project_dir"] == str(project)
    assert doc["task"] == ":test" and doc["class"] == "com.x.FooTest" and doc["method"] == "adds"
    assert doc["command"] == ["./gradlew", ":test", "--tests", "com.x.FooTest.adds"]
    doc = ok(srv, "resolve_test", {"project": str(project), "file": "src/test/java/com/x/FooTest.java",
                                   "method": "other"})
    assert doc["args"] == [":test", "--tests", "com.x.FooTest.other"]
    assert "not both" in fails(srv, "resolve_test", {"file": str(src), "method": "a", "line": 3})
    assert "source file" in fails(srv, "resolve_test", {"project": str(project),
                                                        "file": str(project / "build.gradle")})


def test_unknown_run_ids_and_empty_history(env, project):
    srv = make_server()
    for name in ("get_run_status", "get_run_output", "cancel_run", "get_failures"):
        assert "unknown run id" in fails(srv, name, {"run_id": "20000101-000000-000000-abcdef"})
    assert "no runs recorded" in fails(srv, "get_failures", {"project": str(project)})
    assert ok(srv, "list_runs", {"project": str(project)}) == {"project_dir": str(project), "runs": []}


# --------------------------------------------------------------------------- policy


def test_policy_deny_and_arg_validation(env, project):
    srv = make_server()
    (project / ".lazygradle.json").write_text(json.dumps({"policy": {"deny": ["hello"]}}))
    error = fails(srv, "run_task", {"project": str(project), "task": "hello", "confirm": True})
    assert "refused by policy" in error and "denied" in error
    error = fails(srv, "run_task", {"project": str(project), "task": "withParams",
                                    "args": ["--project-dir", "/"], "confirm": True})
    assert "--project-dir" in error
    assert "-I" in fails(srv, "run_task", {"project": str(project), "task": "withParams", "args": ["-I", "x.gradle"]})
    assert ok(srv, "list_runs") == {"project_dir": None, "runs": []}  # nothing was started


def test_policy_confirm_flow(env, project):
    srv = make_server()
    env.policy.write_text(json.dumps({"confirm": ["withParams"]}))
    args = {"project": str(project), "task": "withParams", "args": ["-Pfoo=7"], "wait_seconds": 120}
    error = fails(srv, "run_task", args)
    assert "requires confirmation" in error and "confirm: true" in error and "-Pfoo=7" in error
    assert ok(srv, "list_runs")["runs"] == []
    doc = ok(srv, "run_task", {**args, "confirm": True})
    assert doc["status"] == "success" and doc["exit_code"] == 0
    assert doc["policy"]["action"] == "confirm"
    assert "foo=7 bar=<unset>" in doc["output_tail"]
    assert len(doc["output_tail"]) <= 20


def test_builtin_confirm_for_publish(env, project):
    error = fails(make_server(), "run_task", {"project": str(project), "task": "publish"})
    assert "requires confirmation" in error


# --------------------------------------------------------------------------- real runs (in-process)


def test_run_task_background_status_output_failures(env, project):
    srv = make_server()
    doc = ok(srv, "run_task", {"project": str(project), "task": "failing"})  # wait_seconds 0
    assert doc["status"] == "running" and doc["run_id"] and "get_run_status" in doc["hint"]
    status = _wait_finished(srv, doc["run_id"])
    assert status["status"] == "failed" and status["exit_code"] == 1
    assert "BUILD FAILED" in status["summary"]
    assert status["gradle_args"] == ["--console=plain"]

    failures = ok(srv, "get_failures", {"run_id": doc["run_id"]})
    assert failures["failures"]["failed_tasks"] == [":failing"]
    assert "intentional fixture failure" in failures["failures"]["what_went_wrong"]
    assert ok(srv, "get_failures", {"project": str(project)})["run_id"] == doc["run_id"]  # latest

    output = ok(srv, "get_run_output", {"run_id": doc["run_id"], "grep": r"intentional\s+fixture", "tail": 1})
    assert output["returned"] == 1 and output["matched_lines"] >= 1
    assert "intentional fixture failure" in output["lines"][0]
    assert output["total_lines"] > output["returned"]
    assert "invalid grep regex" in fails(srv, "get_run_output", {"run_id": doc["run_id"], "grep": "("})

    runs = ok(srv, "list_runs", {"limit": 5})["runs"]
    assert [r["run_id"] for r in runs] == [doc["run_id"]]


def test_cancel_run(env, project):
    srv = make_server()
    doc = ok(srv, "run_task", {"project": str(project), "task": "slow"})
    cancelled = ok(srv, "cancel_run", {"run_id": doc["run_id"]})
    assert cancelled == {"run_id": doc["run_id"], "cancelled": True, "status": "cancelled"}
    again = ok(srv, "cancel_run", {"run_id": doc["run_id"]})
    assert again["cancelled"] is False and again["reason"] == "run is not running"


def test_run_test_invalid_target(env, project):
    assert "source file" in fails(make_server(), "run_test", {"project": str(project),
                                                              "file": str(project / "build.gradle")})


# --------------------------------------------------------------------------- stdio subprocess


class StdioClient:
    """Runs ``app.py mcp`` and exchanges newline-delimited JSON-RPC with it."""

    def __init__(self, env_paths, cwd: Path):
        env = dict(os.environ)
        env.update({"LAZYGRADLE_CONFIG_DIR": str(env_paths.config), "LAZYGRADLE_STATE_DIR": str(env_paths.state),
                    "LAZYGRADLE_POLICY": str(env_paths.policy), "PYTHONUNBUFFERED": "1"})
        self.proc = subprocess.Popen([sys.executable, str(REPO_ROOT / "app.py"), "mcp"], cwd=str(cwd), env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.raw_lines: list = []
        self.messages: "queue.Queue[dict]" = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.proc.stdout:
            self.raw_lines.append(line)
            self.messages.put(json.loads(line))

    def send(self, message) -> None:
        data = message if isinstance(message, bytes) else (json.dumps(message) + "\n").encode("utf-8")
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def receive(self, timeout: float = 60) -> dict:
        return self.messages.get(timeout=timeout)

    def request(self, method: str, params=None, timeout: float = 60) -> dict:
        msg = request(method, params)
        self.send(msg)
        response = self.receive(timeout)
        assert response.get("id") == msg["id"], response
        return response

    def tool(self, name: str, arguments=None, timeout: float = 60) -> dict:
        response = self.request("tools/call", {"name": name, "arguments": arguments or {}}, timeout)
        result = response["result"]
        assert result["isError"] is False, result
        return result["structuredContent"]

    def close(self) -> tuple:
        self.proc.stdin.close()
        code = self.proc.wait(timeout=30)
        return code, self.proc.stderr.read().decode("utf-8", "replace")


@pytest.fixture
def client(env, project):
    c = StdioClient(env, project)
    yield c
    if c.proc.poll() is None:
        c.proc.kill()
        c.proc.wait()


def test_stdio_handshake_errors_and_round_trip(client, project):
    init = client.request("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                         "clientInfo": {"name": "pytest", "version": "0"}})
    assert init["result"]["protocolVersion"] == "2025-03-26"
    assert init["result"]["serverInfo"]["version"] == package_version()
    client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    client.send(b"this is not json\n")
    assert client.receive()["error"]["code"] == -32700
    assert client.request("bogus/method")["error"]["code"] == -32601
    assert len(client.request("tools/list")["result"]["tools"]) == len(EXPECTED_TOOLS)

    # 2025-03-26 has no structuredContent: read the text content instead.
    response = client.request("tools/call", {"name": "run_task", "arguments": {"task": "failing"}})
    assert "structuredContent" not in response["result"]
    started = json.loads(response["result"]["content"][0]["text"])
    assert started["status"] == "running" and started["project_dir"] == str(project)  # cwd project
    run_id = started["run_id"]
    deadline = time.monotonic() + 120
    while True:
        response = client.request("tools/call", {"name": "get_run_status", "arguments": {"run_id": run_id}})
        status = json.loads(response["result"]["content"][0]["text"])
        if status["status"] != "running" or time.monotonic() > deadline:
            break
        time.sleep(0.25)
    assert status["status"] == "failed"
    response = client.request("tools/call", {"name": "get_failures", "arguments": {"run_id": run_id}})
    failures = json.loads(response["result"]["content"][0]["text"])
    assert failures["failures"]["failed_tasks"] == [":failing"]

    code, stderr = client.close()
    assert code == 0
    assert "serving MCP" in stderr
    for line in client.raw_lines:  # stdout carried nothing but JSON-RPC messages
        assert json.loads(line)["jsonrpc"] == "2.0"


def test_stdio_long_wait_does_not_block_other_requests(client, project):
    client.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
    slow = request("tools/call", {"name": "run_task", "arguments": {"task": "slow", "wait_seconds": 120}})
    client.send(slow)
    # The policy check first lists the project's tasks (abbreviation expansion), so poll
    # until the run exists; every answer arrives while run_task is still waiting.
    deadline = time.monotonic() + 90
    runs = {"runs": []}
    while not runs["runs"] and time.monotonic() < deadline:
        time.sleep(0.2)
        runs = client.tool("list_runs", {}, timeout=30)
    assert runs["runs"] and runs["runs"][0]["task"] == "slow"
    status = client.tool("get_run_status", {"run_id": runs["runs"][0]["run_id"]}, timeout=30)
    assert status["status"] == "running"
    final = client.receive(timeout=120)
    assert final["id"] == slow["id"]
    assert final["result"]["structuredContent"]["status"] == "success"
    assert final["result"]["structuredContent"]["run_id"] == status["run_id"]
    code, _ = client.close()
    assert code == 0


def test_claim_stdio_redirects_stray_output(tmp_path):
    script = (
        "import subprocess, sys\n"
        "from mcp_server import server\n"
        "protocol_in, protocol_out = server._claim_stdio()\n"
        "print('stray print')\n"
        "subprocess.run(['echo', 'child output'])\n"
        "assert sys.stdin.read() == ''\n"
        "protocol_out.write(protocol_in.readline())\n"
        "protocol_out.flush()\n"
    )
    proc = subprocess.run([sys.executable, "-c", script], cwd=str(REPO_ROOT), input=b'{"x":1}\n',
                          capture_output=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == b'{"x":1}\n'
    assert b"stray print" in proc.stderr and b"child output" in proc.stderr


def test_serve_with_explicit_streams(env):
    stdin = io.BytesIO(
        b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05"}}\n'
        b'{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"list_runs","arguments":{}}}\n'
    )
    stdout = io.BytesIO()
    assert mcp.serve(stdin, stdout) == 0  # waits for the threaded tools/call before returning
    replies = {m["id"]: m for m in map(json.loads, stdout.getvalue().decode("utf-8").splitlines())}
    assert replies[1]["result"]["protocolVersion"] == "2024-11-05"
    assert json.loads(replies[2]["result"]["content"][0]["text"])["runs"] == []


# --------------------------------------------------------------------------- regression: review findings


def _finished_run(lines) -> str:
    from gradle.run_store import RunStore

    store = RunStore()
    rid = store.create_run(os.getcwd(), "big")["run_id"]
    for line in lines:
        store.append_output(rid, line)
    store.finish_run(rid, "success", 0)
    return rid


def test_nan_and_infinity_are_parse_errors():
    out = io.BytesIO()
    srv = McpServer(out)
    srv.handle_line(b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"run_task",'
                    b'"arguments":{"task":"hello","wait_seconds":NaN}}}\n', threaded=False)
    srv.handle_line(b'{"jsonrpc":"2.0","id":2,"method":"ping","params":{"x":Infinity}}\n', threaded=False)
    codes = [json.loads(line)["error"]["code"] for line in out.getvalue().splitlines()]
    assert codes == [-32700, -32700]


def test_non_finite_numbers_fail_validation():
    from mcp_server.tools import TOOLS_BY_NAME, validate_arguments

    schema = TOOLS_BY_NAME["run_task"].input_schema
    assert "finite" in validate_arguments(schema, {"task": "x", "wait_seconds": float("nan")})
    assert "finite" in validate_arguments(schema, {"task": "x", "wait_seconds": float("inf")})


def test_batches_rejected_once_2025_06_18_is_negotiated():
    srv = make_server("2025-06-18")
    srv._output = out = io.BytesIO()
    srv.handle_line(b'[{"jsonrpc":"2.0","id":"a","method":"ping"}]\n')
    assert json.loads(out.getvalue())["error"]["code"] == -32600


def test_batch_with_tool_call_does_not_block_the_reader(env, monkeypatch):
    from mcp_server import tools

    release = threading.Event()
    monkeypatch.setattr(tools.TOOLS_BY_NAME["list_projects"], "handler",
                        lambda args: release.wait(10) and {"ok": True})
    srv = make_server("2024-11-05")
    srv._output = out = io.BytesIO()
    srv.handle_line(b'[{"jsonrpc":"2.0","id":"b1","method":"tools/call","params":{"name":"list_projects"}}]\n')
    srv.handle_line(b'{"jsonrpc":"2.0","id":"p","method":"ping"}\n')  # answered while the batch waits
    assert json.loads(out.getvalue().splitlines()[0])["id"] == "p"
    release.set()
    srv.drain(10)
    batch = json.loads(out.getvalue().splitlines()[1])
    assert batch[0]["id"] == "b1" and batch[0]["result"]["isError"] is False


def test_catastrophic_grep_times_out_without_freezing(env, monkeypatch):
    from mcp_server import tools

    monkeypatch.setattr(tools, "GREP_TIMEOUT_SECONDS", 1.0)
    rid = _finished_run(["x" * 3000] * 50)
    srv = make_server()
    started = time.monotonic()
    error = fails(srv, "get_run_output", {"run_id": rid, "grep": "(x+x+)+y"})
    assert "took longer" in error and time.monotonic() - started < 10
    assert ok(srv, "get_run_output", {"run_id": rid, "grep": "^x+$", "tail": 1})["matched_lines"] == 50


def test_run_output_response_is_size_capped(env):
    from mcp_server.tools import MAX_RESPONSE_CHARS

    rid = _finished_run([f"{i:05d}" + "y" * 3000 for i in range(2000)])
    doc = ok(make_server(), "get_run_output", {"run_id": rid, "tail": 2000})
    assert doc["truncated"] is True and doc["returned"] < 2000
    assert sum(len(line) + 1 for line in doc["lines"]) <= MAX_RESPONSE_CHARS
    assert doc["lines"][-1].startswith("01999")  # the newest lines are kept


def test_shutdown_cancels_runs_started_by_the_session(env, monkeypatch):
    from mcp_server import tools

    cancelled = []
    monkeypatch.setattr("gradle.run_service.cancel_run",
                        lambda run_id, store=None: cancelled.append(run_id) or run_id == "r1")
    monkeypatch.setattr(tools, "_session_runs", ["r1", "r2"])
    assert tools.cancel_session_runs() == ["r1"]
    assert cancelled == ["r1", "r2"] and tools._session_runs == []


def test_policy_checks_tasks_in_args_and_abbreviations(env, project):
    srv = make_server()
    error = fails(srv, "run_task", {"project": str(project), "task": "hello", "args": ["publish"]})
    assert "requires confirmation" in error and "from the arguments" in error
    (env.policy).write_text(json.dumps({"deny": ["slow"]}))
    error = fails(srv, "run_task", {"project": str(project), "task": "slo"})  # Gradle would expand to 'slow'
    assert "refused by policy" in error and "resolves to 'slow'" in error


def test_project_flag_pins_default_project(env, project, monkeypatch):
    from cli.main import MCP_PROJECT_ENV
    from mcp_server.tools import default_project_dir

    monkeypatch.setenv(MCP_PROJECT_ENV, str(project))
    assert default_project_dir() == str(project)
