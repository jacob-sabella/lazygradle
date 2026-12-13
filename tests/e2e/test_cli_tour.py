"""Every headless subcommand, through the installed launcher, against a real Gradle project."""

from __future__ import annotations

import json
import time


def cli(box, project, *argv, expect=0):
    proc = box.run(*argv, cwd=project)
    assert proc.returncode == expect, f"lazygradle {' '.join(argv)} exited {proc.returncode}\n{proc.stdout}\n{proc.stderr}"
    return proc


def cli_json(box, project, *argv, expect=0):
    # --json goes right after the subcommand so it never lands behind a "--".
    return json.loads(cli(box, project, argv[0], "--json", *argv[1:], expect=expect).stdout)


def test_read_only_commands(box):
    project = box.project()
    assert cli(box, project, "--version").stdout.startswith("lazygradle ")

    tasks = cli_json(box, project, "tasks")
    names = {t["name"] for t in tasks["tasks"]}
    assert {"hello", "slow", "publish", "test", "compileJava"} <= names
    assert tasks["project_dir"] == str(project)
    filtered = cli_json(box, project, "tasks", "--filter", "compile")
    assert {t["name"] for t in filtered["tasks"]} == {"compileJava", "compileTestJava"}

    described = cli_json(box, project, "describe")
    assert described["root_project"] == "orders-service"
    assert described["wrapper"]["version"] == "8.10"
    assert described["gradlew"]["executable"] is True
    assert described["modules"][0]["path"] == ":"

    assert cli_json(box, project, "saved")["saved"] == []
    assert cli_json(box, project, "history")["runs"] == []
    # Listing tasks registered the project, so it is now known.
    assert str(project) in json.dumps(cli_json(box, project, "projects"))


def test_run_success_failure_and_history(box):
    project = box.project(broken=True)

    ok = cli_json(box, project, "run", "hello")
    assert ok["status"] == "success" and ok["exit_code"] == 0
    assert "Hello from orders-service" in ok["output_tail"]

    failed = cli_json(box, project, "run", "compileJava", expect=1)
    assert failed["status"] == "failed"
    errors = failed["failures"]["compile_errors"]
    calc = str(project / "src/main/java/com/example/Calc.java")
    assert [(e["file"], e["line"], e["column"]) for e in errors] == [(calc, 5, 24), (calc, 6, 16)]
    assert failed["failures"]["failed_tasks"] == [":compileJava"]

    runs = cli_json(box, project, "history")["runs"]
    assert [r["task"] for r in runs] == ["compileJava", "hello"]
    assert cli_json(box, project, "failures")["failures"]["compile_errors"] == errors
    assert cli_json(box, project, "failures", ok["run_id"])["failures"]["success"] is True
    assert cli_json(box, project, "status", failed["run_id"])["status"] == "failed"
    assert any("error:" in line for line in cli_json(box, project, "output", failed["run_id"])["lines"])
    assert len(cli_json(box, project, "output", failed["run_id"], "--tail", "3")["lines"]) == 3


def test_output_modes(box):
    project = box.project(broken=True)
    quiet = cli(box, project, "run", "hello", "--quiet").stdout.strip()
    assert quiet.startswith("BUILD SUCCESSFUL") and "\n" not in quiet
    assert len(cli(box, project, "run", "hello", "--tail", "2").stdout.strip().splitlines()) == 2
    errors_only = cli(box, project, "run", "compileJava", "--errors-only", expect=1).stdout
    assert "Calc.java:5" in errors_only and "BUILD FAILED" not in errors_only.replace("BUILD FAILED in", "")

    lines = [json.loads(line) for line in cli(box, project, "run", "hello", "--events").stdout.splitlines()]
    kinds = [line["event"] for line in lines]
    assert kinds[0] == "run_started" and kinds[-1] == "result"
    assert {"build_started", "task_finished", "build_finished"} <= set(kinds)
    assert lines[-1]["status"] == "success"


def test_real_junit_through_test_command(box):
    project = box.project()
    test_file = str(project / "src/test/java/com/example/CalcTest.java")

    whole = cli_json(box, project, "test", "--file", test_file, expect=1)
    (failure,) = whole["failures"]["test_failures"]
    assert failure["class"] == "com.example.CalcTest" and failure["method"].startswith("addsWrong")
    assert (failure["file"], failure["line"]) == (test_file, 15)
    assert "expected: <5> but was: <4>" in failure["message"]
    assert whole["failures"]["tests"] == {"total": 2, "failed": 1, "skipped": 0}

    passing = cli_json(box, project, "test", "--file", test_file, "--line", "10")
    assert passing["args"] == ["--tests", "com.example.CalcTest.addsSmallNumbers"]
    assert passing["failures"]["tests"] == {"total": 1, "failed": 0, "skipped": 0}

    by_name = cli_json(box, project, "test", "--file", test_file, "--method", "addsWrong", expect=1)
    assert len(by_name["failures"]["test_failures"]) == 1

    not_a_test = cli_json(box, project, "test", "--file", str(project / "src/main/java/com/example/Calc.java"), expect=2)
    assert "not a test source set" in not_a_test["error"] and "run_id" not in not_a_test


def test_policy_and_dry_run(box):
    project = box.project()
    dry = cli_json(box, project, "run", "hello", "--dry-run")
    assert dry["command"][:2] == ["./gradlew", "hello"] and dry["would_run"] is True
    assert cli_json(box, project, "history")["runs"] == []

    asked = cli_json(box, project, "run", "publish", expect=4)
    assert asked["status"] == "confirmation_required" and asked["run_id"] is None
    # Gradle would expand "pub" to publish, and extra task names ride along after "--".
    assert cli_json(box, project, "run", "pub", expect=4)["policy"]["action"] == "confirm"
    assert cli_json(box, project, "run", "hello", "--", "publish", expect=4)["policy"]["action"] == "confirm"
    confirmed = cli_json(box, project, "run", "publish", "--yes")
    assert "PUBLISHED-MARKER" in confirmed["output_tail"]

    (box.root / "policy.json").write_text(json.dumps({"deny": ["publish"]}))
    assert cli_json(box, project, "run", "publish", "--yes", expect=3)["policy"]["action"] == "deny"
    assert cli_json(box, project, "run", "hello", "--", "--init-script", "/tmp/x.gradle", expect=3)


def test_background_run_status_output_cancel(box):
    project = box.project()
    started = cli_json(box, project, "run", "slow", "--background")
    run_id = started["run_id"]
    assert started["status"] == "running"

    deadline = time.monotonic() + 60
    lines = []
    while time.monotonic() < deadline and not any(line.startswith("tick") for line in lines):
        time.sleep(0.3)
        lines = cli_json(box, project, "output", run_id, "--tail", "5")["lines"]
    assert any(line.startswith("tick") for line in lines), lines
    assert cli_json(box, project, "status", run_id)["status"] == "running"

    assert cli_json(box, project, "cancel", run_id)["cancelled"] is True
    final = cli_json(box, project, "status", run_id)
    assert final["status"] == "cancelled" and final["finished_at"]
    # The Gradle task really stopped: no more ticks arrive.
    count = len(cli_json(box, project, "output", run_id)["lines"])
    time.sleep(1.5)
    assert len(cli_json(box, project, "output", run_id)["lines"]) == count
