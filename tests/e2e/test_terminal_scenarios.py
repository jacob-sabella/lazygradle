"""Scenarios in a real terminal: the TUI, Neovim with the plugin, and the CLI in a shell.

These are the suite's eyes: they read the screen the way a person would, and with
`--e2e-capture DIR` each `scene.shot()` becomes a screenshot and each scenario a video.
"""

from __future__ import annotations

import json
import re

from .harness.nvim import nvim_command

CALC = "src/main/java/com/example/Calc.java"
CALC_TEST = "src/test/java/com/example/CalcTest.java"


def history(box, project):
    return json.loads(box.run("history", "--json", cwd=project).stdout)["runs"]


def ex(scene, command: str) -> None:
    """Type an Ex command the way a user would."""
    scene.press("Escape")
    scene.type(":" + command, delay=0.03 if scene.recorder else 0)
    scene.press("Enter")


def test_tui_find_run_review(box, studio):
    project = box.project()
    scene = studio([box.lazygradle, "--project", str(project)], project, title="lazygradle", rows=42)

    scene.wait_for("compileJava", 90)
    screen = scene.shot("task-list")
    assert "orders-service" in screen and "Available Tasks" in screen and "Loaded" in screen

    scene.press("/")
    scene.type("hello", delay=0.06)
    scene.press("Enter")
    screen = scene.shot("search")
    assert "hello" in screen and "compileJava" not in screen

    scene.press("r")
    scene.wait_for("Hello from orders-service", 90)
    screen = scene.shot("task-output")
    assert "Task Output" in screen and "hello" in screen and "Task History" in screen

    scene.press("1")
    scene.wait_for("Recently Ran Tasks", 15)
    assert "hello" in scene.shot("recent-tasks").split("Recently Ran Tasks", 1)[1]

    scene.press("C-q")
    scene.wait_for(lambda _: scene.exited, 20, what="the TUI to exit")
    (run,) = history(box, project)
    assert (run["task"], run["status"]) == ("hello", "success"), "a run from the TUI is in the shared history"


def test_nvim_run_to_quickfix(box, nvim, studio):
    project = box.project(broken=True)
    scene = studio(nvim_command(CALC), project, title="nvim")
    scene.wait_for("String sum = a + b;", 30)

    ex(scene, "LazyGradleRun compileJava")
    scene.wait_for("gradle: 2 failed", 120)
    screen = scene.shot("quickfix")
    assert screen.count("Calc.java|") == 2, "both errors are listed in the quickfix window"
    assert "|5 col 24" in screen and "|6 col 16" in screen
    assert "incompatible types" in screen and "cannot find symbol" in screen
    assert scene.cursor()[1] < 8, "the cursor stays in the source window"

    ex(scene, "cnext")
    scene.wait_for(re.compile(r"6:16\s*$", re.M), 10)
    scene.shot("jumped-to-second-error")


def test_nvim_float_to_open_location(box, nvim, studio):
    """:LazyGradle opens the TUI in a float; `o` on a failed run opens the error in the editor behind it."""
    project = box.project(broken=True)
    (project / "README.md").write_text("# orders-service\n\nRun `:LazyGradle` to open the task runner.\n")
    scene = studio(nvim_command("README.md"), project, title="nvim")
    scene.wait_for("orders-service", 30)

    ex(scene, "LazyGradle")
    scene.wait_for("compileJava", 90)
    screen = scene.shot("float")
    assert "Available Tasks" in screen and "╭" in screen and "# orders-service" in screen

    scene.press("/")
    scene.type("compileJ", delay=0.06)
    scene.press("Enter")
    scene.settle()
    scene.press("r")
    scene.wait_for("2 errors", 120)
    screen = scene.shot("failed-run")
    assert "FAILED" in screen and "o Open in editor" in screen

    scene.press("o")
    scene.wait_for("Open location", 15)
    screen = scene.shot("pick-location")
    assert "Calc.java:5" in screen and "Calc.java:6" in screen

    scene.press("Down")
    scene.press("Enter")
    scene.wait_for(lambda s: "return total;" in s and "Task History" not in s, 20, what="Calc.java in the editor")
    screen = scene.shot("opened-in-editor")
    assert re.search(r"Calc\.java.*6:16\s*$", screen, re.M), "the editor is on line 6, column 16"
    assert "╭" not in screen, "the float is hidden"

    # The TUI is still running behind the editor: toggling brings the same session back.
    ex(scene, "LazyGradle")
    scene.wait_for("Task History", 15)
    screen = scene.shot("float-again")
    assert "compileJava" in screen and "Traceback" not in screen and "Error" not in screen


