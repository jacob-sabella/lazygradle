"""MCP tool definitions and implementations for LazyGradle.

Each tool is a ``Tool`` with a JSON Schema ``input_schema`` and a handler taking the
validated arguments dict and returning a JSON-serialisable dict. Handlers raise
``ToolError`` for failures the caller should see (reported as ``isError: true``).

Tools call the core modules (gradle/*) and the CLI helpers (cli/*) directly; nothing
here shells out to the ``lazygradle`` command.
"""

import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from cli.main import _saved_view
from cli.output import clean_lines, run_info
from cli.project import CliError, find_gradle_root, make_manager, resolve_project_dir
from cli.runner import build_result

MAX_WAIT_SECONDS = 600
POLL_INTERVAL = 0.25
RESULT_TAIL = 20  # output lines included in a finished run_task/run_test result
STATUS_TAIL = 5  # recent output lines included in get_run_status while running
DEFAULT_OUTPUT_TAIL = 100
MAX_OUTPUT_TAIL = 2000
MAX_LINE_CHARS = 1000
MAX_TASKS = 300
DEFAULT_RUNS = 20
MAX_RUNS = 200
MAX_RESPONSE_CHARS = 200_000  # budget for the lines of one get_run_output response
MAX_GREP_CHARS = 4000  # characters of each line searched by grep
GREP_TIMEOUT_SECONDS = 5.0

# Serialises operations that write the shared config file (task cache refresh).
_config_lock = threading.Lock()

# Runs started by this server process; still-running ones are cancelled on shutdown.
_session_runs: List[str] = []
_session_lock = threading.Lock()

# Runs in a child process so a pathological regex (catastrophic backtracking holds the
# GIL) can be killed by the timeout instead of freezing the server.
_GREP_SCRIPT = (
    "import json, re, sys\n"
    "data = json.load(sys.stdin)\n"
    "pattern = re.compile(data['pattern'])\n"
    "json.dump([i for i, line in enumerate(data['lines']) if pattern.search(line)], sys.stdout)\n"
)


class ToolError(Exception):
    """A tool failure reported to the client as a result with ``isError: true``."""


@dataclass
class Tool:
    name: str
    description: str
    input_schema: Dict[str, Any]
    handler: Callable[[Dict[str, Any]], Dict[str, Any]]
    read_only: bool = True
    destructive: bool = False
    idempotent: bool = True

    def definition(self, with_annotations: bool) -> Dict[str, Any]:
        doc: Dict[str, Any] = {"name": self.name, "description": self.description,
                               "inputSchema": self.input_schema}
        if with_annotations:
            doc["annotations"] = {
                "readOnlyHint": self.read_only,
                "destructiveHint": self.destructive,
                "idempotentHint": self.idempotent,
                "openWorldHint": False,
            }
        return doc


# --------------------------------------------------------------------------- schemas

_PROJECT = {
    "type": "string",
    "description": "Gradle project directory (absolute, or relative to the server's working "
                   "directory). Optional: defaults to the project the server was started with "
                   "(--project), else the Gradle project containing the server's working "
                   "directory, else the project selected in LazyGradle.",
}
_RUN_ID = {"type": "string", "minLength": 1, "description": "Run id returned by run_task, run_test or list_runs."}
_WAIT = {
    "type": "number", "minimum": 0, "maximum": MAX_WAIT_SECONDS, "default": 0,
    "description": "Seconds to wait for the run to finish before returning (0-600). 0 returns the "
                   "run_id immediately; if the run is still going when the wait ends, poll "
                   "get_run_status.",
}
_CONFIRM = {
    "type": "boolean", "default": False,
    "description": "Set to true only after the user has explicitly approved a run that a previous "
                   "call reported as needing confirmation.",
}
_TEST_FILE = {"type": "string", "minLength": 1,
              "description": "Test source file (.java/.kt/.groovy/.scala), absolute or relative to the project."}
_TEST_METHOD = {"type": "string", "minLength": 1, "description": "Test method name. Do not combine with line."}
_TEST_LINE = {"type": "integer", "minimum": 1,
              "description": "1-based line number inside a test method; the enclosing method is used. "
                             "Do not combine with method."}


def _schema(properties: Dict[str, Any], required: Optional[List[str]] = None) -> Dict[str, Any]:
    schema: Dict[str, Any] = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        schema["required"] = required
    return schema


# --------------------------------------------------------------------------- validation


def _type_ok(value: Any, expected: str) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return True


