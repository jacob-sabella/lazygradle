"""LazyGradle command line: TUI launcher plus headless subcommands for agents and editors.

Usage::

    lazygradle [--project DIR]                 launch the TUI (also: lazygradle tui)
    lazygradle <command> [--project DIR] [--json] ...

Every headless command accepts ``--project DIR`` (default: the Gradle root above the
current directory, else the project selected in the config) and ``--json``. With
``--json`` stdout carries exactly one JSON document; diagnostics go to stderr. Keys are
snake_case and stable. Errors in JSON mode, including usage errors, print
``{"error": "<message>", "exit_code": N}`` (with ``--events``: one JSONL line with
``"event": "error"``). ``lazygradle --version`` prints the version.

Exit codes: 0 success; 1 failed build or operational failure (unknown run id, Gradle failed to list
tasks, cancel failed); 2 usage error / no project / invalid test target; 3 run denied by
policy; 4 run needs confirmation (pass --yes); 130 run cancelled. A failed build exits 1;
Gradle's own exit code is the ``exit_code`` field of the result.

JSON shapes (see also cli/runner.py for run results):

- projects: ``[{"project_dir", "selected": bool, "exists": bool, "cached_task_count": int,
  "saved_count": int}]``
- tasks: ``{"project_dir", "tasks": [{"name", "description"}]}``
- describe: ``gradle.introspect.describe_project()`` result
- saved: ``{"project_dir", "saved": [{"id", "label", "task_name", "args", "env_var_names",
  "created_at", "last_used"}]}`` (env var values are never printed)
- history / status: run info ``{"run_id", "project_dir", "task", "args", "gradle_args",
  "status", "exit_code", "started_at", "finished_at", "duration_s", "pid", "log_path"}``;
  history returns ``{"project_dir", "runs": [run info, ...]}``
- output: ``{"run_id", "status", "lines": [...]}``
- failures: ``{"run_id", "task", "status", "exit_code", "failures": {...}}``
- cancel: ``{"run_id", "cancelled": bool, "status"}``
"""

import argparse
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

from cli.output import emit_json, emit_jsonl, err, format_failures, format_run_line, out, run_info
from cli.project import (
    EXIT_ERROR, EXIT_OK, EXIT_USAGE, CliError, find_gradle_root, make_manager, resolve_project_dir,
)
from cli.runner import DEFAULT_TAIL, RunOptions, build_result, execute_run

PASSTHROUGH_COMMANDS = ("run", "test")
EXIT_BROKEN_PIPE = 141  # 128 + SIGPIPE, as a shell reports it
MCP_PROJECT_ENV = "LAZYGRADLE_MCP_PROJECT"  # `lazygradle --project DIR mcp` -> default project


class _UsageError(Exception):
    def __init__(self, parser: argparse.ArgumentParser, message: str):
        super().__init__(message)
        self.parser = parser
        self.message = message


class _Parser(argparse.ArgumentParser):
    """ArgumentParser whose usage errors are raised, so JSON modes can report them."""

    def error(self, message: str):  # type: ignore[override]
        raise _UsageError(self, message)


# --------------------------------------------------------------------------- parser


def _common_parser() -> argparse.ArgumentParser:
    common = _Parser(add_help=False)
    common.add_argument("--project", metavar="DIR", default=argparse.SUPPRESS,
                        help="Gradle project (default: root above cwd, else the selected project)")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="print one JSON document on stdout")
    return common


