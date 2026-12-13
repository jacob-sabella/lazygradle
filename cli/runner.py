"""`run` and `test` execution for the headless CLI.

Run result JSON (``--json`` document, and the final ``--events`` line with
``"event": "result"`` added)::

    {
      "run_id": "20261213-142700-329123-a1b2c3",
      "project_dir": "/abs/project",
      "task": "build",
      "args": ["-Pfoo=1"],            # user args only (saved config + after `--`)
      "status": "success" | "failed" | "cancelled",
      "exit_code": 0,                 # Gradle's exit code (null if unknown)
      "duration_s": 3.214,
      "failures": {...},              # gradle.failure_parser.collect_failures() result
      "output_tail": ["..."],         # last N output lines, ANSI and event lines removed
      "log_path": "/abs/state/<run_id>.log"
    }

`test` adds ``"test_target": {module, task, class, method, args}``.

Refusals (policy ``deny`` / unconfirmed ``confirm``) produce, in JSON modes::

    {"run_id": null, "project_dir", "task", "args", "status": "denied" | "confirmation_required",
     "exit_code": null, "policy": {"action", "reason", "matched"}, "error": "<message>"}
"""

import signal
import subprocess
import sys
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from cli.output import (
    clean_lines, duration_s, emit_json, emit_jsonl, err, finished_timestamp, format_failures, out,
    run_info, started_timestamp,
)
from cli.project import EXIT_CONFIRM, EXIT_DENIED, EXIT_ERROR, EXIT_INTERRUPTED, EXIT_OK
from gradle import events
from gradle.failure_parser import apply_run_status, collect_failures, strip_ansi

DEFAULT_TAIL = 50
# Gradle writes the JUnit reports just before the run is recorded as finished; allow for
# coarse file timestamps when deciding whether a report belongs to a run.
REPORT_SLACK_S = 2.0


@dataclass
class RunOptions:
    json: bool = False
    events: bool = False
    tail: Optional[int] = None
    errors_only: bool = False
    quiet: bool = False
    dry_run: bool = False
    yes: bool = False
    background: bool = False

    @property
    def machine(self) -> bool:
        return self.json or self.events

    @property
    def stream_live(self) -> bool:
        """Raw output goes to stdout as it arrives (plain text mode only)."""
        return not (self.machine or self.quiet or self.errors_only or self.tail is not None)


def exit_code_for(record: Optional[Dict[str, Any]]) -> int:
    """Process exit code for a finished run: 0 on success, 130 if cancelled, else 1.

    Gradle's own exit code is not passed through, because 3, 4 and 130 mean "denied",
    "needs confirmation" and "cancelled" here; it is reported as ``exit_code`` in the result.
    """
    if record is None:
        return EXIT_ERROR
    if record.get("status") == "success":
        return EXIT_OK
    if record.get("status") == "cancelled":
        return EXIT_INTERRUPTED
    return EXIT_ERROR


def injected_gradle_args(opts: RunOptions, user_args: List[str]) -> List[str]:
    """Gradle arguments the CLI adds itself (not subject to the policy's argument checks)."""
    args: List[str] = []
    plain = opts.background or not opts.stream_live or not sys.stdout.isatty()
    if plain and not any(a.startswith("--console") for a in user_args):
        args.append("--console=plain")
    if opts.events:
        args.extend(events.gradle_args())
    return args


def build_result(store, record: Dict[str, Any], tail: int) -> Dict[str, Any]:
    """Assemble the run result document from a (finished) run record and its log."""
    lines = clean_lines(store.read_output(record["run_id"]))
    project_dir = record.get("project_dir")
    finished = finished_timestamp(record)
    failures = collect_failures(project_dir, "\n".join(lines), since=started_timestamp(record),
                                until=finished + REPORT_SLACK_S if finished is not None else None)
    apply_run_status(failures, record.get("status"), record.get("exit_code"), record.get("error"))
    return {
        "run_id": record["run_id"],
        "project_dir": project_dir,
        "task": record.get("task"),
        "args": list(record.get("parameters") or []),
        "status": record.get("status"),
        "exit_code": record.get("exit_code"),
        "duration_s": duration_s(record),
        "failures": failures,
        "output_tail": lines[-tail:] if tail > 0 else [],
        "log_path": str(store.log_path(record["run_id"])),
    }


