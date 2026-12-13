"""RunStore persistence — pure filesystem, no subprocess."""

from __future__ import annotations

import json
import os

import pytest

from gradle.run_store import RunStore, default_state_dir, new_run_id


@pytest.fixture
def store(tmp_path):
    return RunStore(tmp_path / "runs")


def test_default_state_dir_honours_env(monkeypatch, tmp_path):
    monkeypatch.delenv("LAZYGRADLE_STATE_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    assert default_state_dir() == tmp_path / "xdg" / "lazygradle" / "runs"

    monkeypatch.delenv("XDG_STATE_HOME")
    expected = os.path.join(os.path.expanduser("~"), ".local", "state", "lazygradle", "runs")
    assert str(default_state_dir()) == expected

    monkeypatch.setenv("LAZYGRADLE_STATE_DIR", str(tmp_path / "override"))
    assert default_state_dir() == tmp_path / "override"
    assert RunStore().root == tmp_path / "override"


def test_run_ids_are_unique_and_sortable():
    ids = [new_run_id() for _ in range(200)]
    assert len(set(ids)) == 200
    assert ids == sorted(ids)  # strictly increasing within a process
    assert all(len(i) <= 32 for i in ids)


def test_create_run_writes_metadata_and_empty_log(store, tmp_path):
    rec = store.create_run(str(tmp_path), "build", ["--info"], pid=123)
    assert rec["status"] == "running"
    assert rec["exit_code"] is None and rec["finished_at"] is None
    assert rec["project_dir"] == str(tmp_path)
    assert rec["parameters"] == ["--info"]
    assert rec["pid"] == 123
    for key in ("run_id", "project_dir", "task", "parameters", "status", "exit_code",
                "started_at", "finished_at", "pid"):
        assert key in rec
    on_disk = json.loads((store.root / f"{rec['run_id']}.json").read_text())
    assert on_disk == rec
    assert store.read_output(rec["run_id"]) == ""


def test_append_and_read_output_with_tail(store, tmp_path):
    rid = store.create_run(str(tmp_path), "build")["run_id"]
    for i in range(5):
        store.append_output(rid, f"line {i}")
    assert store.read_output(rid) == "".join(f"line {i}\n" for i in range(5))
    assert store.read_output(rid, tail=2) == "line 3\nline 4\n"
    assert store.read_output(rid, tail=0) == ""
    assert store.read_output("nope") is None


def test_finish_run_sets_status_and_exit_code(store, tmp_path):
    rid = store.create_run(str(tmp_path), "build")["run_id"]
    rec = store.finish_run(rid, "failed", 1)
    assert rec["status"] == "failed" and rec["exit_code"] == 1
    assert rec["finished_at"]
    assert store.get_run(rid) == rec
    with pytest.raises(ValueError):
        store.finish_run(rid, "running")


def test_cancelled_is_not_overwritten_by_late_finish(store, tmp_path):
    rid = store.create_run(str(tmp_path), "build")["run_id"]
    store.finish_run(rid, "cancelled")
    rec = store.finish_run(rid, "failed", 143)
    assert rec["status"] == "cancelled"
    assert rec["exit_code"] == 143


def test_list_runs_newest_first_filtered_and_limited(store, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    ids = [store.create_run(str(a if i % 2 else b), f"t{i}")["run_id"] for i in range(6)]
    listed = store.list_runs(limit=None)
    assert [r["run_id"] for r in listed] == sorted(ids, reverse=True)
    assert len(store.list_runs(limit=2)) == 2
    only_a = store.list_runs(project_dir=str(a), limit=None)
    assert len(only_a) == 3 and all(r["project_dir"] == str(a) for r in only_a)


def test_list_runs_on_missing_dir_is_empty(tmp_path):
    assert RunStore(tmp_path / "missing").list_runs() == []


def test_prune_keeps_newest_and_running(store, tmp_path):
    ids = [store.create_run(str(tmp_path), f"t{i}")["run_id"] for i in range(5)]
    for rid in ids[1:]:
        store.finish_run(rid, "success", 0)
    # ids[0] is the oldest and still running: must survive.
    removed = store.prune(keep=2)
    assert set(removed) == set(ids[1:3])
    remaining = {r["run_id"] for r in store.list_runs(limit=None)}
    assert remaining == {ids[0], ids[3], ids[4]}
    assert not (store.root / f"{ids[1]}.log").exists()


def test_rejects_path_traversal_ids(store):
    assert store.get_run("../etc/passwd") is None
    assert store.read_output("../x") is None
    with pytest.raises(ValueError):
        store.append_output("../x", "line")


def test_atomic_write_leaves_no_temp_files(store, tmp_path):
    rid = store.create_run(str(tmp_path), "build")["run_id"]
    store.update_run(rid, pid=5)
    store.finish_run(rid, "success", 0)
    names = sorted(p.name for p in store.root.iterdir() if not p.name.endswith(".lock"))
    assert names == [f"{rid}.json", f"{rid}.log"]


# ---------------------------------------------------------------- regression: review findings


def _dead_pid() -> int:
    import subprocess
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid


def test_running_record_with_dead_owner_is_marked_lost(store, tmp_path):
    rid = store.create_run(str(tmp_path), "build")["run_id"]
    assert store.get_run(rid)["status"] == "running"  # owner (this process) is alive
    store.update_run(rid, owner_pid=_dead_pid(), owner_start=None)
    record = store.get_run(rid)
    assert record["status"] == "failed" and record["lost"] is True and record["finished_at"]
    assert store.list_runs(limit=None)[0]["status"] == "failed"


def test_owner_pid_reused_by_another_process_is_lost(store, tmp_path):
    rid = store.create_run(str(tmp_path), "build")["run_id"]
    store.update_run(rid, owner_start="not-the-real-start-time")
    assert store.list_runs(limit=None)[0]["status"] == "failed"


def test_records_without_owner_are_left_alone(store, tmp_path):
    rid = store.create_run(str(tmp_path), "build")["run_id"]
    store.update_run(rid, owner_pid=None)
    assert store.get_run(rid)["status"] == "running"


def test_list_runs_limit_zero_is_empty(store, tmp_path):
    store.create_run(str(tmp_path), "build")
    assert store.list_runs(limit=0) == []


def test_concurrent_writers_in_different_processes_do_not_lose_updates(store, tmp_path):
    """finish_run in one process vs update_run in another (parent vs background child)."""
    import subprocess
    import sys
    from pathlib import Path

    ids = [store.create_run(str(tmp_path), "build")["run_id"] for _ in range(150)]
    repo = str(Path(__file__).resolve().parent.parent)
    script = (
        "import sys\n"
        "from gradle.run_store import RunStore\n"
        "store = RunStore(sys.argv[1])\n"
        "for rid in sys.argv[3:]:\n"
        "    if sys.argv[2] == 'finish':\n"
        "        store.finish_run(rid, 'success', 0)\n"
        "    else:\n"
        "        store.update_run(rid, pid=123, pgid=123)\n"
    )
    procs = [subprocess.Popen([sys.executable, "-c", script, str(store.root), mode, *ids], cwd=repo)
             for mode in ("finish", "update")]
    for proc in procs:
        assert proc.wait(timeout=60) == 0
    for rid in ids:
        record = store._read_meta(rid)
        assert record["status"] == "success" and record["pid"] == 123, rid


def test_lost_run_detection_without_procfs(store, tmp_path, monkeypatch):
    """macOS and the BSDs have no /proc: liveness then rests on kill(0) alone. A dead owner
    is still detected; a live one is trusted even though its start time cannot be checked."""
    from gradle import run_store

    monkeypatch.setattr(run_store, "_proc_stat", lambda pid: None)
    assert run_store.process_start_time(os.getpid()) is None

    alive = store.create_run(str(tmp_path), "build")["run_id"]
    assert store.get_run(alive)["owner_start"] is None
    assert store.get_run(alive)["status"] == "running"
    store.update_run(alive, owner_start="unverifiable")
    assert store.get_run(alive)["status"] == "running"

    dead = store.create_run(str(tmp_path), "build")["run_id"]
    store.update_run(dead, owner_pid=_dead_pid())
    record = store.get_run(dead)
    assert record["status"] == "failed" and record["lost"] is True


def test_state_dir_and_logs_are_private(tmp_path):
    import stat

    from gradle.run_store import RunStore

    root = tmp_path / "private-state"
    store = RunStore(root)
    rid = store.create_run(str(tmp_path), "build")["run_id"]
    store.append_output(rid, "token=hunter2")
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert stat.S_IMODE(store.log_path(rid).stat().st_mode) == 0o600
    assert stat.S_IMODE((root / f"{rid}.json").stat().st_mode) == 0o600
