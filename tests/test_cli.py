"""Headless CLI (cli/): parsing, project resolution, policy exit codes, JSON shapes, real runs.

Config, run state and the user policy file are redirected to tmp paths, so the
user's real ~/.config and ~/.local/state are never touched.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

from cli import main as cli_main
from cli.main import find_saved, parse_args, split_passthrough
from cli.project import CliError, find_gradle_root, resolve_project_dir
from cli.runner import RunOptions, exit_code_for, injected_gradle_args
from gradle.gradle_manager import GradleManager
from gradle.run_store import RunStore

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE = REPO_ROOT / "tests" / "fixtures" / "sample-project"

RUN_RESULT_KEYS = {"run_id", "project_dir", "task", "args", "status", "exit_code", "duration_s",
                   "failures", "output_tail", "log_path"}
RUN_INFO_KEYS = {"run_id", "project_dir", "task", "args", "gradle_args", "status", "exit_code",
                 "started_at", "finished_at", "duration_s", "pid", "log_path"}
FAILURE_KEYS = {"success", "failed_tasks", "what_went_wrong", "compile_errors", "test_failures",
                "tests", "build_time", "summary", "truncated"}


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


def run_cli(capsys, *argv: str):
    code = cli_main.main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def run_json(capsys, *argv: str):
    code, out, err = run_cli(capsys, *argv)
    return code, json.loads(out), err


# --------------------------------------------------------------------------- parsing


def test_split_passthrough():
    assert split_passthrough(["run", "build", "--", "-Pa=1", "--", "x"]) == (["run", "build"], ["-Pa=1", "--", "x"])
    assert split_passthrough(["run", "build"]) == (["run", "build"], [])


def test_parse_run_flags_and_gradle_args():
    ns = parse_args(["run", "build", "--json", "--tail", "5", "--yes", "--project", "/p", "--", "-Pfoo=1"])
    assert (ns.command, ns.task, ns.json, ns.tail, ns.yes, ns.project) == ("run", "build", True, 5, True, "/p")
    assert ns.gradle_args == ["-Pfoo=1"]
    assert ns.background is False and ns.dry_run is False


def test_project_and_json_accepted_before_or_after_command():
    before = parse_args(["--project", "/a", "--json", "history"])
    after = parse_args(["history", "--project", "/a", "--json"])
    neither = parse_args(["history"])
    assert (before.project, before.json) == (after.project, after.json) == ("/a", True)
    assert (neither.project, neither.json) == (None, False)


def test_events_overrides_json():
    ns = parse_args(["run", "x", "--events", "--json"])
    assert ns.events is True and ns.json is False


@pytest.mark.parametrize("argv", [
    ["tasks", "--", "-x"],              # passthrough only for run/test
    ["test", "--file", "A.java", "--method", "m", "--line", "3"],
    ["run", "x", "--tail", "-1"],
    ["status"],
    ["bogus"],
])
def test_usage_errors_exit_2(argv, capsys):
    with pytest.raises(SystemExit) as exc:
        parse_args(argv)
    assert exc.value.code == 2


def test_no_command_parses_as_tui():
    assert parse_args([]).command is None
    assert parse_args(["--project", "/x"]).project == "/x"


# --------------------------------------------------------------------------- project resolution


def test_find_gradle_root_walks_up(project):
    nested = project / "a" / "b"
    nested.mkdir(parents=True)
    assert find_gradle_root(str(nested)) == str(project)
    assert find_gradle_root(str(project / "build.gradle")) == str(project)


def test_find_gradle_root_none(tmp_path):
    assert find_gradle_root(str(tmp_path)) is None


def test_resolve_explicit_errors(tmp_path):
    with pytest.raises(CliError) as exc:
        resolve_project_dir(str(tmp_path / "missing"))
    assert exc.value.exit_code == 2
    with pytest.raises(CliError) as exc:
        resolve_project_dir(str(tmp_path))
    assert exc.value.exit_code == 2


def test_resolve_prefers_cwd_then_selected(env, project, tmp_path):
    manager = GradleManager()
    assert resolve_project_dir(None, manager, cwd=str(project / "build.gradle")) == str(project)
    other = tmp_path / "other"
    shutil.copytree(FIXTURE, other)
    manager.add_project(str(other))
    # inside a Gradle project, that project wins over the TUI-selected one
    assert resolve_project_dir(None, manager, cwd=str(project)) == str(project)
    assert resolve_project_dir(None, manager, cwd=str(env.cwd)) == str(other)
    with pytest.raises(CliError):
        resolve_project_dir(None, None, cwd=str(env.cwd))


def test_manager_honours_config_dir_env(env):
    manager = GradleManager()
    assert manager.CONFIG_FILE == env.config / "gradle_cache.json"
    assert GradleManager.CONFIG_DIR != env.config  # class default untouched


def test_no_project_json_error(env, capsys):
    code, doc, _ = run_json(capsys, "history", "--json")
    assert code == 2
    assert set(doc) == {"error", "exit_code"} and doc["exit_code"] == 2


# --------------------------------------------------------------------------- TUI dispatch


def test_tui_with_project_adds_and_selects_root(env, project, monkeypatch):
    launched = []
    monkeypatch.setattr(cli_main, "launch_tui", lambda manager: launched.append(manager) or 0)
    nested = project / "sub"
    nested.mkdir()
    assert cli_main.main(["--project", str(nested)]) == 0
    assert launched[-1].get_selected_project() == str(project)
    assert cli_main.main(["tui", "--project", str(project)]) == 0
    assert cli_main.main([]) == 0
    assert len(launched) == 3
    saved = json.loads((env.config / "gradle_cache.json").read_text())
    assert saved["currently_selected"] == str(project)


def test_headless_import_does_not_load_textual(env):
    code = (
        "import sys, io, contextlib\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        "import app, cli.main\n"
        "with contextlib.redirect_stdout(io.StringIO()):\n"
        "    rc = cli.main.main(['projects', '--json'])\n"
        "print(rc, any(m == 'textual' or m.startswith('textual.') for m in sys.modules))\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                            stdin=subprocess.DEVNULL, env=os.environ.copy(), timeout=60)
    assert result.stdout.split() == ["0", "False"], result.stderr


def test_app_main_delegates(monkeypatch):
    import app

    monkeypatch.setattr(cli_main, "main", lambda argv=None: 7)
    assert app.main() == 7


# --------------------------------------------------------------------------- mcp


def test_mcp_missing_module_is_clean_error(env, capsys, monkeypatch):
    monkeypatch.setitem(sys.modules, "mcp_server.server", None)
    code, out, err = run_cli(capsys, "mcp")
    assert code == 1 and out == "" and "MCP server is not available" in err


def test_mcp_dispatches_to_serve(env, monkeypatch):
    calls = []
    fake = types.ModuleType("mcp_server.server")
    fake.serve = lambda: calls.append(True)
    monkeypatch.setitem(sys.modules, "mcp_server", types.ModuleType("mcp_server"))
    monkeypatch.setitem(sys.modules, "mcp_server.server", fake)
    assert cli_main.main(["mcp"]) == 0
    assert calls == [True]


# --------------------------------------------------------------------------- policy + dry-run


def test_injected_args():
    assert injected_gradle_args(RunOptions(json=True), []) == ["--console=plain"]
    assert injected_gradle_args(RunOptions(json=True), ["--console=rich"]) == []
    events_args = injected_gradle_args(RunOptions(events=True), [])
    assert events_args[:2] == ["--console=plain", "-I"] and events_args[2].endswith(".init.gradle")


def test_dry_run_json_shape(env, project, capsys):
    code, doc, _ = run_json(capsys, "run", "withParams", "--project", str(project), "--dry-run", "--json",
                            "--", "-Pfoo=1")
    assert code == 0
    assert doc["dry_run"] is True and doc["would_run"] is True
    assert doc["command"] == ["./gradlew", "withParams", "-Pfoo=1", "--console=plain"]
    assert doc["policy"]["action"] == "allow" and doc["policy"]["reason"].startswith("no policy rule matched")
    assert doc["project_dir"] == str(project) and doc["args"] == ["-Pfoo=1"]
    assert not env.state.exists() or not list(env.state.glob("*.json"))  # nothing ran


def test_dry_run_text(env, project, capsys):
    code, out, _ = run_cli(capsys, "run", "hello", "--project", str(project), "--dry-run")
    assert code == 0
    assert "command: ./gradlew hello --console=plain" in out
    assert "policy: allow" in out


def test_deny_exits_3_with_json(env, project, capsys):
    code, doc, _ = run_json(capsys, "run", "hello", "--project", str(project), "--json", "--", "-I", "x.gradle")
    assert code == 3
    assert doc["status"] == "denied" and doc["run_id"] is None and doc["exit_code"] is None
    assert doc["policy"]["action"] == "deny" and "init script" in doc["error"]


def test_project_policy_deny(env, project, capsys):
    (project / ".lazygradle.json").write_text(json.dumps({"policy": {"deny": ["hel*"]}}))
    code, out, err = run_cli(capsys, "run", "hello", "--project", str(project))
    assert code == 3 and out == "" and "denied by policy" in err
    code, doc, _ = run_json(capsys, "run", "hello", "--project", str(project), "--dry-run", "--json")
    assert code == 3 and doc["would_run"] is False and doc["policy"]["matched"] == "hel*"


def test_confirm_exits_4_without_prompting(env, project, capsys, monkeypatch):
    import io

    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))  # not a TTY: must not be read
    code, doc, _ = run_json(capsys, "run", "publish", "--project", str(project), "--json")
    assert code == 4
    assert doc["status"] == "confirmation_required" and doc["policy"]["matched"] == "publish*"
    assert "--yes" in doc["error"]
    assert sys.stdin.read() == "y\n"
    code, out, err = run_cli(capsys, "run", "publish", "--project", str(project))
    assert code == 4 and "--yes" in err


def test_confirm_dry_run_with_yes(env, project, capsys):
    code, doc, _ = run_json(capsys, "run", "publish", "--project", str(project), "--dry-run", "--yes", "--json")
    assert code == 0 and doc["would_run"] is True and doc["policy"]["action"] == "confirm"
    code, doc, _ = run_json(capsys, "run", "publish", "--project", str(project), "--dry-run", "--json")
    assert code == 4 and doc["would_run"] is False


# --------------------------------------------------------------------------- saved configs


def _save_config(project: Path):
    manager = GradleManager()
    manager.add_project(str(project))
    manager.select_project(str(project))
    manager.save_execution_config("withParams", "both", ["-Pfoo=1", "-Pbar=2"], {"SECRET_TOKEN": "s3cr3t"})
    return manager.get_project_info(str(project)).saved_executions[0]["id"]


def test_saved_lists_without_env_values(env, project, capsys):
    saved_id = _save_config(project)
    code, out, _ = run_cli(capsys, "saved", "--json")
    doc = json.loads(out)
    assert code == 0 and doc["project_dir"] == str(project)
    assert doc["saved"] == [{
        "id": saved_id, "label": "both", "task_name": "withParams", "args": ["-Pfoo=1", "-Pbar=2"],
        "env_var_names": ["SECRET_TOKEN"], "created_at": doc["saved"][0]["created_at"],
        "last_used": doc["saved"][0]["last_used"],
    }]
    assert "s3cr3t" not in out


def test_run_saved_by_label_and_id(env, project, capsys):
    saved_id = _save_config(project)
    for key in ("both", saved_id):
        code, doc, _ = run_json(capsys, "run", "withParams", "--saved", key, "--dry-run", "--json", "--", "-q")
        assert code == 0
        assert doc["args"] == ["-Pfoo=1", "-Pbar=2", "-q"]
        assert doc["env_var_names"] == ["SECRET_TOKEN"]
    code, doc, _ = run_json(capsys, "run", "hello", "--saved", "both", "--dry-run", "--json")
    assert code == 2 and "no saved configuration" in doc["error"]


def test_find_saved_id_task_mismatch():
    rows = [{"id": "saved_1", "label": "x", "task_name": "a"}]
    with pytest.raises(CliError) as exc:
        find_saved(rows, "saved_1", "b")
    assert exc.value.exit_code == 2


# --------------------------------------------------------------------------- run store views


def _fake_run(env, project: Path, status: str = "failed", exit_code=1, lines=()) -> str:
    store = RunStore()
    record = store.create_run(str(project), "build", ["-Px=1"], pid=None)
    for line in lines:
        store.append_output(record["run_id"], line)
    store.finish_run(record["run_id"], status, exit_code)
    return record["run_id"]


def test_exit_code_for():
    assert exit_code_for({"status": "success", "exit_code": 0}) == 0
    assert exit_code_for({"status": "failed", "exit_code": 1}) == 1
    assert exit_code_for({"status": "failed", "exit_code": -15}) == 1
    assert exit_code_for({"status": "failed", "exit_code": None}) == 1
    assert exit_code_for({"status": "cancelled", "exit_code": None}) == 130


def test_status_history_output(env, project, capsys):
    run_id = _fake_run(env, project, lines=["a", "##LAZYGRADLE## {\"event\":\"build_started\"}", "b", "c"])
    code, info, _ = run_json(capsys, "status", run_id, "--json")
    assert code == 0 and set(info) == RUN_INFO_KEYS
    assert info["args"] == ["-Px=1"] and info["status"] == "failed" and info["exit_code"] == 1
    assert isinstance(info["duration_s"], float)

    code, doc, _ = run_json(capsys, "history", "--project", str(project), "--limit", "5", "--json")
    assert code == 0 and [r["run_id"] for r in doc["runs"]] == [run_id]

    code, doc, _ = run_json(capsys, "output", run_id, "--tail", "2", "--json")
    assert code == 0 and doc == {"run_id": run_id, "status": "failed", "lines": ["b", "c"]}
    code, out, _ = run_cli(capsys, "output", run_id)
    assert out.splitlines()[0] == "a"


def test_failures_defaults_to_latest(env, project, capsys):
    _fake_run(env, project, "success", 0, ["BUILD SUCCESSFUL in 1s"])
    latest = _fake_run(env, project, lines=[
        "> Task :failing FAILED", "* What went wrong:", "Execution failed for task ':failing'.",
        "> boom", "", "* Try:", "BUILD FAILED in 1s",
    ])
    code, doc, _ = run_json(capsys, "failures", "--project", str(project), "--json")
    assert code == 0 and doc["run_id"] == latest
    assert set(doc) == {"run_id", "task", "status", "exit_code", "failures"}
    assert set(doc["failures"]) == FAILURE_KEYS and doc["failures"]["failed_tasks"] == [":failing"]
    code, out, _ = run_cli(capsys, "failures", latest)
    assert "BUILD FAILED" in out and "> boom" in out


def test_unknown_run_id(env, capsys):
    for cmd in ("status", "output", "failures", "cancel"):
        code, doc, _ = run_json(capsys, cmd, "nope", "--json")
        assert code == 1 and doc["error"] == "unknown run id: nope"


def test_cancel_finished_run_fails(env, project, capsys):
    run_id = _fake_run(env, project, "success", 0)
    code, doc, _ = run_json(capsys, "cancel", run_id, "--json")
    assert code == 1 and doc == {"run_id": run_id, "cancelled": False, "status": "success"}


# --------------------------------------------------------------------------- test command


def _java_test(project: Path) -> Path:
    src = project / "src" / "test" / "java" / "com" / "x" / "FooTest.java"
    src.parent.mkdir(parents=True)
    src.write_text("package com.x;\nclass FooTest {\n  @Test\n  void adds() {\n    int a = 1;\n  }\n}\n")
    return src


def test_test_dry_run_resolves_target(env, project, capsys, monkeypatch):
    src = _java_test(project)
    monkeypatch.chdir(project)
    code, doc, _ = run_json(capsys, "test", "--file", "src/test/java/com/x/FooTest.java", "--line", "5",
                            "--dry-run", "--json")
    assert code == 0
    assert doc["project_dir"] == str(project)
    assert doc["task"] == ":test" and doc["args"] == ["--tests", "com.x.FooTest.adds"]
    assert doc["test_target"]["class"] == "com.x.FooTest"
    assert doc["command"] == ["./gradlew", ":test", "--tests", "com.x.FooTest.adds", "--console=plain"]
    code, doc, _ = run_json(capsys, "test", "--file", str(src), "--method", "other", "--dry-run", "--json")
    assert doc["args"] == ["--tests", "com.x.FooTest.other"]


def test_test_invalid_target_exits_2(env, project, capsys):
    code, doc, _ = run_json(capsys, "test", "--project", str(project), "--file", str(project / "build.gradle"),
                            "--json")
    assert code == 2 and "source file" in doc["error"]


# --------------------------------------------------------------------------- real Gradle runs


def test_real_run_success_json(env, project, capsys):
    code, doc, err = run_json(capsys, "run", "withParams", "--project", str(project), "--json", "--", "-Pfoo=1")
    assert code == 0, err
    assert set(doc) == RUN_RESULT_KEYS
    assert doc["status"] == "success" and doc["exit_code"] == 0 and doc["task"] == "withParams"
    assert doc["args"] == ["-Pfoo=1"] and doc["failures"]["success"] is True
    assert "foo=1 bar=<unset>" in doc["output_tail"]
    assert "foo=1 bar=<unset>" in err  # progress goes to stderr in JSON mode
    assert RunStore().get_run(doc["run_id"])["gradle_args"] == ["--console=plain"]


def test_real_run_failure_json(env, project, capsys):
    code, doc, _ = run_json(capsys, "run", "failing", "--project", str(project), "--json", "--quiet", "--tail", "3")
    assert code == 1
    assert doc["status"] == "failed" and doc["exit_code"] == 1
    assert doc["failures"]["success"] is False and doc["failures"]["failed_tasks"] == [":failing"]
    assert "intentional fixture failure" in doc["failures"]["what_went_wrong"]
    assert len(doc["output_tail"]) == 3


def test_real_run_events_jsonl(env, project, capsys):
    code, out, _ = run_cli(capsys, "run", "failing", "--project", str(project), "--events")
    assert code == 1
    lines = [json.loads(line) for line in out.splitlines()]
    kinds = [line["event"] for line in lines]
    assert kinds[0] == "run_started" and kinds[-1] == "result"
    assert "task_finished" in kinds
    assert lines[-1]["status"] == "failed" and lines[-1]["run_id"] == lines[0]["run_id"]
    assert not any("##LAZYGRADLE##" in line for line in lines[-1]["output_tail"])


def test_real_run_text_streams_to_stdout(env, project, capsys):
    code, out, err = run_cli(capsys, "run", "hello", "--project", str(project))
    assert code == 0
    assert "Hello from sample" in out
    assert "success" in err


def test_real_run_quiet_and_errors_only(env, project, capsys):
    code, out, _ = run_cli(capsys, "run", "hello", "--project", str(project), "--quiet")
    assert code == 0 and out.startswith("BUILD SUCCESSFUL") and len(out.splitlines()) == 1
    code, out, _ = run_cli(capsys, "run", "failing", "--project", str(project), "--errors-only")
    assert code == 1 and out.splitlines()[0] == "* What went wrong:"
    assert "Hello" not in out and "BUILD FAILED" not in out


def test_real_background_run(env, project, capsys):
    import time

    code, info, _ = run_json(capsys, "run", "hello", "--project", str(project), "--background", "--json")
    assert code == 0 and set(info) == RUN_INFO_KEYS and info["status"] == "running"
    deadline = time.time() + 120
    while time.time() < deadline:
        record = RunStore().get_run(info["run_id"])
        if record["status"] != "running":
            break
        time.sleep(0.3)
    assert record["status"] == "success" and record["exit_code"] == 0


# --------------------------------------------------------------------------- regression: review findings


def _fake_project(tmp_path: Path, body: str) -> Path:
    """A Gradle-looking project whose gradlew is a shell script (no Java)."""
    proj = tmp_path / "fake"
    proj.mkdir()
    (proj / "settings.gradle").write_text("")
    gradlew = proj / "gradlew"
    gradlew.write_text('#!/bin/sh\nif [ "$1" = tasks ]; then exit 0; fi\n' + body)
    gradlew.chmod(0o755)
    return proj


@pytest.mark.parametrize("argv", [
    ["tasks", "--json", "--bogus"], ["run", "--json"], ["history", "--json", "--limit", "-1"],
    ["projects", "--json", "--", "x"],
])
def test_usage_errors_in_json_mode_print_json(argv, capsys):
    with pytest.raises(SystemExit) as exc:
        parse_args(argv)
    assert exc.value.code == 2
    captured = capsys.readouterr()
    doc = json.loads(captured.out)
    assert doc["exit_code"] == 2 and doc["error"]
    assert "usage:" in captured.err


def test_usage_error_with_events_prints_jsonl(capsys):
    with pytest.raises(SystemExit):
        parse_args(["run", "x", "--events", "--tail", "-5"])
    line = json.loads(capsys.readouterr().out)
    assert line["event"] == "error" and line["exit_code"] == 2


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as exc:
        parse_args(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.startswith("lazygradle ")


def test_events_dry_run_and_background_are_jsonl(env, tmp_path, capsys):
    proj = _fake_project(tmp_path, "echo ran\n")
    code, out, _ = run_cli(capsys, "run", "hello", "--project", str(proj), "--events", "--dry-run")
    assert code == 0
    lines = [json.loads(line) for line in out.splitlines()]
    assert len(lines) == 1 and lines[0]["event"] == "dry_run" and lines[0]["would_run"] is True
    code, out, _ = run_cli(capsys, "run", "hello", "--project", str(proj), "--events", "--background", "--yes")
    assert code == 0
    lines = [json.loads(line) for line in out.splitlines()]
    assert len(lines) == 1 and lines[0]["event"] == "run_started" and lines[0]["run_id"]


def test_broken_pipe_exits_quietly(env, tmp_path, monkeypatch):
    class Closed:
        def write(self, _):
            raise BrokenPipeError(32, "Broken pipe")

        def flush(self):
            raise BrokenPipeError(32, "Broken pipe")

    _fake_run(env, _fake_project(tmp_path, ""))
    monkeypatch.setattr(sys, "stdout", Closed())
    assert cli_main.main(["history", "--project", str(tmp_path / "fake")]) == 141


def test_cwd_project_beats_selected_project(env, project, tmp_path, capsys, monkeypatch):
    other = tmp_path / "other"
    shutil.copytree(FIXTURE, other)
    GradleManager().add_project(str(other))  # becomes the selected project
    monkeypatch.chdir(project)
    code, doc, _ = run_json(capsys, "run", "hello", "--dry-run", "--json")
    assert code == 0 and doc["project_dir"] == str(project)


def test_tasks_in_gradle_args_need_confirmation(env, tmp_path, capsys):
    proj = _fake_project(tmp_path, "echo PUBLISHED\n")
    code, doc, _ = run_json(capsys, "run", "hello", "--project", str(proj), "--json", "--", "publish")
    assert code == 4 and doc["status"] == "confirmation_required"
    assert "from the arguments" in doc["policy"]["reason"]
    assert not env.state.exists() or not list(env.state.glob("*.json"))  # nothing ran


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="POSIX signals")
@pytest.mark.parametrize("signame", ["SIGTERM", "SIGHUP"])
def test_sigterm_cancels_foreground_run_and_stops_gradle(env, tmp_path, signame):
    import signal
    import time

    marker = tmp_path / "gradle.pid"
    proj = _fake_project(tmp_path, f'echo $$ > "{marker}"\necho started\nexec sleep 60\n')
    cli = subprocess.Popen([sys.executable, str(REPO_ROOT / "app.py"), "run", "build", "--project", str(proj),
                            "--json", "--yes"], cwd=str(env.cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = time.monotonic() + 30
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert marker.exists()
    time.sleep(0.3)
    gradle_pid = int(marker.read_text())
    cli.send_signal(getattr(signal, signame))
    out, _ = cli.communicate(timeout=30)
    assert cli.returncode == 130
    doc = json.loads(out)
    assert doc["status"] == "cancelled"
    assert RunStore().get_run(doc["run_id"])["status"] == "cancelled"
    time.sleep(0.2)
    with pytest.raises(ProcessLookupError):
        os.kill(gradle_pid, 0)


def test_dry_run_does_not_run_gradle_or_register_the_project(env, tmp_path, capsys):
    marker = tmp_path / "gradle-was-run"
    proj = tmp_path / "fresh"
    proj.mkdir()
    (proj / "settings.gradle").write_text("")
    gradlew = proj / "gradlew"
    gradlew.write_text(f'#!/bin/sh\ntouch "{marker}"\n')
    gradlew.chmod(0o755)
    code, doc, _ = run_json(capsys, "run", "build", "--project", str(proj), "--dry-run", "--json")
    assert code == 0 and doc["would_run"] is True
    assert not marker.exists(), "a dry run must not execute the wrapper"
    assert GradleManager().list_all_projects() == {}


def test_failed_run_without_build_failed_line_is_not_reported_as_success(env, tmp_path, capsys):
    """A wrapper that dies with an unusual exit code and no Gradle output."""
    proj = _fake_project(tmp_path, "echo boom >&2\nexit 3\n")
    code, doc, _ = run_json(capsys, "run", "build", "--project", str(proj), "--json", "--yes")
    assert code == 1, "Gradle's exit code 3 must not look like 'denied by policy'"
    assert doc["status"] == "failed" and doc["exit_code"] == 3
    assert doc["failures"]["success"] is False
    assert doc["failures"]["summary"] == "BUILD FAILED: Gradle exited with code 3"
    code, out, _ = run_cli(capsys, "run", "build", "--project", str(proj), "--quiet", "--yes")
    assert code == 1 and "BUILD SUCCESSFUL" not in out and "BUILD FAILED" in out


def test_exit_code_never_collides_with_policy_codes():
    for gradle_code in (3, 4, 130, 137):
        assert exit_code_for({"status": "failed", "exit_code": gradle_code}) == 1
    assert exit_code_for({"status": "cancelled", "exit_code": 3}) == 130


def test_failures_of_an_older_run_ignore_reports_written_later(env, tmp_path, capsys):
    import time

    proj = _fake_project(tmp_path, "")
    first = _fake_run(env, proj, status="success", exit_code=0, lines=["BUILD SUCCESSFUL in 1s"])
    reports = proj / "build" / "test-results" / "test"
    reports.mkdir(parents=True)
    report = reports / "TEST-p.LaterTest.xml"
    report.write_text('<testsuite><testcase classname="p.LaterTest" name="x"><failure message="m">'
                      'at p.LaterTest.x(LaterTest.java:3)</failure></testcase></testsuite>')
    later = time.time() + 60
    os.utime(report, (later, later))
    code, doc, _ = run_json(capsys, "failures", first, "--project", str(proj), "--json")
    assert code == 0
    assert doc["failures"]["test_failures"] == [] and doc["failures"]["success"] is True


def test_find_gradle_root_prefers_the_wrapper_over_inner_settings(tmp_path):
    root = tmp_path / "repo"
    (root / "build-logic" / "src").mkdir(parents=True)
    (root / "settings.gradle.kts").write_text("")
    (root / "gradlew").write_text("")
    (root / "build-logic" / "settings.gradle.kts").write_text("")
    assert find_gradle_root(str(root / "build-logic" / "src")) == str(root)
    # No wrapper anywhere: the outermost settings file is the project.
    (root / "gradlew").unlink()
    assert find_gradle_root(str(root / "build-logic")) == str(root)


def test_symlinked_project_path_is_the_same_project(env, tmp_path, capsys):
    real = _fake_project(tmp_path, "")
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    manager = GradleManager()
    manager.add_project(str(link))
    assert list(GradleManager().list_all_projects()) == [str(real)]
    run_id = _fake_run(env, link)
    code, doc, _ = run_json(capsys, "history", "--project", str(real), "--json")
    assert code == 0 and [r["run_id"] for r in doc["runs"]] == [run_id]
    assert find_gradle_root(str(link)) == str(real)
