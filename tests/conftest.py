"""Shared fixtures for the lazygradle test suite.

Two fixtures matter:

- `sample_project`: absolute path to `tests/fixtures/sample-project/`, a real
  Gradle project with a real `gradlew` wrapper. Tests interact with it the
  same way an end user would — running real `./gradlew` invocations against
  real tasks (`hello`, `slow`, `failing`, `withParams`).

- `gm`: a `GradleManager` whose config dir has been redirected to a tmp
  path. Tests can persist projects, themes, recent tasks, etc. without
  touching the user's real `~/.config/lazygradle/`.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from gradle.gradle_manager import GradleManager  # noqa: E402


SAMPLE_PROJECT_DIR = REPO_ROOT / "tests" / "fixtures" / "sample-project"


def _use_a_jdk_gradle_can_run() -> None:
    """The fixture's Gradle wrapper cannot run on very new JDKs. When the default Java is
    too new (or missing) and a suitable JDK is installed, point JAVA_HOME at it."""
    from tests.e2e.harness.sandbox import java_home_for, java_major, java_range, wrapper_version

    version = wrapper_version(SAMPLE_PROJECT_DIR)
    low, high = java_range(version)
    current = os.environ.get("JAVA_HOME")
    if current and low <= (java_major(Path(current)) or 0) <= high:
        return
    if not current:
        java = shutil.which("java")
        default_home = Path(java).resolve().parents[1] if java else None
        if default_home and low <= (java_major(default_home) or 0) <= high:
            return
    home = java_home_for(version)
    if home:
        os.environ["JAVA_HOME"] = str(home)


_use_a_jdk_gradle_can_run()


@pytest.fixture(autouse=True)
def isolated_run_state(tmp_path, monkeypatch):
    """Keep run records (gradle.run_store) out of the user's real state dir."""
    state = tmp_path / "run-state"
    monkeypatch.setenv("LAZYGRADLE_STATE_DIR", str(state))
    return state


@pytest.fixture
def sample_project() -> Path:
    if not (SAMPLE_PROJECT_DIR / "gradlew").exists():
        pytest.fail(f"fixture project missing gradlew: {SAMPLE_PROJECT_DIR}")
    return SAMPLE_PROJECT_DIR


@pytest.fixture
def gm(tmp_path, monkeypatch):
    """GradleManager with config redirected to a tmp dir."""
    cfg_dir = tmp_path / "lazygradle"
    monkeypatch.setattr(GradleManager, "CONFIG_DIR", cfg_dir, raising=True)
    monkeypatch.setattr(
        GradleManager, "CONFIG_FILE", cfg_dir / "gradle_cache.json", raising=True
    )
    return GradleManager()


@pytest.fixture
def gm_with_sample(gm, sample_project):
    """GradleManager pre-loaded with the fixture project + its tasks cached."""
    gm.add_project(str(sample_project))
    gm.update_project_tasks(str(sample_project))
    return gm