def test_nvim_red_green_test_loop(box, nvim, studio):
    project = box.project()
    scene = studio(nvim_command(CALC_TEST), project, title="nvim")
    scene.wait_for("void addsWrong()", 30)

    ex(scene, "15")
    ex(scene, "LazyGradleTestNearest")
    scene.wait_for("gradle: 1 failed", 180)
    screen = scene.shot("failing-test")
    assert "CalcTest.java|15" in screen and "expected: <5> but was: <4>" in screen

    ex(scene, "s/assertEquals(5/assertEquals(4/ | write")
    ex(scene, "LazyGradleLast")
    scene.wait_for("gradle: ok", 180)
    screen = scene.shot("passing-test")
    assert "CalcTest.java|15" not in screen, "the quickfix window closes once the test passes"
    assert "assertEquals(4, new Calc().add(2, 2), \"two plus two\")" in screen


def test_nvim_task_picker(box, nvim, studio):
    project = box.project()
    assert box.run("run", "hello", cwd=project).returncode == 0
    scene = studio(nvim_command(CALC), project, title="nvim", rows=44)
    scene.wait_for("public class Calc", 30)

    ex(scene, "LazyGradleTasks")
    scene.wait_for("Type number and <Enter>", 90)
    screen = scene.shot("picker")
    assert "Gradle task" in screen or "hello" in screen
    number = re.search(r"^\s*(\d+): .*\bcompileJava\b", screen, re.M)
    assert number, f"compileJava is offered:\n{screen}"

    scene.type(number.group(1), delay=0.05)
    scene.press("Enter")
    scene.press("Enter")  # dismiss the hit-enter prompt left by the built-in picker
    scene.wait_for("gradle: ok", 120)
    scene.shot("picked-task-ran")
    assert history(box, project)[0]["task"] == "compileJava"


def test_cli_in_a_shell(box, studio):
    project = box.project(broken=True)
    env = dict(box.env, PS1="$ ", HISTFILE="/dev/null")
    scene = studio(["bash", "--norc", "--noprofile"], project, title="lazygradle CLI", env=env, cols=110, rows=30)
    scene.wait_for("$", 10)

    def run(command: str, done) -> str:
        scene.type(command, delay=0.02 if scene.recorder else 0)
        scene.press("Enter")
        return scene.wait_for(done, 120)

    run("lazygradle tasks --filter compile", "compileTestJava")
    scene.shot("tasks")

    screen = run("lazygradle run compileJava --errors-only; echo exit=$?", "exit=1")
    unwrapped = screen.replace("\n", "")  # long temp paths wrap in the terminal
    assert "Calc.java:5:24: error" in unwrapped and "Calc.java:6:16: error" in unwrapped
    scene.shot("errors-only")

    run("clear; lazygradle run hello --quiet", "BUILD SUCCESSFUL")
    # On a terminal the policy asks; answering no exits 4 and runs nothing.
    run("lazygradle run publish; echo exit=$?", "[y/N]")
    scene.shot("policy-prompt")
    scene.type("n")
    scene.press("Enter")
    screen = scene.wait_for("exit=4", 30)
    assert "requires confirmation" in screen and "PUBLISHED-MARKER" not in screen

    run("clear; lazygradle history", re.compile(r"compileJava[^\n]*\n(?:[^\n]*\n)*\$\s*$"))
    screen = scene.shot("history")
    assert "hello" in screen and "compileJava" in screen and "failed" in screen
