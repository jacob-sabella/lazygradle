"""Bugs a code review found in the first version, replayed against real Gradle and Neovim."""

from __future__ import annotations

import json
import os

import pytest

from tests.e2e.conftest import need
from tests.e2e.harness.nvim import nvim_path, run_spec
from tests.e2e.test_cli_tour import cli, cli_json

pytestmark = pytest.mark.e2e

NESTED_TEST = """package com.example;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Nested;
import org.junit.jupiter.api.Test;

class NestedTest {
    @Test void outer() { assertEquals(2, helper()); }

    private int helper() {
        return new Calc().add(1, 1);
    }

    @Nested
    class Inner {
        @Test
        void works() {
            assertEquals(4, new Calc().add(2, 2));
        }
    }
}
"""


def fake_wrapper(project, body: str) -> None:
    """Replace gradlew with a script that lists no tasks and otherwise runs `body`."""
    gradlew = project / "gradlew"
    gradlew.write_text('#!/bin/sh\nif [ "$1" = tasks ]; then exit 0; fi\n' + body)
    gradlew.chmod(0o755)


def test_dry_run_leaves_no_trace(box):
    project = box.project()
    dry = cli_json(box, project, "run", "hello", "--dry-run")
    assert dry["would_run"] is True
    assert str(project) not in json.dumps(cli_json(box, project, "projects"))
    assert not (project / ".gradle").exists(), "a dry run must not start Gradle"


def test_nested_test_class_and_helper_lines(box):
    project = box.project()
    path = project / "src/test/java/com/example/NestedTest.java"
    path.write_text(NESTED_TEST)

    inner = cli_json(box, project, "test", "--file", str(path), "--line", "19")
    assert inner["args"] == ["--tests", "com.example.NestedTest$Inner.works"]
    assert inner["failures"]["tests"] == {"total": 1, "failed": 0, "skipped": 0}

    # Line 12 is inside helper(), which follows a one-line @Test: run the class, not "helper".
    helper = cli_json(box, project, "test", "--file", str(path), "--line", "12", "--dry-run")
    assert helper["command"][1:4] == [":test", "--tests", "com.example.NestedTest"]


def test_buildsrc_is_part_of_the_outer_project(box):
    project = box.project(broken=True)
    (project / "buildSrc").mkdir()
    (project / "buildSrc" / "build.gradle").write_text("")
    (project / "buildSrc" / "settings.gradle").write_text("")

    # From inside buildSrc, the project is still the one with the wrapper.
    assert cli_json(box, project / "buildSrc", "describe")["project_dir"] == str(project)

    proc = cli(box, project, "run", "compileJava", "--events", expect=1)
    events = [json.loads(line) for line in proc.stdout.splitlines() if line.startswith("{")]
    kinds = [e["event"] for e in events]
    assert kinds.count("build_started") == 1 and kinds.count("build_finished") == 1, kinds
    finished = next(e for e in events if e["event"] == "build_finished")
    assert finished["success"] is False
    assert kinds.index("build_finished") > max(i for i, k in enumerate(kinds) if k == "task_finished")


def test_unreadable_policy_file_stops_every_run(box):
    project = box.project()
    (box.root / "policy.json").write_text('{"deny": ["publish"]')  # truncated by a bad edit
    refused = cli_json(box, project, "run", "hello", expect=3)
    assert refused["status"] == "denied" and "policy cannot be read" in refused["policy"]["reason"]
    assert cli_json(box, project, "history")["runs"] == []


def test_symlinked_checkout_is_one_project(box):
    project = box.project()
    link = box.root / "work" / "link-to-orders"
    link.symlink_to(project, target_is_directory=True)

    ran = cli_json(box, project, "run", "hello", "--project", str(link))
    assert ran["project_dir"] == str(project)
    assert [r["run_id"] for r in cli_json(box, project, "history")["runs"]] == [ran["run_id"]]
    assert [r["run_id"] for r in cli_json(box, link, "history")["runs"]] == [ran["run_id"]]
    listed = json.dumps(cli_json(box, project, "projects"))
    assert listed.count(str(project)) >= 1 and str(link) not in listed


@pytest.mark.parametrize("code", [3, 4])
def test_gradle_exit_code_is_not_a_policy_code(box, code):
    project = box.project()
    fake_wrapper(project, f"echo wrapper died >&2\nexit {code}\n")
    failed = cli_json(box, project, "run", "build", "--yes", expect=1)
    assert failed["status"] == "failed" and failed["exit_code"] == code
    assert failed["failures"]["success"] is False
    assert failed["failures"]["summary"].startswith("BUILD FAILED")
    quiet = cli(box, project, "run", "build", "--yes", "--quiet", expect=1)
    assert "BUILD SUCCESSFUL" not in quiet.stdout


def test_neovim_reports_exit_4_as_a_failed_build(box):
    need("Neovim", nvim_path())
    project = box.project()
    fake_wrapper(project, "echo wrapper died >&2\nexit 4\n")
    (box.root / "policy.json").write_text(json.dumps({"allow": ["build"]}))
    r = run_spec(box, "gradle_exit", project, file=str(project / "src/main/java/com/example/Calc.java"))
    assert r.asked == 0, "a failed build must not open the policy confirmation"
    assert r.status == "gradle: failed"
    assert os.path.isdir(box.state_dir)


def test_state_is_private(box):
    project = box.project()
    ran = cli_json(box, project, "run", "hello")
    log = ran["log_path"]
    assert os.stat(log).st_mode & 0o077 == 0, "build output can hold secrets"
    assert os.stat(log[:-len(".log")] + ".json").st_mode & 0o077 == 0
