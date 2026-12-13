"""Tests for gradle.failure_parser (pure parsing, no Gradle invocation)."""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

import pytest

from gradle import failure_parser
from gradle.failure_parser import collect_failures, parse_output, strip_ansi

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "failure_parser"

EXPECTED_KEYS = {
    "success", "failed_tasks", "what_went_wrong", "compile_errors", "test_failures",
    "tests", "build_time", "summary", "truncated",
}


def _read(name: str) -> str:
    return (FIXTURES / name).read_text()


def _make_project(tmp_path: Path) -> Path:
    """Build a fake multi-module project with JUnit XML reports and test sources."""
    project = tmp_path / "demo"
    app_results = project / "app" / "build" / "test-results" / "test"
    lib_results = project / "lib" / "build" / "test-results" / "test"
    app_results.mkdir(parents=True)
    lib_results.mkdir(parents=True)
    shutil.copy(FIXTURES / "xml" / "TEST-com.example.CalculatorTest.xml", app_results)
    shutil.copy(FIXTURES / "xml" / "TEST-com.example.lib.ParserSpecTest.xml", lib_results)
    shutil.copy(FIXTURES / "xml" / "malformed.xml", app_results)

    java_test = project / "app" / "src" / "test" / "java" / "com" / "example" / "CalculatorTest.java"
    java_test.parent.mkdir(parents=True)
    java_test.write_text("package com.example;\nclass CalculatorTest {}\n")
    # A same-named file in another package must not be picked.
    decoy = project / "app" / "src" / "test" / "java" / "org" / "other" / "CalculatorTest.java"
    decoy.parent.mkdir(parents=True)
    decoy.write_text("package org.other;\n")
    kt_test = project / "lib" / "src" / "test" / "kotlin" / "com" / "example" / "lib" / "ParserSpecTest.kt"
    kt_test.parent.mkdir(parents=True)
    kt_test.write_text("package com.example.lib\n")
    return project


# ---------------------------------------------------------------- console formats


def test_javac_errors_with_columns_and_details():
    result = parse_output(_read("javac_failure.txt"))
    assert result["success"] is False
    assert result["failed_tasks"] == [":app:compileJava"]
    assert result["build_time"] == "2s"
    errors = result["compile_errors"]
    assert [(e["line"], e["column"], e["severity"]) for e in errors] == [
        (12, 9, "error"), (12, 31, "error"), (7, 16, "warning"), (20, 18, "error"),
    ]
    first = errors[0]
    assert first["file"] == "/home/dev/demo/app/src/main/java/com/example/App.java"
    assert first["tool"] == "javac"
    assert first["message"].startswith("cannot find symbol")
    assert "symbol:   class Greeter" in first["message"]
    assert errors[2]["message"].startswith("[deprecation]")
    assert result["what_went_wrong"].startswith("Execution failed for task ':app:compileJava'.")
    assert "* Try" not in result["what_went_wrong"]
    assert result["summary"] == "BUILD FAILED in 2s: 3 compile errors; 1 warning; failed: :app:compileJava"


def test_kotlin_k2_errors_decode_file_uri_and_dedupe():
    result = parse_output(_read("kotlin_k2_failure.txt"))
    errors = result["compile_errors"]
    assert len(errors) == 3  # the repeated 'greet' error is deduplicated
    assert errors[0] == {
        "file": "/home/dev/demo/app/src/main/kotlin/com/example/Main.kt",
        "line": 3, "column": 5, "severity": "warning",
        "message": "Variable 'unused' is never used", "tool": "kotlinc",
    }
    assert errors[1]["message"] == "Unresolved reference 'greet'."
    assert errors[2]["file"].endswith("/com/example/My Service.kt")
    assert result["failed_tasks"] == [":app:compileKotlin"]
    assert "GradleKotlinCompilerWorkAction" in result["what_went_wrong"]