def _check_value(name: str, value: Any, spec: Dict[str, Any]) -> Optional[str]:
    expected = spec.get("type")
    if expected and not _type_ok(value, expected):
        return f"'{name}' must be of type {expected}"
    if expected in ("integer", "number"):
        if isinstance(value, float) and not math.isfinite(value):
            return f"'{name}' must be a finite number"
        if "minimum" in spec and value < spec["minimum"]:
            return f"'{name}' must be >= {spec['minimum']}"
        if "maximum" in spec and value > spec["maximum"]:
            return f"'{name}' must be <= {spec['maximum']}"
    if expected == "string" and len(value) < spec.get("minLength", 0):
        return f"'{name}' must not be empty"
    if expected == "array" and "items" in spec:
        for i, item in enumerate(value):
            problem = _check_value(f"{name}[{i}]", item, spec["items"])
            if problem:
                return problem
    return None


def validate_arguments(schema: Dict[str, Any], arguments: Dict[str, Any]) -> Optional[str]:
    """Check ``arguments`` against one of this module's (flat) object schemas.

    Returns a problem description, or None when valid.
    """
    properties = schema.get("properties", {})
    for name in schema.get("required", []):
        if name not in arguments:
            return f"missing required argument '{name}'"
    for name, value in arguments.items():
        if name not in properties:
            if schema.get("additionalProperties") is False:
                return f"unknown argument '{name}'"
            continue
        if value is None and name not in schema.get("required", []):
            continue  # treat explicit null like an omitted optional argument
        problem = _check_value(name, value, properties[name])
        if problem:
            return problem
    return None


# --------------------------------------------------------------------------- helpers


def default_project_dir() -> str:
    """``lazygradle --project DIR mcp``'s project, else the Gradle root above the server's
    cwd, else the project selected in the config (the same order as the CLI)."""
    from cli.main import MCP_PROJECT_ENV

    pinned = os.environ.get(MCP_PROJECT_ENV)
    if pinned:
        return resolve_project_dir(pinned)
    return resolve_project_dir(None, make_manager())


def project_dir_for(project: Optional[str]) -> str:
    try:
        return resolve_project_dir(project) if project else default_project_dir()
    except CliError as e:
        raise ToolError(e.message) from None


def _store():
    from gradle.run_store import RunStore

    return RunStore()


def _get_record(store, run_id: str) -> Dict[str, Any]:
    record = store.get_run(run_id)
    if record is None:
        raise ToolError(f"unknown run id: {run_id}; use list_runs to see recent runs")
    return record


def _clip_line(line: str) -> str:
    return line if len(line) <= MAX_LINE_CHARS else line[:MAX_LINE_CHARS] + "...[clipped]"


def _tail(lines: List[str], n: int) -> List[str]:
    return [_clip_line(line) for line in (lines[-n:] if n > 0 else [])]


def _policy_info(decision) -> Dict[str, Any]:
    return {"action": decision.action, "reason": decision.reason, "matched": decision.matched}


# --------------------------------------------------------------------------- read-only tools


def list_projects(args: Dict[str, Any]) -> Dict[str, Any]:
    manager = make_manager()
    selected = manager.get_selected_project()
    projects = [
        {
            "project_dir": path,
            "selected": path == selected,
            "exists": os.path.isdir(path),
            "cached_task_count": len(project.tasks),
            "saved_count": len(project.saved_executions),
        }
        for path, project in manager.list_all_projects().items()
    ]
    return {"projects": projects, "default_project": _safe_default_project()}


def _safe_default_project() -> Optional[str]:
    try:
        return default_project_dir()
    except CliError:
        return None


def list_tasks(args: Dict[str, Any]) -> Dict[str, Any]:
    manager = make_manager()
    project_dir = project_dir_for(args.get("project"))
    info = manager.get_project_info(project_dir)
    if args.get("refresh") or info is None or not info.tasks:
        with _config_lock:
            manager = make_manager()  # re-read config under the lock
            manager.add_project(project_dir)
            error = manager.update_project_tasks(project_dir)
            if error:
                raise ToolError(f"Gradle could not list tasks: {error}")
            info = manager.get_project_info(project_dir)
    tasks = [{"name": t.name, "description": t.description or ""} for t in info.tasks]
    needle = (args.get("filter") or "").lower()
    if needle:
        tasks = [t for t in tasks if needle in t["name"].lower() or needle in t["description"].lower()]
    result: Dict[str, Any] = {"project_dir": project_dir, "total": len(tasks), "tasks": tasks[:MAX_TASKS]}
    if len(tasks) > MAX_TASKS:
        result["truncated"] = True
        result["hint"] = f"only the first {MAX_TASKS} tasks are shown; narrow with 'filter'"
    return result


