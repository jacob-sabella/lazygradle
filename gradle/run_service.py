"""Headless execution of Gradle tasks with runs persisted to a RunStore.

- ``run_task_headless``: run in the calling thread, stream lines, return the finished record.
- ``start_task_background``: spawn a detached ``python -m gradle.run_service <run_id>``
  child and return immediately; poll the RunStore for progress.
- ``cancel_run``: signal the stored pid (process group for background runs), after
  checking that the pid still belongs to the process that was recorded.

Starting a run also prunes old finished runs from the store (``RunStore.prune``).
"""

import logging
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Union

from gradle.gradle_wrapper import GradleWrapper
from gradle.paths import project_key
from gradle.run_store import RunStore, process_alive, process_start_time

logger = logging.getLogger(__name__)

# Directory containing the ``gradle`` package, so the child can import it.
_PACKAGE_ROOT = str(Path(__file__).resolve().parent.parent)

# Background children kept so they can be reaped (avoids zombies in long-lived callers).
_children: List[subprocess.Popen] = []

RunRecord = Dict[str, Any]


def _resolve_project_dir(manager_or_project_dir: Union[str, os.PathLike, Any]) -> str:
    """Accept a GradleManager (uses its selected project) or a project directory path."""
    if hasattr(manager_or_project_dir, "get_selected_project"):
        project_dir = manager_or_project_dir.get_selected_project()
        if not project_dir:
            raise ValueError("GradleManager has no selected project")
        return project_key(project_dir)
    return project_key(manager_or_project_dir)


def _prune(store: RunStore) -> None:
    try:
        store.prune()
    except (OSError, ValueError) as e:
        logger.error(f"Failed to prune old runs: {e}")


def _execute_run(store: RunStore, run_id: str, on_line: Optional[Callable[[str], None]] = None,
                 env_vars: Optional[Dict[str, str]] = None, record_pid: bool = True,
                 on_process: Optional[Callable[[subprocess.Popen], None]] = None) -> RunRecord:
    """Run the Gradle command described by an existing ``running`` record and finish it."""
    record = store.get_run(run_id)
    if record is None:
        raise ValueError(f"Unknown run id: {run_id}")
    if record.get("status") != "running":
        return record  # Cancelled before it started.

    started: List[subprocess.Popen] = []

    def handle_process(process: subprocess.Popen) -> None:
        started.append(process)
        if record_pid:
            store.update_run(run_id, pid=process.pid, pid_start=process_start_time(process.pid))
        if on_process:
            on_process(process)

    def handle_line(line: str) -> None:
        try:
            store.append_output(run_id, line)
        except OSError as e:
            logger.error(f"Failed to append output for run {run_id}: {e}")
        if on_line:
            try:
                on_line(line)
            except Exception as e:
                logger.error(f"Error in on_line callback: {e}")

    options = list(record.get("parameters") or []) + list(record.get("gradle_args") or [])
    try:
        wrapper = GradleWrapper(record["project_dir"])
        _, error = wrapper.run_custom_gradle_task(
            record["task"], options=options or None, on_stdout=handle_line, on_stderr=handle_line,
            env_vars=env_vars, on_process=handle_process,
        )
    except Exception as e:
        logger.error(f"Run {run_id} crashed: {e}", exc_info=True)
        handle_line(f"ERROR: {e}")
        return store.finish_run(run_id, "failed", -1)

    if error is None:
        return store.finish_run(run_id, "success", 0)
    if not started:
        # The process never ran (e.g. missing/non-executable gradlew): surface why.
        handle_line(f"ERROR: {error.error_message}")
    return store.finish_run(run_id, "failed", error.error_code)


