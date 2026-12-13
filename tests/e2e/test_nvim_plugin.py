"""The Neovim plugin in a real headless Neovim, against real Gradle runs.

Each test runs one Lua spec (tests/e2e/lua/specs/) that drives the user commands and
records what it saw; the assertions live here.
"""

from __future__ import annotations

import json

import pytest

from .harness.nvim import run_spec

ERROR, WARN = 4, 3
CALC = "src/main/java/com/example/Calc.java"
CALC_TEST = "src/test/java/com/example/CalcTest.java"
COMMANDS = {"LazyGradle", "LazyGradleRun", "LazyGradleTasks", "LazyGradleTestNearest", "LazyGradleTestFile",
            "LazyGradleLast", "LazyGradleCancel", "LazyGradleOutput", "LazyGradleFailures"}


def history(box, project):
    return json.loads(box.run("history", "--json", cwd=project).stdout)["runs"]


def test_run_fills_quickfix_and_diagnostics(box, nvim):
    project = box.project(broken=True)
    calc = str(project / CALC)
    r = run_spec(box, "run", project, file=calc)

    assert set(r.commands) == COMMANDS
    assert r.completion_cold == [] and r.completion_warm == ["compileJava", "compileTestJava"]

    assert "compileJava" in r.status_while_running
    assert r.fail_status == "gradle: 2 failed"
    assert [(q["file"], q["lnum"], q["col"], q["type"]) for q in r.fail_qf] == [(calc, 5, 24, "E"), (calc, 6, 16, "E")]
    assert "incompatible types" in r.fail_qf[0]["text"] and "cannot find symbol" in r.fail_qf[1]["text"]
    assert r.fail_qf_open is True and r.focus_stays_in_file is True
    assert [(d["file"], d["lnum"], d["col"], d["severity"]) for d in r.fail_diagnostics] == [(calc, 5, 24, 1), (calc, 6, 16, 1)]
    assert len(r.fail_errors) == 1 and "2 compile errors" in r.fail_errors[0]

    assert any("error: incompatible types" in line for line in r.output_lines)
    assert r.output_buftype == "nofile" and r.output_modifiable is False
    assert r.reloaded_qf == r.fail_qf

    assert r.ok_status == "gradle: ok"
    assert r.ok_qf == [] and r.ok_qf_open is False and r.ok_diagnostics == []
    assert r.last_status == "gradle: ok"
    assert sum("BUILD SUCCESSFUL" in m for m in r.infos) == 2
    assert [run["task"] for run in history(box, project)] == ["hello", "hello", "compileJava"]


def test_nearest_and_file_tests_with_real_junit(box, nvim):
    project = box.project()
    test_file = str(project / CALC_TEST)
    r = run_spec(box, "tests", project, file=test_file, failing_line=15, passing_line=10, main_file=str(project / CALC))

    (item,) = r.nearest_fail_qf
    assert (item["file"], item["lnum"], item["type"]) == (test_file, 15, "E")
    assert "expected: <5> but was: <4>" in item["text"]
    assert r.nearest_fail_status == "gradle: 1 failed"
    assert [(d["file"], d["lnum"]) for d in r.nearest_fail_diagnostics] == [(test_file, 15)]

    assert r.nearest_pass_status == "gradle: ok" and r.nearest_pass_qf == []
    assert len(r.file_qf) == 1 and r.file_status == "gradle: 1 failed"
    assert any("not a test source set" in m for m in r.non_test_messages)

    args = [run["args"] for run in reversed(history(box, project))]
    assert args == [["--tests", "com.example.CalcTest.addsWrong"],
                    ["--tests", "com.example.CalcTest.addsSmallNumbers"],
                    ["--tests", "com.example.CalcTest"]]


def test_task_picker(box, nvim):
    project = box.project()
    assert box.run("run", "hello", cwd=project).returncode == 0  # so the picker has a recent task
    r = run_spec(box, "picker", project, file=str(project / CALC), pick="compileJava")

    assert r.prompt == "Gradle task"
    assert "hello" in r.labels[0], "recent tasks come first"
    assert any(label.startswith("compileJava") or " compileJava" in label for label in r.labels)
    assert len(r.labels) > 20
    assert r.status == "gradle: ok"
    assert history(box, project)[0]["task"] == "compileJava"
    assert r.dismiss_running is False and r.dismiss_messages == []
    assert len(history(box, project)) == 2