def describe_project_tool(args: Dict[str, Any]) -> Dict[str, Any]:
    from gradle.introspect import describe_project

    project_dir = project_dir_for(args.get("project"))
    return describe_project(project_dir, manager=make_manager())


def _test_project_and_file(args: Dict[str, Any]):
    file_path = args["file"]
    if args.get("method") is not None and args.get("line") is not None:
        raise ToolError("pass either 'method' or 'line', not both")
    if args.get("project"):
        project_dir = project_dir_for(args["project"])
    else:
        candidate = os.path.abspath(file_path)
        root = find_gradle_root(candidate) if os.path.exists(candidate) else None
        project_dir = root or project_dir_for(None)
    if not os.path.isabs(file_path) and os.path.exists(file_path):
        file_path = os.path.abspath(file_path)
    return project_dir, file_path


def _resolve_target(args: Dict[str, Any]):
    from gradle.test_target import TestTargetError, resolve_test_target

    project_dir, file_path = _test_project_and_file(args)
    try:
        target = resolve_test_target(project_dir, file_path, method=args.get("method"), line=args.get("line"))
    except TestTargetError as e:
        raise ToolError(str(e)) from None
    return project_dir, target


def resolve_test(args: Dict[str, Any]) -> Dict[str, Any]:
    project_dir, target = _resolve_target(args)
    return {"project_dir": project_dir, **target, "command": ["./gradlew", *target["args"]]}


def get_run_status(args: Dict[str, Any]) -> Dict[str, Any]:
    store = _store()
    record = _get_record(store, args["run_id"])
    info = run_info(record, store)
    if record.get("status") == "running":
        info["recent_output"] = _tail(clean_lines(store.read_output(record["run_id"], tail=STATUS_TAIL * 4)),
                                      STATUS_TAIL)
    else:
        info["summary"] = build_result(store, record, tail=0)["failures"].get("summary")
    return info


def get_run_output(args: Dict[str, Any]) -> Dict[str, Any]:
    store = _store()
    record = _get_record(store, args["run_id"])
    tail = args.get("tail")
    tail = DEFAULT_OUTPUT_TAIL if tail is None else tail
    lines = clean_lines(store.read_output(record["run_id"]))
    result: Dict[str, Any] = {"run_id": record["run_id"], "status": record.get("status"),
                              "total_lines": len(lines)}
    if args.get("grep"):
        lines = _grep(args["grep"], lines)
        result["matched_lines"] = len(lines)
    selected = _budget(_tail(lines, tail), MAX_RESPONSE_CHARS)
    result["returned"] = len(selected)
    result["truncated"] = len(selected) < len(lines)
    result["lines"] = selected
    return result


def _budget(lines: List[str], max_chars: int) -> List[str]:
    """The last lines of ``lines`` whose total length fits in ``max_chars``."""
    kept: List[str] = []
    used = 0
    for line in reversed(lines):
        used += len(line) + 1
        if used > max_chars:
            break
        kept.append(line)
    kept.reverse()
    return kept


