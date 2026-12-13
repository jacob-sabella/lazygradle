"""run_service against fake `gradlew` shell scripts — no Java, no network."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path

import pytest

from gradle import run_service
from gradle.gradle_wrapper import GradleWrapper
from gradle.run_service import cancel_run, run_task_headless, start_task_background
from gradle.run_store import RunStore


@pytest.fixture(autouse=True)
def isolated_state_dir(tmp_path, monkeypatch):
    """Never touch the user's real ~/.local/state."""
    state = tmp_path / "state"
    monkeypatch.setenv("LAZYGRADLE_STATE_DIR", str(state))
    return state


@pytest.fixture
def store(isolated_state_dir):
    return RunStore(isolated_state_dir)


def make_project(tmp_path: Path, script_body: str) -> Path:
    project = tmp_path / "proj"
    project.mkdir(exist_ok=True)
    gradlew = project / "gradlew"
    gradlew.write_text("#!/bin/sh\n" + script_body)
    gradlew.chmod(0o755)
    return project


def group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_for(predicate, timeout: float = 15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("condition not met in time")


def test_wrapper_on_process_receives_popen(tmp_path):
    project = make_project(tmp_path, "exit 0\n")
    seen = []
    output, error = GradleWrapper(str(project)).run_custom_gradle_task("x", on_process=seen.append)
    assert error is None
    assert len(seen) == 1 and isinstance(seen[0], subprocess.Popen)


def test_wrapper_exposes_exit_code_on_failure(tmp_path):
    project = make_project(tmp_path, "exit 7\n")
    _, error = GradleWrapper(str(project)).run_custom_gradle_task("x", on_stdout=lambda _: None)
    assert error.error_code == 7


def test_headless_success_records_output_and_exit_code(tmp_path, store):
    project = make_project(tmp_path, 'echo "task=$1 args=$2 $3"\necho "warn" >&2\nexit 0\n')
    lines = []
    rec = run_task_headless(str(project), "build", ["-Pa=1"], on_line=lines.append,
                            store=store, extra_gradle_args=["--offline"])
    assert rec["status"] == "success"
    assert rec["exit_code"] == 0
    assert rec["finished_at"]
    assert rec["pid"]  # gradle process pid recorded
    assert "task=build args=-Pa=1 --offline" in lines
    assert "warn" in lines
    out = store.read_output(rec["run_id"])
    assert "task=build args=-Pa=1 --offline" in out and "warn" in out


def test_headless_failure_returns_real_exit_code(tmp_path, store):
    project = make_project(tmp_path, 'echo "boom" >&2\nexit 3\n')
    rec = run_task_headless(str(project), "build", store=store)
    assert rec["status"] == "failed"
    assert rec["exit_code"] == 3
    assert "boom" in store.read_output(rec["run_id"])


def test_headless_missing_gradlew_is_failed_with_message(tmp_path, store):
    empty = tmp_path / "empty"
    empty.mkdir()
    rec = run_task_headless(str(empty), "build", store=store)
    assert rec["status"] == "failed"
    assert rec["exit_code"] == -1
    assert "ERROR:" in store.read_output(rec["run_id"])


def test_headless_accepts_manager(tmp_path, store):
    project = make_project(tmp_path, "echo ok\n")

    class FakeManager:
        def get_selected_project(self):
            return str(project)

    rec = run_task_headless(FakeManager(), "build", store=store)
    assert rec["project_dir"] == str(project)
    assert rec["status"] == "success"


def test_headless_env_vars_reach_gradle(tmp_path, store):
    project = make_project(tmp_path, 'echo "v=$MY_VAR"\n')
    rec = run_task_headless(str(project), "build", store=store, env_vars={"MY_VAR": "42"})
    assert "v=42" in store.read_output(rec["run_id"])


def test_cancel_foreground_run(tmp_path, store):
    project = make_project(tmp_path, "echo started\nexec sleep 30\n")
    result = {}
    thread = threading.Thread(
        target=lambda: result.update(run_task_headless(str(project), "build", store=store)))
    thread.start()
    run = wait_for(lambda: next((r for r in store.list_runs() if r.get("pid")), None))
    wait_for(lambda: "started" in store.read_output(run["run_id"]))
    assert cancel_run(run["run_id"], store=store) is True
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert result["status"] == "cancelled"
    assert result["exit_code"] is not None  # filled in after the kill
    assert cancel_run(run["run_id"], store=store) is False  # already finished


def test_background_run_completes(tmp_path, store):
    project = make_project(tmp_path, 'echo "bg $1"\nexit 0\n')
    rec = start_task_background(str(project), "assemble", store=store)
    assert rec["status"] == "running"
    assert rec["pid"] and rec["pgid"] == rec["pid"]
    done = wait_for(lambda: (r := store.get_run(rec["run_id"]))["status"] != "running" and r)
    assert done["status"] == "success"
    assert done["exit_code"] == 0
    assert "bg assemble" in store.read_output(rec["run_id"])


def test_background_run_failure_exit_code(tmp_path, store):
    project = make_project(tmp_path, "exit 5\n")
    rec = start_task_background(str(project), "assemble", store=store)
    done = wait_for(lambda: (r := store.get_run(rec["run_id"]))["status"] != "running" and r)
    assert done["status"] == "failed"
    assert done["exit_code"] == 5


def test_cancel_background_run_kills_process_group(tmp_path, store):
    project = make_project(tmp_path, "echo started\nsleep 30\n")
    rec = start_task_background(str(project), "assemble", store=store)
    wait_for(lambda: "started" in store.read_output(rec["run_id"]))
    assert cancel_run(rec["run_id"], store=store) is True
    child = next(p for p in run_service._children if p.pid == rec["pid"])
    child.wait(timeout=10)
    wait_for(lambda: not group_alive(rec["pgid"]), timeout=5)  # sh + sleep both gone
    assert store.get_run(rec["run_id"])["status"] == "cancelled"


def test_cancel_unknown_or_pidless_run(tmp_path, store):
    assert cancel_run("20260101-000000-000000-abcdef", store=store) is False
    rid = store.create_run(str(tmp_path), "build")["run_id"]  # no pid, e.g. TUI run
    assert cancel_run(rid, store=store) is False
    assert store.get_run(rid)["status"] == "running"


def test_child_main_rejects_bad_args(store):
    assert run_service.main([]) == 2
    assert run_service.main(["20260101-000000-000000-abcdef"]) == 2


@pytest.mark.asyncio
async def test_tui_run_is_recorded_in_store(tmp_path, store, gm):
    """Running a task from the TUI writes a run record with raw output lines."""
    from ui.lazy_gradle_app import LazyGradleApp
    from ui.gradle_project_task_viewer import GradleProjectTaskViewer

    project = make_project(
        tmp_path,
        'if [ "$1" = "tasks" ]; then echo "hello - Says hello"; exit 0; fi\n'
        'echo "[hi] from $1"\n',
    )
    gm.add_project(str(project))
    gm.update_project_tasks(str(project))

    app = LazyGradleApp(gm)
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause()
        await pilot.pause()
        viewer = app.query_one(GradleProjectTaskViewer)
        viewer.selected_task = next(t for t in viewer.tasks if t.name == "hello")
        await viewer.run_task()
        if viewer.running_task is not None:
            await viewer.running_task
        for _ in range(5):
            await pilot.pause()

    runs = store.list_runs()
    assert len(runs) == 1
    assert runs[0]["task"] == "hello"
    assert runs[0]["status"] == "success"
    assert runs[0]["project_dir"] == str(project)
    assert "[hi] from hello" in store.read_output(runs[0]["run_id"])  # raw, not markup-escaped


# ---------------------------------------------------------------- regression: review findings


def test_cancel_does_not_signal_a_reused_pid(tmp_path, store):
    victim = subprocess.Popen(["sleep", "30"])
    try:
        rid = store.create_run(str(tmp_path), "build")["run_id"]
        store.update_run(rid, pid=victim.pid, pid_start="0")  # recorded start time differs
        assert cancel_run(rid, store=store) is False
        time.sleep(0.2)
        assert victim.poll() is None  # the unrelated process was not killed
        assert store.get_run(rid)["status"] == "running"  # owner (this test) still alive
    finally:
        victim.kill()
        victim.wait()


def test_sigkilled_background_child_is_reported_lost(tmp_path, store):
    import signal

    project = make_project(tmp_path, "echo started\nsleep 30\n")
    rec = start_task_background(str(project), "assemble", store=store)
    wait_for(lambda: "started" in store.read_output(rec["run_id"]))
    assert store.get_run(rec["run_id"])["owner_pid"] == rec["pid"]
    os.kill(rec["pid"], signal.SIGKILL)
    done = wait_for(lambda: (r := store.get_run(rec["run_id"]))["status"] != "running" and r)
    assert done["status"] == "failed" and done["lost"] is True
    os.killpg(rec["pgid"], signal.SIGKILL)  # the orphaned fake gradle
    assert cancel_run(rec["run_id"], store=store) is False


def test_starting_a_run_prunes_old_runs(tmp_path, store, monkeypatch):
    calls = []
    monkeypatch.setattr(RunStore, "prune", lambda self, keep=200: calls.append(keep) or [])
    project = make_project(tmp_path, "exit 0\n")
    run_task_headless(str(project), "build", store=store)
    assert calls == [200]