def test_kotlin_k1_errors():
    result = parse_output(_read("kotlin_k1_failure.txt"))
    errors = result["compile_errors"]
    assert [(e["severity"], e["line"], e["column"]) for e in errors] == [
        ("warning", 14, 9), ("error", 27, 20), ("error", 3, 1),
    ]
    assert errors[1]["file"] == "/home/dev/demo/lib/src/main/kotlin/com/example/lib/Parser.kt"
    assert errors[1]["message"] == "Type mismatch: inferred type is String? but String was expected"
    assert result["what_went_wrong"] == (
        "Execution failed for task ':lib:compileKotlin'.\n> Compilation error. See log for more details"
    )


def test_groovyc_errors_both_location_styles():
    result = parse_output(_read("groovyc_failure.txt"))
    errors = result["compile_errors"]
    assert len(errors) == 2
    assert errors[0]["tool"] == "groovyc"
    assert (errors[0]["line"], errors[0]["column"]) == (5, 9)
    assert errors[0]["message"] == "unable to resolve class Missing"
    assert (errors[1]["line"], errors[1]["column"]) == (11, 22)
    assert errors[1]["message"] == "Unexpected input: '{'"


def test_other_tool_format():
    text = "[Error] /home/dev/demo/app/src/main/scala/Foo.scala:4:7: error: not found: value bar\n"
    errors = parse_output(text)["compile_errors"]
    assert errors == [{
        "file": "/home/dev/demo/app/src/main/scala/Foo.scala", "line": 4, "column": 7,
        "severity": "error", "message": "not found: value bar", "tool": "other",
    }]


def test_console_test_failures_and_multiple_what_went_wrong_blocks():
    result = parse_output(_read("test_failure_console.txt"))
    assert result["failed_tasks"] == [":app:test", ":lib:test"]
    assert result["tests"] == {"total": 5, "failed": 3, "skipped": 1}
    assert result["build_time"] == "1m 3s"
    www = result["what_went_wrong"]
    assert "':app:test'" in www and "':lib:test'" in www
    assert "* Try" not in www and "=====" not in www

    failures = {f["method"]: f for f in result["test_failures"]}
    assert set(failures) == {"dividesByZero()", "addsNumbers()", "flaky()"}
    adds = failures["addsNumbers()"]
    assert adds["class"] == "com.example.CalculatorTest"
    assert adds["message"] == "org.opentest4j.AssertionFailedError: expected: <5> but was: <4>"
    assert adds["line"] == 14
    assert adds["stack"].splitlines()[-1] == "at app//com.example.CalculatorTest.addsNumbers(CalculatorTest.java:14)"
    assert adds["report"] is None
    # Gradle's default short exception format still yields a line number.
    assert failures["flaky()"]["line"] == 30
    assert result["summary"].startswith("BUILD FAILED in 1m 3s: 3 test failures of 5 tests")


def test_success_output():
    result = parse_output(_read("success.txt"))
    assert result["success"] is True
    assert result["build_time"] == "812ms"
    assert result["failed_tasks"] == [] and result["compile_errors"] == []
    assert result["summary"] == "BUILD SUCCESSFUL in 812ms"


def test_ansi_escapes_are_stripped():
    raw = (
        "\x1b[1m> Task :app:compileKotlin\x1b[22m\x1b[31m FAILED\x1b[39m\r\n"
        "\x1b[31me: \x1b[0mfile:///abs/Main.kt:8:13 Unresolved reference 'x'.\r\n"
        "\x1b]8;;https://example.com\x07link\x1b]8;;\x07\n"
        "\x1b[31mBUILD FAILED\x1b[0m in 1s\n"
    )
    assert "\x1b" not in strip_ansi(raw)
    result = parse_output(raw)
    assert result["failed_tasks"] == [":app:compileKotlin"]
    assert result["compile_errors"][0]["file"] == "/abs/Main.kt"
    assert result["success"] is False
    assert result["build_time"] == "1s"


def test_result_shape_is_json_serialisable_for_all_fixtures():
    for path in FIXTURES.glob("*.txt"):
        result = parse_output(path.read_text())
        assert set(result) == EXPECTED_KEYS, path.name
        json.dumps(result)