def _grep(expression: str, lines: List[str]) -> List[str]:
    """Lines matching ``expression`` (first MAX_GREP_CHARS of each), searched in a child
    process that is killed after GREP_TIMEOUT_SECONDS."""
    try:
        re.compile(expression)
    except re.error as e:
        raise ToolError(f"invalid grep regex: {e}") from None
    payload = json.dumps({"pattern": expression, "lines": [line[:MAX_GREP_CHARS] for line in lines]})
    try:
        proc = subprocess.run([sys.executable, "-I", "-c", _GREP_SCRIPT], input=payload,
                              capture_output=True, text=True, timeout=GREP_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise ToolError(f"grep regex took longer than {GREP_TIMEOUT_SECONDS:g}s; use a simpler pattern") from None
    except OSError as e:
        raise ToolError(f"grep failed: {e}") from None
    if proc.returncode != 0:
        raise ToolError(f"grep failed: {proc.stderr.strip()[-500:]}")
    return [lines[i] for i in json.loads(proc.stdout)]


def get_failures(args: Dict[str, Any]) -> Dict[str, Any]:
    store = _store()
    if args.get("run_id"):
        record = _get_record(store, args["run_id"])
    else:
        project_dir = project_dir_for(args.get("project"))
        runs = store.list_runs(project_dir, limit=1)
        if not runs:
            raise ToolError(f"no runs recorded for {project_dir}")
        record = runs[0]
    result = build_result(store, record, tail=0)
    doc = {key: result[key] for key in ("run_id", "project_dir", "task", "status", "exit_code", "failures")}
    if record.get("status") == "running":
        doc["note"] = "run is still in progress; failures reflect output so far"
    return doc


def list_runs(args: Dict[str, Any]) -> Dict[str, Any]:
    store = _store()
    limit = args.get("limit") or DEFAULT_RUNS
    project_dir = project_dir_for(args["project"]) if args.get("project") else None
    runs = [run_info(r, store) for r in store.list_runs(project_dir, limit=limit)]
    return {"project_dir": project_dir, "runs": runs}


def list_saved_executions(args: Dict[str, Any]) -> Dict[str, Any]:
    manager = make_manager()
    project_dir = project_dir_for(args.get("project"))
    project = manager.get_project_info(project_dir)
    saved = [_saved_view(s) for s in (project.saved_executions if project else [])]
    return {"project_dir": project_dir, "saved": saved}


# --------------------------------------------------------------------------- running


def _injected_args(user_args: List[str]) -> List[str]:
    return [] if any(a.startswith("--console") for a in user_args) else ["--console=plain"]


def _wait_for(store, run_id: str, wait_seconds: float) -> Dict[str, Any]:
    deadline = time.monotonic() + wait_seconds
    record = store.get_run(run_id)
    while record is not None and record.get("status") == "running":
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(POLL_INTERVAL, remaining))
        record = store.get_run(run_id) or record
    return record