def _non_negative(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {value}") from None
    if n < 0:
        raise argparse.ArgumentTypeError(f"must be >= 0: {value}")
    return n


def _add_output_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--events", action="store_true", help="stream init-script events as JSONL on stdout")
    p.add_argument("--tail", type=_non_negative, metavar="N",
                   help=f"show only the last N output lines (JSON output_tail default {DEFAULT_TAIL})")
    p.add_argument("--errors-only", action="store_true",
                   help="print only compile errors, test failures and what went wrong")
    p.add_argument("--quiet", action="store_true",
                   help="print only the summary on success, structured failures on failure")
    p.add_argument("--dry-run", action="store_true", help="print the command and policy decision; run nothing")
    p.add_argument("--yes", action="store_true", help="accept runs the policy marks as needing confirmation")
    p.add_argument("--background", action="store_true", help="start detached and print the run id")


def build_parser() -> argparse.ArgumentParser:
    common = _common_parser()
    parser = _Parser(
        prog="lazygradle",
        description="TUI and headless CLI for Gradle. Without a command, launches the TUI.",
        epilog="Gradle arguments for run/test go after `--`, e.g. lazygradle run build -- -Pfoo=1",
    )
    parser.add_argument("--version", action="version", version=f"lazygradle {package_version()}")
    parser.add_argument("--project", metavar="DIR", default=None,
                        help="Gradle project (default: root above cwd, else the selected project)")
    parser.add_argument("--json", action="store_true", default=False, help="print one JSON document on stdout")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    sub.add_parser("tui", parents=[common], help="launch the TUI (default)")
    sub.add_parser("projects", parents=[common], help="list configured projects")
    p = sub.add_parser("tasks", parents=[common], help="list tasks (cached; --refresh asks Gradle)")
    p.add_argument("--refresh", action="store_true", help="re-read tasks from Gradle")
    p.add_argument("--filter", metavar="SUBSTR", help="case-insensitive substring filter on name/description")
    p = sub.add_parser("describe", parents=[common], help="static description of the project")
    p.add_argument("--refresh", action="store_true", help="refresh the cached task list first")
    sub.add_parser("saved", parents=[common], help="list saved run configurations")
    p = sub.add_parser("history", parents=[common], help="list recent runs of the project")
    p.add_argument("--limit", type=_non_negative, default=20, metavar="N", help="max runs (default 20)")

    p = sub.add_parser("run", parents=[common], help="run a Gradle task (args after --)")
    p.add_argument("task", help="task name or path, e.g. build or :app:test")
    p.add_argument("--saved", metavar="ID_OR_LABEL", help="use a saved configuration's args and env")
    _add_output_flags(p)

    p = sub.add_parser("test", parents=[common], help="run the tests in one source file")
    p.add_argument("--file", required=True, metavar="PATH", help="test source file")
    target = p.add_mutually_exclusive_group()
    target.add_argument("--method", metavar="NAME", help="test method name")
    target.add_argument("--line", type=int, metavar="N", help="1-based line inside the test method")
    _add_output_flags(p)

    p = sub.add_parser("status", parents=[common], help="show one run")
    p.add_argument("run_id")
    p = sub.add_parser("output", parents=[common], help="print a run's output")
    p.add_argument("run_id")
    p.add_argument("--tail", type=_non_negative, metavar="N", help="only the last N lines")
    p = sub.add_parser("failures", parents=[common], help="structured failures of a run (default: latest)")
    p.add_argument("run_id", nargs="?")
    p = sub.add_parser("cancel", parents=[common], help="cancel a running run")
    p.add_argument("run_id")
    sub.add_parser("mcp", parents=[common], help="serve the MCP server on stdio")
    return parser


def split_passthrough(argv: List[str]) -> Tuple[List[str], List[str]]:
    """Split ``argv`` at the first ``--``: (lazygradle args, Gradle args)."""
    if "--" in argv:
        idx = argv.index("--")
        return argv[:idx], argv[idx + 1:]
    return argv, []


def parse_args(argv: List[str]) -> argparse.Namespace:
    own, gradle_args = split_passthrough(argv)
    parser = build_parser()
    try:
        ns = parser.parse_args(own)
        if gradle_args and ns.command not in PASSTHROUGH_COMMANDS:
            parser.error("arguments after `--` are only accepted by run and test")
    except _UsageError as e:
        _usage_exit(e, own)
    ns.gradle_args = gradle_args
    if ns.command in PASSTHROUGH_COMMANDS and ns.events and ns.json:
        ns.json = False  # --events already defines the stdout format
    return ns


def _usage_exit(error: _UsageError, own: List[str]) -> None:
    """Report a usage error (as JSON too in --json/--events modes) and exit 2."""
    error.parser.print_usage(sys.stderr)
    sys.stderr.write(f"{error.parser.prog}: error: {error.message}\n")
    if "--events" in own:
        emit_jsonl({"event": "error", "error": error.message, "exit_code": EXIT_USAGE})
    elif "--json" in own:
        emit_json({"error": error.message, "exit_code": EXIT_USAGE})
    raise SystemExit(EXIT_USAGE)


def package_version() -> str:
    """Installed lazygradle version, else the version in pyproject.toml, else 0.0.0."""
    try:
        from importlib.metadata import version

        return version("lazygradle")
    except Exception:
        pass
    try:
        import tomllib

        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pyproject.toml")
        with open(path, "rb") as f:
            return tomllib.load(f)["project"]["version"]
    except Exception:
        return "0.0.0"


# --------------------------------------------------------------------------- commands


def _project(ns: argparse.Namespace, manager=None) -> str:
    return resolve_project_dir(ns.project, manager)


def _store():
    from gradle.run_store import RunStore

    return RunStore()


def cmd_tui(ns: argparse.Namespace) -> int:
    manager = make_manager()
    if ns.project:
        project_dir = resolve_project_dir(ns.project)
        manager.add_project(project_dir)
        manager.select_project(project_dir)
    return launch_tui(manager)


def launch_tui(manager) -> int:
    from ui.lazy_gradle_app import LazyGradleApp

    LazyGradleApp(manager).run()
    return EXIT_OK


def cmd_projects(ns: argparse.Namespace) -> int:
    manager = make_manager()
    selected = manager.get_selected_project()
    rows = [
        {
            "project_dir": path,
            "selected": path == selected,
            "exists": os.path.isdir(path),
            "cached_task_count": len(project.tasks),
            "saved_count": len(project.saved_executions),
        }
        for path, project in manager.list_all_projects().items()
    ]
    if ns.json:
        emit_json(rows)
    elif not rows:
        err("no projects configured; add one with `lazygradle --project DIR` or from the TUI")
    else:
        for row in rows:
            marker = "*" if row["selected"] else " "
            missing = "" if row["exists"] else "  (missing)"
            out(f"{marker} {row['project_dir']}  [{row['cached_task_count']} tasks]{missing}")
    return EXIT_OK


def cmd_tasks(ns: argparse.Namespace) -> int:
    manager = make_manager()
    project_dir = _project(ns, manager)
    info = manager.get_project_info(project_dir)
    if ns.refresh or info is None or not info.tasks:
        manager.add_project(project_dir)
        error = manager.update_project_tasks(project_dir)
        if error:
            raise CliError(error, EXIT_ERROR)
        info = manager.get_project_info(project_dir)
    tasks = [{"name": t.name, "description": t.description} for t in info.tasks]
    if ns.filter:
        needle = ns.filter.lower()
        tasks = [t for t in tasks if needle in t["name"].lower() or needle in (t["description"] or "").lower()]
    if ns.json:
        emit_json({"project_dir": project_dir, "tasks": tasks})
    else:
        width = max((len(t["name"]) for t in tasks), default=0)
        for t in tasks:
            out(f"{t['name']:<{width}}  {t['description'] or ''}".rstrip())
    return EXIT_OK


def cmd_describe(ns: argparse.Namespace) -> int:
    from gradle.introspect import describe_project

    manager = make_manager()
    project_dir = _project(ns, manager)
    info = describe_project(project_dir, manager=manager, refresh=ns.refresh)
    if ns.json:
        emit_json(info)
        return EXIT_OK
    out(f"project: {info.get('root_project')} ({info['project_dir']})")
    wrapper = info.get("wrapper") or {}
    out(f"dsl: {info.get('build_dsl') or '-'}   gradle: {wrapper.get('version') or '-'}")
    for module in info.get("modules", []):
        plugins = ", ".join(module.get("plugins") or []) or "-"
        out(f"  {module['path']:<20} {module.get('rel_dir') or '.'}  plugins: {plugins}")
    for warning in info.get("warnings", []):
        err(f"warning: {warning}")
    return EXIT_OK


def _saved_rows(manager, project_dir: str) -> List[Dict[str, Any]]:
    project = manager.get_project_info(project_dir)
    return list(project.saved_executions) if project else []


def _saved_view(saved: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": saved.get("id"),
        "label": saved.get("label"),
        "task_name": saved.get("task_name"),
        "args": list(saved.get("parameters") or []),
        "env_var_names": sorted((saved.get("env_vars") or {}).keys()),
        "created_at": saved.get("created_at"),
        "last_used": saved.get("last_used"),
    }


def cmd_saved(ns: argparse.Namespace) -> int:
    manager = make_manager()
    project_dir = _project(ns, manager)
    rows = [_saved_view(s) for s in _saved_rows(manager, project_dir)]
    if ns.json:
        emit_json({"project_dir": project_dir, "saved": rows})
    else:
        for row in rows:
            env = f"  env: {', '.join(row['env_var_names'])}" if row["env_var_names"] else ""
            out(f"{row['id']}  {row['label']!r}  {row['task_name']} {' '.join(row['args'])}{env}".rstrip())
    return EXIT_OK


def find_saved(rows: List[Dict[str, Any]], key: str, task: str) -> Dict[str, Any]:
    """Find a saved configuration by id, else by label (preferring ones for ``task``)."""
    for saved in rows:
        if saved.get("id") == key:
            if saved.get("task_name") != task:
                raise CliError(f"saved configuration {key} is for task '{saved.get('task_name')}', not '{task}'",
                               EXIT_USAGE)
            return saved
    matches = [s for s in rows if s.get("label") == key and s.get("task_name") == task]
    if not matches:
        raise CliError(f"no saved configuration '{key}' for task '{task}'", EXIT_USAGE)
    return matches[-1]


def cmd_history(ns: argparse.Namespace) -> int:
    project_dir = _project(ns, make_manager())
    store = _store()
    runs = [run_info(r, store) for r in store.list_runs(project_dir, limit=ns.limit)]
    if ns.json:
        emit_json({"project_dir": project_dir, "runs": runs})
    else:
        for info in runs:
            out(format_run_line(info))
    return EXIT_OK


def _output_flags(ns: argparse.Namespace) -> RunOptions:
    return RunOptions(json=ns.json, events=ns.events, tail=ns.tail, errors_only=ns.errors_only,
                      quiet=ns.quiet, dry_run=ns.dry_run, yes=ns.yes, background=ns.background)


def cmd_run(ns: argparse.Namespace) -> int:
    manager = make_manager()
    project_dir = _project(ns, manager)
    args: List[str] = []
    env_vars: Dict[str, str] = {}
    if ns.saved:
        saved = find_saved(_saved_rows(manager, project_dir), ns.saved, ns.task)
        args.extend(saved.get("parameters") or [])
        env_vars.update(saved.get("env_vars") or {})
    args.extend(ns.gradle_args)
    return execute_run(project_dir, ns.task, args, _output_flags(ns), env_vars=env_vars)


def cmd_test(ns: argparse.Namespace) -> int:
    from gradle.test_target import TestTargetError, resolve_test_target

    file_path = ns.file
    if ns.project is None:
        project_dir = find_gradle_root(file_path) if os.path.exists(file_path) else None
        project_dir = project_dir or _project(ns, make_manager())
    else:
        project_dir = _project(ns)
    if not os.path.isabs(file_path) and os.path.exists(file_path):
        file_path = os.path.abspath(file_path)
    try:
        target = resolve_test_target(project_dir, file_path, method=ns.method, line=ns.line)
    except TestTargetError as e:
        raise CliError(str(e), EXIT_USAGE) from None
    args = list(target["args"][1:]) + list(ns.gradle_args)
    return execute_run(project_dir, target["task"], args, _output_flags(ns),
                       extra_result={"test_target": target})


def _get_run(store, run_id: str) -> Dict[str, Any]:
    record = store.get_run(run_id)
    if record is None:
        raise CliError(f"unknown run id: {run_id}", EXIT_ERROR)
    return record


def cmd_status(ns: argparse.Namespace) -> int:
    store = _store()
    info = run_info(_get_run(store, ns.run_id), store)
    if ns.json:
        emit_json(info)
    else:
        for key, value in info.items():
            out(f"{key}: {' '.join(value) if isinstance(value, list) else value}")
    return EXIT_OK


def cmd_output(ns: argparse.Namespace) -> int:
    store = _store()
    record = _get_run(store, ns.run_id)
    text = store.read_output(ns.run_id, tail=ns.tail) or ""
    lines = text.splitlines()
    if ns.json:
        emit_json({"run_id": ns.run_id, "status": record.get("status"), "lines": lines})
    else:
        for line in lines:
            out(line)
    return EXIT_OK


def cmd_failures(ns: argparse.Namespace) -> int:
    store = _store()
    if ns.run_id:
        record = _get_run(store, ns.run_id)
    else:
        project_dir = _project(ns, make_manager())
        runs = store.list_runs(project_dir, limit=1)
        if not runs:
            raise CliError(f"no runs recorded for {project_dir}", EXIT_ERROR)
        record = runs[0]
    result = build_result(store, record, tail=0)
    doc = {key: result[key] for key in ("run_id", "task", "status", "exit_code", "failures")}
    if ns.json:
        emit_json(doc)
    else:
        out(f"run {doc['run_id']} ({doc['task']}): {doc['failures'].get('summary') or doc['status']}")
        for line in format_failures(doc["failures"]):
            out(line)
    return EXIT_OK


def cmd_cancel(ns: argparse.Namespace) -> int:
    from gradle.run_service import cancel_run

    store = _store()
    _get_run(store, ns.run_id)
    cancelled = cancel_run(ns.run_id, store=store)
    status = (store.get_run(ns.run_id) or {}).get("status")
    if ns.json:
        emit_json({"run_id": ns.run_id, "cancelled": cancelled, "status": status})
    elif cancelled:
        out(f"cancelled {ns.run_id}")
    else:
        hint = "; runs started from the TUI cannot be cancelled here" if status == "running" else ""
        err(f"lazygradle: could not cancel {ns.run_id} (status: {status}{hint})")
    return EXIT_OK if cancelled else EXIT_ERROR


def cmd_mcp(ns: argparse.Namespace) -> int:
    try:
        from mcp_server.server import serve
    except ImportError as e:
        raise CliError(f"MCP server is not available: {e}", EXIT_ERROR) from None
    if ns.project:
        os.environ[MCP_PROJECT_ENV] = resolve_project_dir(ns.project)
    result = serve()
    return result if isinstance(result, int) else EXIT_OK


COMMANDS = {
    None: cmd_tui,
    "tui": cmd_tui,
    "projects": cmd_projects,
    "tasks": cmd_tasks,
    "describe": cmd_describe,
    "saved": cmd_saved,
    "history": cmd_history,
    "run": cmd_run,
    "test": cmd_test,
    "status": cmd_status,
    "output": cmd_output,
    "failures": cmd_failures,
    "cancel": cmd_cancel,
    "mcp": cmd_mcp,
}


def main(argv: Optional[List[str]] = None) -> int:
    """CLI entry point. Returns the process exit code."""
    from logging_config import configure_logging

    configure_logging()
    ns = parse_args(sys.argv[1:] if argv is None else list(argv))
    try:
        return COMMANDS[ns.command](ns)
    except CliError as e:
        if getattr(ns, "events", False):
            emit_jsonl({"event": "error", "error": e.message, "exit_code": e.exit_code})
        elif ns.json and ns.command not in (None, "tui"):
            emit_json({"error": e.message, "exit_code": e.exit_code})
        else:
            err(f"lazygradle: {e.message}")
        return e.exit_code
    except KeyboardInterrupt:
        err("lazygradle: interrupted")
        return 130
    except BrokenPipeError:
        _silence_stdout()
        return EXIT_BROKEN_PIPE


def _silence_stdout() -> None:
    """After the reader of stdout went away (e.g. `| head`), drop further output quietly."""
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        os.close(devnull)
    except (OSError, ValueError, AttributeError):
        pass


if __name__ == "__main__":
    sys.exit(main())