def run_task_headless(manager_or_project_dir: Union[str, os.PathLike, Any], task: str,
                      parameters: Optional[List[str]] = None,
                      on_line: Optional[Callable[[str], None]] = None,
                      store: Optional[RunStore] = None,
                      extra_gradle_args: Optional[List[str]] = None,
                      env_vars: Optional[Dict[str, str]] = None,
                      on_created: Optional[Callable[[RunRecord], None]] = None,
                      on_process: Optional[Callable[[subprocess.Popen], None]] = None) -> RunRecord:
    """Run a Gradle task synchronously, recording it in the RunStore.

    Output lines (stdout and stderr combined) are appended to the run log and passed to
    ``on_line``. ``on_created`` receives the new ``running`` record before Gradle starts
    (lets callers learn the run id early); ``on_process`` receives the Gradle process once
    it has started. Returns the finished run record; ``exit_code``
    is Gradle's real exit code (negative if killed by a signal, -1 if the process could
    not be started).
    """
    store = store or RunStore()
    project_dir = _resolve_project_dir(manager_or_project_dir)
    _prune(store)
    record = store.create_run(project_dir, task, parameters, gradle_args=extra_gradle_args)
    if on_created:
        on_created(record)
    return _execute_run(store, record["run_id"], on_line=on_line, env_vars=env_vars,
                        on_process=on_process)


def _reap_children() -> None:
    _children[:] = [p for p in _children if p.poll() is None]


def start_task_background(manager_or_project_dir: Union[str, os.PathLike, Any], task: str,
                          parameters: Optional[List[str]] = None,
                          store: Optional[RunStore] = None,
                          extra_gradle_args: Optional[List[str]] = None,
                          env_vars: Optional[Dict[str, str]] = None) -> RunRecord:
    """Start a Gradle task in a detached child process and return its run record at once.

    The child runs in its own session/process group (``pgid`` == child ``pid``) so
    ``cancel_run`` can stop it together with Gradle. ``env_vars`` are passed through the
    child's environment and are not persisted.
    """
    store = store or RunStore()
    _reap_children()
    project_dir = _resolve_project_dir(manager_or_project_dir)
    _prune(store)
    record = store.create_run(project_dir, task, parameters, gradle_args=extra_gradle_args)
    run_id = record["run_id"]

    env = os.environ.copy()
    env.update(env_vars or {})
    env["LAZYGRADLE_STATE_DIR"] = str(store.root)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (_PACKAGE_ROOT, env.get("PYTHONPATH")) if p)

    try:
        process = subprocess.Popen(
            [sys.executable, "-m", "gradle.run_service", run_id],
            cwd=_PACKAGE_ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
    except OSError as e:
        store.append_output(run_id, f"ERROR: failed to start background run: {e}")
        return store.finish_run(run_id, "failed", -1)

    _children.append(process)
    start = process_start_time(process.pid)
    # The child now owns the run: if it dies without finishing it, readers mark it lost.
    return store.update_run(run_id, pid=process.pid, pgid=process.pid, pid_start=start,
                            owner_pid=process.pid, owner_start=start)


def cancel_run(run_id: str, store: Optional[RunStore] = None, sig: int = signal.SIGTERM) -> bool:
    """Cancel a running run by signalling its stored pid (or process group).

    Returns True if the run was running and has been marked ``cancelled``; False if it is
    unknown, already finished, has no pid (e.g. runs started from the TUI), or could not
    be signalled.
    """
    store = store or RunStore()
    _reap_children()
    record = store.get_run(run_id)  # marks runs whose owner process is gone as lost
    if record is None or record.get("status") != "running":
        return False
    pid, pgid = record.get("pid"), record.get("pgid")
    if not pid and not pgid:
        return False
    if not process_alive(pgid or pid, record.get("pid_start")):
        # Gone, or the pid now belongs to an unrelated process: never signal it.
        return False

    # Mark first so the runner's own finish_run (after the kill) keeps "cancelled".
    store.finish_run(run_id, "cancelled")
    try:
        if pgid:
            os.killpg(pgid, sig)
        else:
            os.kill(pid, sig)
    except ProcessLookupError:
        pass  # Already gone; the run stays cancelled.
    except OSError as e:
        logger.error(f"Failed to signal run {run_id}: {e}")
        store.revert_cancel(run_id)
        return False
    return True


def main(argv: Optional[List[str]] = None) -> int:
    """Entry point of the background child: ``python -m gradle.run_service <run_id>``."""
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("usage: python -m gradle.run_service <run_id>", file=sys.stderr)
        return 2
    store = RunStore()
    if store.get_run(argv[0]) is None:
        print(f"unknown run id: {argv[0]}", file=sys.stderr)
        return 2
    record = _execute_run(store, argv[0], record_pid=False)
    exit_code = record.get("exit_code") if record else 1
    return exit_code if isinstance(exit_code, int) and 0 <= exit_code < 256 else 1


if __name__ == "__main__":
    sys.exit(main())