@pytest.mark.parametrize("odd", ["", "\x00\x01\x02", "e: \n> Task FAILED\n* What went wrong:\n", None, 42, "a" * 100_000])
def test_never_raises_on_odd_input(odd):
    result = parse_output(odd)
    assert set(result) == EXPECTED_KEYS
    json.dumps(result)


def test_success_inferred_without_build_line():
    assert parse_output("> Task :app:hello\nhello\n")["success"] is True
    assert parse_output("> Task :app:compileJava FAILED\n")["success"] is False


def test_lists_are_capped_and_flagged():
    text = "\n".join(f"e: /abs/F.kt: ({i}, 1): boom" for i in range(1, 251))
    result = parse_output(text)
    assert len(result["compile_errors"]) == failure_parser.MAX_ITEMS
    assert result["truncated"] is True


# ---------------------------------------------------------------- JUnit XML


def test_collect_failures_reads_xml_and_resolves_sources(tmp_path):
    project = _make_project(tmp_path)
    result = collect_failures(str(project), _read("test_failure_console.txt"))
    json.dumps(result)

    # 4 + 2 test cases from XML (malformed file is ignored)
    assert result["tests"] == {"total": 6, "failed": 3, "skipped": 1}
    by_method = {f["method"]: f for f in result["test_failures"]}
    assert set(by_method) == {"addsNumbers()", "dividesByZero()", "parses nested blocks()", "flaky()"}

    adds = by_method["addsNumbers()"]
    assert adds["message"] == "org.opentest4j.AssertionFailedError: expected: <5> but was: <4>"
    assert adds["file"] == str(project / "app/src/test/java/com/example/CalculatorTest.java")
    assert adds["line"] == 14
    assert adds["report"] == str(project / "app/build/test-results/test/TEST-com.example.CalculatorTest.xml")
    stack = adds["stack"].splitlines()
    assert stack[0].startswith("org.opentest4j.AssertionFailedError")
    assert stack[-1] == "at app//com.example.CalculatorTest.addsNumbers(CalculatorTest.java:14)"
    assert "Method.invoke" not in adds["stack"]

    divide = by_method["dividesByZero()"]
    assert divide["message"] == "java.lang.ArithmeticException: / by zero"
    assert divide["line"] == 22
    assert divide["report"] is not None  # XML wins over the console duplicate

    kt = by_method["parses nested blocks()"]
    assert kt["class"] == "com.example.lib.ParserSpecTest"
    assert kt["message"] == "java.lang.AssertionError: Expected <3>, actual <2>."
    assert kt["line"] == 41  # first frame inside the test class (nested class)
    assert kt["file"] == str(project / "lib/src/test/kotlin/com/example/lib/ParserSpecTest.kt")

    # Console-only failure is kept, with no report.
    assert by_method["flaky()"]["report"] is None
    assert result["success"] is False


def test_collect_failures_since_ignores_old_reports(tmp_path):
    project = _make_project(tmp_path)
    old = time.time() - 3600
    for xml in project.rglob("*.xml"):
        os.utime(xml, (old, old))
    result = collect_failures(str(project), _read("success.txt"), since=time.time() - 60)
    assert result["test_failures"] == []
    assert result["tests"] is None
    assert result["success"] is True


def test_collect_failures_resolves_relative_compile_paths(tmp_path):
    text = "src/main/java/App.java:3: error: ';' expected\n    int x\n         ^\nBUILD FAILED in 1s\n"
    result = collect_failures(str(tmp_path), text)
    assert result["compile_errors"][0]["file"] == str(tmp_path / "src/main/java/App.java")
    assert result["compile_errors"][0]["column"] == 10


def test_collect_failures_missing_project_dir_does_not_raise(tmp_path):
    result = collect_failures(str(tmp_path / "nope"), _read("javac_failure.txt"), since=0.0)
    assert set(result) == EXPECTED_KEYS
    assert len(result["compile_errors"]) == 4
    result = collect_failures("", None)
    assert set(result) == EXPECTED_KEYS