def test_cancel_a_running_task(box, nvim):
    project = box.project()
    r = run_spec(box, "cancel", project, file=str(project / CALC), run_for_ms=5000)

    assert any("no Gradle run in progress" in m for m in r.cancel_idle_messages)
    assert "slow" in r.running_status
    assert any("already in progress" in m for m in r.second_run_messages)
    assert "cancelled" in r.cancelled_status
    assert any("slow cancelled" in m for m in r.warnings)
    assert r.qf == []
    (run,) = history(box, project)
    assert (run["task"], run["status"]) == ("slow", "cancelled")


def test_policy_confirmation_and_deny(box, nvim):
    project = box.project()
    (box.root / "policy.json").write_text(json.dumps({"deny": ["hello"]}))
    r = run_spec(box, "policy", project, file=str(project / CALC))

    assert r.get("declined_run_id") is None, "answering No must not run anything"
    assert r.accepted_status == "gradle: ok"
    assert len(r.asked) == 2 and all("publish" in question for question in r.asked)
    assert any("PUBLISHED-MARKER" in line for line in r.output)
    assert r.asked_after_last == 3, ":LazyGradleLast asks again"
    assert any("hello" in m and "den" in m.lower() for m in r.denied_messages)
    assert [run["task"] for run in history(box, project)] == ["publish"]


@pytest.mark.parametrize("force_termopen", [False, True], ids=["jobstart", "termopen"])
def test_float_lifecycle(box, nvim, force_termopen):
    project = box.project()
    r = run_spec(box, "float", project, file=str(project / CALC), force_termopen=force_termopen,
                 project_name="orders-service")
    if force_termopen and not r.termopen_exists:
        pytest.skip("this Neovim no longer has termopen()")

    assert r.open_floats == 1 and r.open_buftype == "terminal" and r.has_job
    assert r.float_size == {"width": 126, "height": 38}  # 90% of a 140x45 editor
    assert r.tui_shows_project
    assert r.hidden_floats == 0 and r.hidden_buf_alive and r.back_in_editor
    assert r.reopened_floats == 1 and r.reopened_same_buf and r.bufs_while_open == 1
    assert r.closed_floats == 0 and r.bufs_after_exit == 0
    assert r.second_start_floats == 1 and r.second_start_new_buf
    assert r.errors == []


def test_checkhealth_and_missing_executable(box, nvim):
    project = box.project()
    r = run_spec(box, "health", project, file=str(project / CALC))

    healthy = "\n".join(r.healthy)
    assert "ERROR" not in healthy and "WARNING" not in healthy
    for expected in ("OK Neovim 0.10+", f"OK executable: {box.lazygradle}", "OK version: lazygradle ",
                     "OK JSON CLI responds", f"OK project root: {project}"):
        assert expected in healthy
    assert "ERROR" in "\n".join(r.broken)
    assert len(r.missing_errors) == 2 and all("not found" in m for m in r.missing_errors)
    assert r.missing_floats == 0 and r.missing_status == "gradle: idle"


def test_commands_outside_a_gradle_project(box, nvim):
    outside = box.root / "notes"
    outside.mkdir()
    (outside / "todo.txt").write_text("buy milk\n")
    r = run_spec(box, "no_project", outside, file=str(outside / "todo.txt"))

    for command in ("LazyGradleRun build", "LazyGradleTasks", "LazyGradle", "LazyGradleTestFile"):
        assert r[command]["ok"], r[command]
        assert any("no Gradle project" in m for m in r[command]["messages"]), (command, r[command])
    assert any("nothing to re-run" in m for m in r["LazyGradleLast"]["messages"])
    assert any("no run in this session" in m for m in r["LazyGradleOutput"]["messages"])
    assert r.floats == 0 and r.running is False
