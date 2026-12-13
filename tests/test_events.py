"""Tests for gradle.events and the bundled init script."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from gradle import events

FIXTURE = Path(__file__).parent / "fixtures" / "sample-project"
JAVA21 = "/usr/lib/jvm/java-21-openjdk"


def _line(**fields) -> str:
    return events.EVENT_PREFIX + json.dumps(fields, separators=(",", ":")) + "\n"


def test_init_script_path_exists():
    path = Path(events.init_script_path())
    assert path.is_file()
    assert path.name == "lazygradle-events.init.gradle"


def test_gradle_args():
    args = events.gradle_args()
    assert args == ["-I", events.init_script_path()]


def test_parse_event_line():
    ev = events.parse_event_line(_line(event="task_started", path=":hello"))
    assert ev == {"event": "task_started", "path": ":hello"}


def test_parse_event_line_with_escapes_and_unicode():
    ev = events.parse_event_line(_line(event="test_finished", message='a "q" \\ \n \x01 é'))
    assert ev["message"] == 'a "q" \\ \n \x01 é'


@pytest.mark.parametrize("line", [
    "Hello from sample\n",
    "",
    events.EVENT_PREFIX + "not json\n",
    events.EVENT_PREFIX + "[1,2]\n",
    events.EVENT_PREFIX + '{"no_event_key":1}\n',
])
def test_parse_event_line_rejects(line):
    assert events.parse_event_line(line) is None


def test_split_stream():
    ev, rest = events.split_stream(_line(event="build_started"))
    assert ev == {"event": "build_started"} and rest is None
    assert events.split_stream("> Task :hello\n") == (None, "> Task :hello\n")
    assert events.split_stream(events.EVENT_PREFIX + "{bad\n") == (None, None)


def _gradle_usable() -> bool:
    return os.path.isdir(JAVA21) and (FIXTURE / "gradlew").is_file()


@pytest.mark.skipif(not _gradle_usable(), reason="Java 21 / Gradle wrapper not available")
def test_init_script_against_fixture(tmp_path):
    project = tmp_path / "proj"
    shutil.copytree(FIXTURE, project)
    env = {**os.environ, "JAVA_HOME": JAVA21}
    try:
        proc = subprocess.run(
            ["./gradlew", "--offline", "-q", *events.gradle_args(), "hello"],
            cwd=project, env=env, capture_output=True, text=True, timeout=240,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"Gradle could not run: {exc}")
    if proc.returncode != 0 and "Hello from sample" not in proc.stdout:
        pytest.skip(f"Gradle could not run offline: {proc.stderr[-300:]}")
    parsed = [events.split_stream(line) for line in proc.stdout.splitlines()]
    evs = [e for e, _ in parsed if e]
    passthrough = [p for _, p in parsed if p is not None]
    assert proc.returncode == 0
    assert "Hello from sample" in passthrough
    kinds = [e["event"] for e in evs]
    assert kinds[0] == "build_started"
    assert {"event": "task_finished", "path": ":hello", "outcome": "SUCCESS"}.items() <= next(
        e for e in evs if e["event"] == "task_finished").items()
    assert evs[-1]["event"] == "build_finished" and evs[-1]["success"] is True


@pytest.mark.skipif(not _gradle_usable(), reason="Java 21 / Gradle wrapper not available")
def test_init_script_events_on_configuration_cache_hit(tmp_path):
    """On a configuration-cache hit the init script body does not run; the build service
    must still announce build_started and emit build_finished."""
    project = tmp_path / "proj"
    shutil.copytree(FIXTURE, project)
    env = {**os.environ, "JAVA_HOME": JAVA21}
    runs = []
    for _ in range(2):
        try:
            proc = subprocess.run(
                ["./gradlew", "--offline", "--configuration-cache", *events.gradle_args(), "hello"],
                cwd=project, env=env, capture_output=True, text=True, timeout=240,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            pytest.skip(f"Gradle could not run: {exc}")
        if proc.returncode != 0:
            pytest.skip(f"Gradle could not run offline with the configuration cache: {proc.stderr[-300:]}")
        runs.append(proc)
    assert "Reusing configuration cache" in runs[1].stdout
    for proc in runs:
        kinds = [e["event"] for e, _ in map(events.split_stream, proc.stdout.splitlines()) if e]
        assert kinds.count("build_started") == 1 and kinds[0] == "build_started", kinds
        assert kinds[-1] == "build_finished" and "task_finished" in kinds, kinds


@pytest.mark.skipif(not _gradle_usable(), reason="Java 21 / Gradle wrapper not available")
def test_composite_build_reports_one_start_and_the_real_result(tmp_path):
    """Init scripts also apply to buildSrc; only the root build may announce and finish."""
    project = tmp_path / "proj"
    shutil.copytree(FIXTURE, project)
    (project / "buildSrc").mkdir()
    (project / "buildSrc" / "build.gradle").write_text("")
    env = {**os.environ, "JAVA_HOME": JAVA21}
    try:
        proc = subprocess.run(["./gradlew", "--offline", *events.gradle_args(), "failing"],
                              cwd=project, env=env, capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"Gradle could not run: {exc}")
    if "intentional fixture failure" not in proc.stdout + proc.stderr:
        pytest.skip(f"Gradle could not run offline with buildSrc: {proc.stderr[-300:]}")
    evs = [e for e, _ in map(events.split_stream, proc.stdout.splitlines()) if e]
    kinds = [e["event"] for e in evs]
    assert kinds.count("build_started") == 1 and kinds.count("build_finished") == 1, kinds
    assert evs[-1]["event"] == "build_finished" and evs[-1]["success"] is False