def _policy_info(decision) -> Dict[str, Any]:
    return {"action": decision.action, "reason": decision.reason, "matched": decision.matched}


def _refuse(opts: RunOptions, base: Dict[str, Any], decision, status: str, message: str, code: int) -> int:
    doc = {"run_id": None, **base, "status": status, "exit_code": None,
           "policy": _policy_info(decision), "error": message}
    if opts.events:
        emit_jsonl({"event": "result", **doc})
    elif opts.json:
        emit_json(doc)
    else:
        err(f"lazygradle: {message}")
    return code


def _confirm_interactively(opts: RunOptions, command: List[str], reason: str) -> bool:
    """Ask on the terminal; never prompts in JSON modes or when stdin/stderr is not a TTY."""
    if opts.machine or not (sys.stdin.isatty() and sys.stderr.isatty()):
        return False
    sys.stderr.write(f"{reason}.\nRun `{' '.join(command)}`? [y/N] ")
    sys.stderr.flush()
    answer = sys.stdin.readline()
    return answer.strip().lower() in ("y", "yes")


def _dry_run(opts: RunOptions, base: Dict[str, Any], command: List[str], decision,
             env_vars: Dict[str, str]) -> int:
    would_run = decision.action == "allow" or (decision.action == "confirm" and opts.yes)
    if decision.action == "deny":
        code = EXIT_DENIED
    elif not would_run:
        code = EXIT_CONFIRM
    else:
        code = EXIT_OK
    doc = {"dry_run": True, **base, "command": command, "env_var_names": sorted(env_vars),
           "policy": _policy_info(decision), "would_run": would_run}
    if opts.events:
        emit_jsonl({"event": "dry_run", **doc})
    elif opts.json:
        emit_json(doc)
    else:
        out(f"command: {' '.join(command)}")
        out(f"cwd: {base['project_dir']}")
        if env_vars:
            out(f"env: {', '.join(sorted(env_vars))}")
        matched = f" [matched '{decision.matched}']" if decision.matched else ""
        out(f"policy: {decision.action} ({decision.reason}){matched}")
        out(f"would run: {'yes' if would_run else 'no'}")
    return code


def execute_run(project_dir: str, task: str, user_args: List[str], opts: RunOptions,
                env_vars: Optional[Dict[str, str]] = None,
                extra_result: Optional[Dict[str, Any]] = None) -> int:
    """Policy check, then dry-run / background / foreground execution. Returns the exit code."""
    from gradle.policy import load_policy

    env_vars = dict(env_vars or {})
    extra_result = extra_result or {}
    policy = load_policy(project_dir)
    if policy.warning:
        err(f"lazygradle: policy warning: {policy.warning}")
    # A dry run must not run Gradle or change the config, so it only reads the task cache.
    decision = policy.check_project(task, user_args, refresh=not opts.dry_run)
    gradle_args = injected_gradle_args(opts, user_args)
    command = ["./gradlew", task, *user_args, *gradle_args]
    base = {"project_dir": project_dir, "task": task, "args": list(user_args), **extra_result}

    if opts.dry_run:
        return _dry_run(opts, base, command, decision, env_vars)
    if decision.action == "deny":
        return _refuse(opts, base, decision, "denied", f"refused by policy: {decision.reason}", EXIT_DENIED)
    if decision.action == "confirm" and not opts.yes:
        if not _confirm_interactively(opts, command, decision.reason):
            message = f"{decision.reason}; re-run with --yes to proceed"
            return _refuse(opts, base, decision, "confirmation_required", message, EXIT_CONFIRM)

    from gradle.run_store import RunStore

    store = RunStore()
    if opts.background:
        return _run_background(store, project_dir, task, user_args, gradle_args, env_vars, opts, extra_result)
    return _run_foreground(store, project_dir, task, user_args, gradle_args, env_vars, opts, extra_result)