def test_stack_is_capped_when_test_frame_missing(tmp_path):
    results = tmp_path / "build" / "test-results" / "test"
    results.mkdir(parents=True)
    frames = "\n".join(f"\tat lib.Deep.m{i}(Deep.java:{i})" for i in range(40))
    (results / "TEST-x.FooTest.xml").write_text(
        '<testsuite><testcase classname="x.FooTest" name="t()">'
        f'<failure type="java.lang.RuntimeException">java.lang.RuntimeException\n{frames}</failure>'
        "</testcase></testsuite>"
    )
    result = collect_failures(str(tmp_path), "")
    failure = result["test_failures"][0]
    assert len(failure["stack"].splitlines()) == failure_parser.MAX_STACK_LINES
    assert failure["message"] == "java.lang.RuntimeException"
    assert failure["file"] is None and failure["line"] is None
    assert result["success"] is False


def test_console_simple_class_names_dedupe_against_xml(tmp_path):
    """Gradle 8+/9 prints simple class names on the console; XML has the package."""
    project = _make_project(tmp_path)
    console = _read("test_failure_console.txt").replace("com.example.CalculatorTest >", "CalculatorTest >")
    result = collect_failures(str(project), console)
    keys = [(f["class"], f["method"]) for f in result["test_failures"]]
    assert keys.count(("com.example.CalculatorTest", "addsNumbers()")) == 1
    assert not any(cls == "CalculatorTest" for cls, _ in keys)
    assert len(result["test_failures"]) == 4  # 3 from XML + the console-only flaky()
    assert "4 test failures of 6 tests" in result["summary"]


def test_javac_column_survives_an_interleaved_stdout_line():
    """stdout and stderr are read on separate threads, so a line can split error and caret."""
    out = (
        "> Task :compileJava FAILED\n"
        "/p/src/main/java/A.java:5: error: incompatible types: int cannot be converted to String\n"
        "1 actionable task: 1 executed\n"
        "        String sum = a + b;\n"
        "                       ^\n"
        "/p/src/main/java/A.java:6: error: cannot find symbol\n"
        "        return total;\n"
        "               ^\n"
        "  symbol:   variable total\n"
    )
    first, second = parse_output(out)["compile_errors"]
    assert (first["line"], first["column"]) == (5, 24)
    assert (second["line"], second["column"]) == (6, 16)
    assert "symbol:   variable total" in second["message"]


def test_apply_run_status_overrides_text_only_success():
    from gradle.failure_parser import apply_run_status

    failed = apply_run_status(parse_output(""), "failed", 3)
    assert failed["success"] is False and failed["summary"] == "BUILD FAILED: Gradle exited with code 3"
    cancelled = apply_run_status(parse_output("> Task :slow"), "cancelled", 130)
    assert cancelled["success"] is False and cancelled["summary"] == "CANCELLED"
    ok = apply_run_status(parse_output("BUILD SUCCESSFUL in 1s"), "success", 0)
    assert ok["success"] is True and ok["summary"] == "BUILD SUCCESSFUL in 1s"
    real = parse_output("FAILURE: Build failed with an exception.\n\n* What went wrong:\nBoom\n\n* Try:\n\nBUILD FAILED in 2s")
    assert apply_run_status(dict(real), "failed", 1)["summary"] == real["summary"]


def test_reports_outside_the_run_window_are_ignored(tmp_path):
    reports = tmp_path / "build" / "test-results" / "test"
    reports.mkdir(parents=True)
    xml = ('<testsuite><testcase classname="p.T" name="x"><failure message="m">'
           'at p.T.x(T.java:3)</failure></testcase></testsuite>')
    for name, mtime in (("TEST-before.xml", 1000), ("TEST-during.xml", 2000), ("TEST-after.xml", 3000)):
        (reports / name).write_text(xml.replace("p.T", "p." + name[5:-4].title()))
        os.utime(reports / name, (mtime, mtime))
    result = collect_failures(str(tmp_path), "", since=1500, until=2500)
    assert [f["class"] for f in result["test_failures"]] == ["p.During"]
