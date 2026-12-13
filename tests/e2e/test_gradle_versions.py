"""The run pipeline and the events init script on each Gradle line we claim to support.

A version runs when its distribution is already in ~/.gradle (or LAZYGRADLE_E2E_ONLINE=1
allows the wrapper to download it) and a JDK that can run it is installed.
"""

from __future__ import annotations

import json

import pytest

from .conftest import need
from .harness.sandbox import distribution_cached, java_home_for, online_allowed

VERSIONS = ["7.6.4", "8.5", "8.10", "8.13", "9.0.0", "9.8.1"]


@pytest.mark.parametrize("version", VERSIONS)
def test_events_and_failures_on_gradle(box, version):
    java = java_home_for(version)
    need(f"a JDK that can run Gradle {version}", java)
    need(f"the Gradle {version} distribution (cached, or LAZYGRADLE_E2E_ONLINE=1)", distribution_cached(version) or online_allowed())
    box.env["JAVA_HOME"] = str(java)
    project = box.project(f"gradle-{version}", broken=True, gradle=version)

    proc = box.run("run", "hello", "--events", cwd=project, timeout=900)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    events = [json.loads(line) for line in proc.stdout.splitlines()]
    kinds = [e["event"] for e in events]
    assert kinds.count("build_started") == 1 and kinds.count("build_finished") == 1, kinds
    finished = next(e for e in events if e["event"] == "task_finished")
    assert (finished["path"], finished["outcome"]) == (":hello", "SUCCESS")
    assert next(e for e in events if e["event"] == "build_finished")["success"] is True
    assert not any("##LAZYGRADLE##" in line for line in events[-1]["output_tail"])

    failed = box.run("run", "compileJava", "--events", cwd=project, timeout=900)
    assert failed.returncode == 1
    events = [json.loads(line) for line in failed.stdout.splitlines()]
    outcomes = {e["path"]: e["outcome"] for e in events if e["event"] == "task_finished"}
    assert outcomes.get(":compileJava") == "FAILED", outcomes
    assert next(e for e in events if e["event"] == "build_finished")["success"] is False
    errors = events[-1]["failures"]["compile_errors"]
    assert [e["line"] for e in errors] == [5, 6]