def _run_background(store, project_dir: str, task: str, user_args: List[str], gradle_args: List[str],
                    env_vars: Dict[str, str], opts: RunOptions, extra_result: Dict[str, Any]) -> int:
    from gradle.run_service import start_task_background

    record = start_task_background(project_dir, task, user_args, store=store,
                                   extra_gradle_args=gradle_args, env_vars=env_vars)
    info = {**run_info(record, store), **extra_result}
    if opts.events:
        emit_jsonl({"event": "run_started", **info})
    elif opts.json:
        emit_json(info)
    else:
        out(record["run_id"])
        err(f"lazygradle: started in background; check with `lazygradle status {record['run_id']}`")
    return EXIT_OK if record.get("status") == "running" else exit_code_for(record)


def _run_foreground(store, project_dir: str, task: str, user_args: List[str], gradle_args: List[str],
                    env_vars: Dict[str, str], opts: RunOptions, extra_result: Dict[str, Any]) -> int:
    from gradle.run_service import run_task_headless

    strip = opts.machine or not sys.stdout.isatty()
    progress = opts.machine and not opts.quiet
    created: Dict[str, Any] = {}
    processes: List[subprocess.Popen] = []

    def on_created(record: Dict[str, Any]) -> None:
        created.update(record)
        if opts.events:
            emit_jsonl({"event": "run_started", "run_id": record["run_id"], "project_dir": project_dir,
                        "task": task, "args": list(user_args), **extra_result})
        elif not opts.quiet:
            err(f"lazygradle: run {record['run_id']} started: {' '.join(['./gradlew', task, *user_args])}")

    def on_line(line: str) -> None:
        event, passthrough = events.split_stream(line)
        if event is not None:
            if opts.events:
                emit_jsonl(event)
            return
        if passthrough is None:
            return
        text = strip_ansi(passthrough) if strip else passthrough
        if opts.stream_live:
            out(text)
        elif progress:
            err(text)

    try:
        with _terminate_as_interrupt():
            record = run_task_headless(project_dir, task, user_args, on_line=on_line, store=store,
                                       extra_gradle_args=gradle_args, env_vars=env_vars or None,
                                       on_created=on_created, on_process=processes.append)
    except KeyboardInterrupt:
        _stop_processes(processes)
        if not created:
            raise
        record = store.finish_run(created["run_id"], "cancelled", EXIT_INTERRUPTED)

    tail = opts.tail if opts.tail is not None else DEFAULT_TAIL
    result = {**build_result(store, record, tail), **extra_result}
    _report(opts, result)
    return exit_code_for(record)


def _raise_interrupt(signum, frame) -> None:
    raise KeyboardInterrupt(f"signal {signum}")


@contextmanager
def _terminate_as_interrupt():
    """Treat SIGTERM/SIGHUP like Ctrl-C while a foreground run is active (main thread only)."""
    wanted = [s for s in (getattr(signal, "SIGTERM", None), getattr(signal, "SIGHUP", None)) if s]
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = {sig: signal.signal(sig, _raise_interrupt) for sig in wanted}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _stop_processes(processes: List[subprocess.Popen], timeout: float = 10.0) -> None:
    """Terminate (then kill) Gradle processes still running after an interrupt."""
    for process in processes:
        if process.poll() is not None:
            continue
        try:
            process.terminate()
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
        except OSError:
            pass


def _report(opts: RunOptions, result: Dict[str, Any]) -> None:
    failures = result["failures"]
    if opts.events:
        emit_jsonl({"event": "result", **result})
        return
    if opts.json:
        emit_json(result)
        return
    if opts.quiet:
        out(failures.get("summary") or result["status"])
        if result["status"] != "success":
            for line in format_failures(failures):
                out(line)
        return
    if opts.errors_only:
        for line in format_failures(failures):
            out(line)
        return
    if opts.tail is not None:
        for line in result["output_tail"]:
            out(line)
    err(f"lazygradle: run {result['run_id']} {result['status']} "
        f"(exit {result['exit_code']}, {result['duration_s']}s)")
