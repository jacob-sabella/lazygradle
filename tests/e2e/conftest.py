"""End-to-end suite: the real `lazygradle` executable, real Gradle, real Neovim, a real terminal.

Run it with `scripts/e2e.sh` (or `pytest -m e2e`). Add `--e2e-capture DIR` to also write
a screenshot for every `scene.shot(...)` and a video of every terminal scenario.

Requirements are checked per test: a JDK that can run the Gradle wrapper for everything,
`tmux` for terminal scenarios and `nvim` for the plugin. A missing tool skips the tests
that need it, unless LAZYGRADLE_E2E_STRICT=1 (set in CI), where it is a failure.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import List, Optional

import pytest

from .harness.nvim import nvim_env, nvim_path
from .harness.sandbox import Sandbox
from .harness.scene import Scene
from .harness.term import Terminal

E2E_DIR = Path(__file__).resolve().parent


def pytest_addoption(parser):
    group = parser.getgroup("lazygradle e2e")
    group.addoption("--e2e-capture", metavar="DIR", default=os.environ.get("LAZYGRADLE_E2E_CAPTURE"),
                    help="write screenshots and videos of the terminal scenarios to DIR")
    group.addoption("--e2e-formats", default=os.environ.get("LAZYGRADLE_E2E_FORMATS", "svg,png,gif"),
                    help="comma-separated capture formats: svg, png, gif, mp4 (default: svg,png,gif)")


def pytest_collection_modifyitems(config, items):
    for item in items:
        if E2E_DIR in Path(str(item.fspath)).parents:
            item.add_marker(pytest.mark.e2e)


def need(tool: str, found: object) -> None:
    """Skip the test when `tool` is missing, or fail when LAZYGRADLE_E2E_STRICT=1."""
    if found:
        return
    message = f"{tool} is required for this end-to-end test"
    if os.environ.get("LAZYGRADLE_E2E_STRICT") == "1":
        pytest.fail(message)
    pytest.skip(message)


@pytest.fixture
def capture_dir(request) -> Optional[Path]:
    value = request.config.getoption("--e2e-capture")
    return Path(value).expanduser().resolve() if value else None


@pytest.fixture
def box(tmp_path, capture_dir):
    """A sandbox with its own config, state and policy. Captures use a short path so it reads well on screen."""
    short = Path(tempfile.mkdtemp(prefix="lg-")) if capture_dir else None
    sandbox = Sandbox.create(short or tmp_path / "box")
    need("a JDK that can run the Gradle wrapper (17 to 23)", sandbox.env.get("JAVA_HOME") and _java_fits(sandbox))
    yield sandbox
    if short:
        shutil.rmtree(short, ignore_errors=True)


def _java_fits(sandbox: Sandbox) -> bool:
    from .harness.sandbox import WRAPPER_SOURCE, java_home_for, wrapper_version
    return java_home_for(wrapper_version(WRAPPER_SOURCE)) is not None


@pytest.fixture
def nvim(box):
    """Path of the Neovim executable; skips without one."""
    need("nvim", nvim_path())
    return nvim_path()


@pytest.fixture
def studio(box, request, capture_dir):
    """Opens terminal scenes: `studio(command, cwd, title=...)` returns a Scene."""
    need("tmux", shutil.which("tmux"))
    scenes: List[Scene] = []
    formats = [f.strip() for f in request.config.getoption("--e2e-formats").split(",") if f.strip()]
    scenario = request.node.name.removeprefix("test_").replace("_", "-")

    def open_scene(command, cwd, *, title: str = "", cols: int = 120, rows: int = 34, env=None) -> Scene:
        terminal = Terminal(box.root, env or nvim_env(box), cols, rows, name=f"t{len(scenes)}")
        terminal.start(command, cwd)
        name = scenario if not scenes else f"{scenario}-{len(scenes) + 1}"
        scene = Scene(name, terminal, title, capture_dir, formats)
        scenes.append(scene)
        return scene

    yield open_scene
    written: List[Path] = []
    for scene in scenes:
        written += scene.finish()
        if scene.recorder and scene.recorder.skipped:
            request.node.add_report_section("teardown", "captures skipped", "\n".join(scene.recorder.skipped))
    if written:
        request.node.add_report_section("teardown", "captures", "\n".join(str(p) for p in written))