def start_and_wait(project_dir: str, task: str, user_args: List[str], wait_seconds: float,
                   confirm: bool, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Policy check, background start through the run service, then a bounded wait."""
    from gradle.policy import load_policy
    from gradle.run_service import start_task_background

    extra = extra or {}
    policy = load_policy(project_dir)
    with _config_lock:  # may refresh the task cache in the shared config file
        decision = policy.check_project(task, user_args)
    if decision.action == "deny":
        raise ToolError(f"refused by policy: {decision.reason}. This run cannot be started from here.")
    if decision.action == "confirm" and not confirm:
        raise ToolError(
            f"{decision.reason}. Ask the user to approve running '{task}'"
            + (f" with {' '.join(user_args)}" if user_args else "")
            + "; only if they approve, repeat the same call with confirm: true."
        )

    store = _store()
    record = start_task_background(project_dir, task, user_args, store=store,
                                   extra_gradle_args=_injected_args(user_args))
    run_id = record["run_id"]
    with _session_lock:
        _session_runs.append(run_id)
    if record.get("status") == "running" and wait_seconds > 0:
        record = _wait_for(store, run_id, wait_seconds)

    if record.get("status") == "running":
        result = {"run_id": run_id, "project_dir": project_dir, "task": task, "args": list(user_args),
                  "status": "running", "started_at": record.get("started_at"),
                  "hint": "poll get_run_status with this run_id; then get_failures or get_run_output"}
    else:
        result = build_result(store, record, tail=RESULT_TAIL)
        result["output_tail"] = _tail(result["output_tail"], RESULT_TAIL)
    result.update(extra)
    if decision.action == "confirm":
        result["policy"] = _policy_info(decision)
    if policy.warning:
        result["policy_warning"] = policy.warning
    return result


def run_task(args: Dict[str, Any]) -> Dict[str, Any]:
    project_dir = project_dir_for(args.get("project"))
    return start_and_wait(project_dir, args["task"], list(args.get("args") or []),
                          float(args.get("wait_seconds") or 0), bool(args.get("confirm")))


def run_test(args: Dict[str, Any]) -> Dict[str, Any]:
    project_dir, target = _resolve_target(args)
    return start_and_wait(project_dir, target["task"], list(target["args"][1:]),
                          float(args.get("wait_seconds") or 0), bool(args.get("confirm")),
                          extra={"test_target": target})


def cancel_run_tool(args: Dict[str, Any]) -> Dict[str, Any]:
    from gradle.run_service import cancel_run

    store = _store()
    _get_record(store, args["run_id"])
    cancelled = cancel_run(args["run_id"], store=store)
    status = (store.get_run(args["run_id"]) or {}).get("status")
    result: Dict[str, Any] = {"run_id": args["run_id"], "cancelled": cancelled, "status": status}
    if not cancelled:
        result["reason"] = ("run is not running" if status != "running"
                            else "run has no process id (runs started from the TUI cannot be cancelled here)")
    return result


def cancel_session_runs() -> List[str]:
    """Cancel runs started by this server process that are still running. Returns their ids."""
    from gradle.run_service import cancel_run

    store = _store()
    with _session_lock:
        run_ids = list(_session_runs)
        _session_runs.clear()
    return [run_id for run_id in run_ids if cancel_run(run_id, store=store)]


# --------------------------------------------------------------------------- registry

TOOLS: List[Tool] = [
    Tool(
        "list_projects",
        "List the Gradle projects configured in LazyGradle. Returns {projects: [{project_dir, selected, "
        "exists, cached_task_count, saved_count}], default_project} where default_project is the "
        "directory used when a tool's 'project' argument is omitted (null if none). Use this first "
        "when you do not know which project to work on.",
        _schema({}),
        list_projects,
    ),
    Tool(
        "list_tasks",
        "List the Gradle tasks of a project. Returns {project_dir, total, tasks: [{name, description}]} "
        f"(at most {MAX_TASKS} tasks; 'truncated' is set when more matched). Uses LazyGradle's cache; "
        "if nothing is cached, or refresh is true, it asks Gradle (can take tens of seconds). Use it "
        "to find the exact task name before run_task.",
        _schema({
            "project": _PROJECT,
            "filter": {"type": "string", "description": "Case-insensitive substring matched against "
                                                        "task name and description."},
            "refresh": {"type": "boolean", "default": False,
                        "description": "Re-read the task list from Gradle instead of the cache."},
        }),
        list_tasks,
        read_only=False,  # may refresh the cache in the config file
    ),
    Tool(
        "describe_project",
        "Describe a Gradle project's structure without running Gradle: root project name, build DSL "
        "(groovy/kotlin), wrapper Gradle version, whether gradlew exists and is executable, modules "
        "(path, directory, plugins, Android flag, Java version, source sets on disk), cached task "
        "names and parse warnings. Use it to understand a project before choosing tasks.",
        _schema({"project": _PROJECT}),
        describe_project_tool,
    ),
    Tool(
        "resolve_test",
        "Work out which Gradle test task and arguments run the tests in one source file, without "
        "running anything. Returns {project_dir, module, task, class, method, args, command}. Use it "
        "to preview what run_test will execute.",
        _schema({"project": _PROJECT, "file": _TEST_FILE, "method": _TEST_METHOD, "line": _TEST_LINE},
                ["file"]),
        resolve_test,
    ),
    Tool(
        "run_task",
        "Run a Gradle task (like './gradlew <task> <args>') in the background and optionally wait for "
        "it. Always returns a run_id. If the run finishes within wait_seconds, returns {run_id, "
        "project_dir, task, args, status: success|failed|cancelled, exit_code, duration_s, failures: "
        "{success, summary, failed_tasks, what_went_wrong, compile_errors, test_failures, tests, ...}, "
        f"output_tail (last {RESULT_TAIL} lines), log_path}}. Otherwise returns status 'running' with "
        "the run_id: poll get_run_status, then call get_failures or get_run_output. A safety policy "
        "applies: some tasks are refused, and some (publish, deploy, release, wrapper, ...) need the "
        "user's approval; in that case the call fails with an explanation, and you must ask the user "
        "and repeat the call with confirm: true only if they agree. Task names in 'args' and "
        "abbreviated names are checked too. Options that change the project, init scripts or "
        "Gradle home (-p, -I, -g, -c, -b, ...) are refused. Runs still going when the MCP client "
        "disconnects are cancelled.",
        _schema({
            "project": _PROJECT,
            "task": {"type": "string", "minLength": 1,
                     "description": "Task name or path, e.g. 'build', 'test' or ':app:assembleDebug'."},
            "args": {"type": "array", "items": {"type": "string"},
                     "description": "Extra Gradle arguments, one per element, e.g. ['--info', '-Pfoo=1']."},
            "wait_seconds": _WAIT,
            "confirm": _CONFIRM,
        }, ["task"]),
        run_task,
        read_only=False, destructive=True, idempotent=False,
    ),
    Tool(
        "run_test",
        "Run the tests in one test source file (optionally one method) in the background and "
        "optionally wait. The test task and --tests filter are derived from the file (see "
        "resolve_test). Returns the same shape as run_task plus test_target {module, task, class, "
        "method, args}. failures.test_failures lists failing tests with message and source location. "
        "The same safety policy and confirm flow as run_task apply.",
        _schema({"project": _PROJECT, "file": _TEST_FILE, "method": _TEST_METHOD, "line": _TEST_LINE,
                 "wait_seconds": _WAIT, "confirm": _CONFIRM}, ["file"]),
        run_test,
        read_only=False, idempotent=False,
    ),
    Tool(
        "get_run_status",
        "Get the status of a run. Returns {run_id, project_dir, task, args, gradle_args, status: "
        "running|success|failed|cancelled, exit_code, started_at, finished_at, duration_s, pid, "
        f"log_path}} plus recent_output (last {STATUS_TAIL} lines) while running, or summary (one-line "
        "build result) once finished. Poll this after run_task returned status 'running'.",
        _schema({"run_id": _RUN_ID}, ["run_id"]),
        get_run_status,
    ),
    Tool(
        "get_run_output",
        "Read a run's console output (ANSI codes removed). Returns {run_id, status, total_lines, "
        "matched_lines (with grep), returned, truncated, lines}. Returns the last 'tail' lines, after "
        f"filtering with 'grep' if given; lines are clipped to {MAX_LINE_CHARS} characters and one "
        f"response holds at most about {MAX_RESPONSE_CHARS // 1000} KB of lines. Prefer get_failures for errors; use this for details "
        "get_failures does not cover.",
        _schema({
            "run_id": _RUN_ID,
            "tail": {"type": "integer", "minimum": 1, "maximum": MAX_OUTPUT_TAIL, "default": DEFAULT_OUTPUT_TAIL,
                     "description": f"Number of lines from the end to return (default {DEFAULT_OUTPUT_TAIL}, "
                                    f"max {MAX_OUTPUT_TAIL})."},
            "grep": {"type": "string", "minLength": 1,
                     "description": "Python regular expression; only matching lines are kept (searched anywhere "
                                    f"in the first {MAX_GREP_CHARS} characters of each line; a search taking "
                                    f"over {GREP_TIMEOUT_SECONDS:g}s fails)."},
        }, ["run_id"]),
        get_run_output,
    ),
    Tool(
        "get_failures",
        "Get the structured failures of a run: {run_id, project_dir, task, status, exit_code, failures: "
        "{success, summary, failed_tasks, what_went_wrong, compile_errors: [{file, line, column, "
        "severity, message}], test_failures: [{class, method, message, file, line, ...}], tests: "
        "{total, failed, skipped}, build_time, truncated}}. Without run_id, uses the latest run of the "
        "project. Use it after a failed run to find what to fix.",
        _schema({"run_id": _RUN_ID, "project": _PROJECT}),
        get_failures,
    ),
    Tool(
        "list_runs",
        "List recent runs, newest first, as {project_dir, runs: [{run_id, task, args, status, exit_code, "
        "started_at, finished_at, duration_s, ...}]}. Without 'project', lists runs of all projects "
        "(including runs started from the CLI). Use it to find a run_id.",
        _schema({
            "project": {**_PROJECT, "description": "Only runs of this Gradle project directory. Omit for "
                                                   "runs of all projects."},
            "limit": {"type": "integer", "minimum": 1, "maximum": MAX_RUNS, "default": DEFAULT_RUNS,
                      "description": f"Maximum number of runs (default {DEFAULT_RUNS}, max {MAX_RUNS})."},
        }),
        list_runs,
    ),
    Tool(
        "cancel_run",
        "Cancel a running run started by run_task, run_test or the CLI. Returns {run_id, cancelled, "
        "status} and a reason when it could not be cancelled (already finished, or started from the TUI).",
        _schema({"run_id": _RUN_ID}, ["run_id"]),
        cancel_run_tool,
        read_only=False, destructive=True,
    ),
    Tool(
        "list_saved_executions",
        "List the saved run configurations of a project (named task + argument presets saved in the "
        "LazyGradle TUI). Returns {project_dir, saved: [{id, label, task_name, args, env_var_names, "
        "created_at, last_used}]}; environment variable values are never returned. Reuse a preset by "
        "calling run_task with its task_name and args.",
        _schema({"project": _PROJECT}),
        list_saved_executions,
    ),
]

TOOLS_BY_NAME: Dict[str, Tool] = {tool.name: tool for tool in TOOLS}
