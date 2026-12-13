"""Structured parsing of Gradle build output and JUnit XML test reports.

Pure module: no UI, no Gradle invocation. Two entry points:

- ``parse_output(text)`` parses console output only.
- ``collect_failures(project_dir, output_text, since)`` additionally reads
  JUnit XML reports under ``**/build/test-results/**`` and resolves test
  source locations under ``src/test*/**``.

Both return a JSON-serialisable dict and never raise.
"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import unquote

MAX_ITEMS = 100
MAX_STACK_LINES = 15
MAX_MESSAGE_CHARS = 2000
MAX_WHAT_WENT_WRONG_CHARS = 6000
MAX_WALK_ENTRIES = 200_000

_SKIP_DIRS = {".git", ".gradle", ".idea", "node_modules", ".kotlin", "venv", ".venv"}

_ANSI_RE = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC ... BEL / ST
    r"|\x1b\[[0-?]*[ -/]*[@-~]"  # CSI
    r"|\x1b[@-Z\\-_]"  # two-char escapes
)

_JAVAC_RE = re.compile(
    r"^(?P<file>(?:[A-Za-z]:[\\/])?[^:\s][^:]*?\.java):(?P<line>\d+): "
    r"(?P<sev>error|warning): (?P<msg>.*)$"
)
_CARET_RE = re.compile(r"^(?P<pad>\s*)\^\s*$")
_JAVAC_DETAIL_RE = re.compile(r"^\s+(symbol|location|required|found|reason)\s*:")

# K2: "e: file:///abs/File.kt:12:5 msg" (also without the file:// scheme)
_KOTLIN_K2_RE = re.compile(
    r"^(?P<sev>e|w): (?P<file>(?:file:(?://)?)?.+?\.kts?):(?P<line>\d+):(?P<col>\d+):? (?P<msg>.*)$"
)
# K1: "e: /abs/File.kt: (12, 5): msg"
_KOTLIN_K1_RE = re.compile(
    r"^(?P<sev>e|w): (?P<file>(?:file:(?://)?)?.+?\.kts?): \((?P<line>\d+), (?P<col>\d+)\): (?P<msg>.*)$"
)
# groovyc: "/abs/Foo.groovy: 5: msg" followed by " @ line 5, column 9."
_GROOVYC_RE = re.compile(
    r"^(?P<file>(?:file:(?://)?)?(?:[A-Za-z]:[\\/])?[^:\s][^:]*?\.groovy): (?P<line>\d+): (?P<msg>.*)$"
)
_GROOVY_AT_RE = re.compile(r"^\s*@ line (?P<line>\d+), column (?P<col>\d+)\.?\s*$")
# Generic "path:line:col: error: msg" (scalac, clang-style tools), optional [Error] prefix
_OTHER_RE = re.compile(
    r"^(?:\[(?:Error|Warn|error|warn)\]\s*)?(?P<file>(?:[A-Za-z]:[\\/]|/)[^:\s][^:]*?\.\w+):"
    r"(?P<line>\d+):(?P<col>\d+):? (?P<sev>error|warning): (?P<msg>.*)$"
)

_TASK_FAILED_RE = re.compile(r"^>?\s*Task (?P<task>:\S*) FAILED\b")
_EXEC_FAILED_RE = re.compile(r"Execution failed for task '(?P<task>:[^']+)'")
_BUILD_RE = re.compile(r"^BUILD (?P<result>SUCCESSFUL|FAILED)(?: in (?P<time>.+?))?\s*$")
_WWW_START = "* What went wrong:"
_WWW_END_RE = re.compile(
    r"^(\* (Try|Exception is|Get more help|Where):|BUILD (SUCCESSFUL|FAILED)|FAILURE: |\d+: Task failed)"
)
_CONSOLE_TEST_RE = re.compile(r"^(?P<cls>[A-Za-z_$][\w.$]*) > (?P<rest>.+?) FAILED\s*$")
_TEST_SUMMARY_RE = re.compile(
    r"^(?P<total>\d+) tests? completed(?:, (?P<failed>\d+) failed)?(?:, (?P<skipped>\d+) skipped)?"
)
_SHORT_LOCATION_RE = re.compile(r" at (?P<file>[\w$]+\.\w+):(?P<line>\d+)\s*$")
_FRAME_RE = re.compile(r"^\s*at (?:\S*/)?(?P<qual>[^\s/(][^/(]*?)\((?P<src>[^)]*)\)")


# ---------------------------------------------------------------- helpers


def strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences and normalise line endings."""
    return _ANSI_RE.sub("", text).replace("\r\n", "\n").replace("\r", "\n")


def _clip(text: str, limit: int = MAX_MESSAGE_CHARS) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _normalise_path(raw: str) -> str:
    path = raw.strip()
    if path.startswith("file:"):
        path = unquote(path[len("file:"):])
        if path.startswith("//"):
            path = path[2:]
        # file:///C:/x -> /C:/x -> C:/x
        if re.match(r"^/[A-Za-z]:[\\/]", path):
            path = path[1:]
    return path


def _empty_result() -> Dict[str, Any]:
    return {
        "success": False,
        "failed_tasks": [],
        "what_went_wrong": None,
        "compile_errors": [],
        "test_failures": [],
        "tests": None,
        "build_time": None,
        "summary": "",
        "truncated": False,
    }


def _dedupe(items: Iterable[Any], key) -> List[Any]:
    seen = set()
    out = []
    for item in items:
        k = key(item)
        if k in seen:
            continue
        seen.add(k)
        out.append(item)
    return out


def _compile_key(err: Dict[str, Any]) -> Tuple:
    return (err["file"], err["line"], err["column"], err["severity"], err["message"])


def _test_key(failure: Dict[str, Any]) -> Tuple[str, str]:
    cls = failure.get("class") or ""
    method = (failure.get("method") or "").split(" > ")[-1].strip()
    return (cls.split("$")[0], method)


def _simple_test_key(failure: Dict[str, Any]) -> Tuple[str, str]:
    """Like _test_key but with the package dropped: Gradle's console prints simple class names."""
    cls, method = _test_key(failure)
    return (cls.rsplit(".", 1)[-1], method)


# ---------------------------------------------------------------- compile errors


def _make_error(
    file: str, line: int, column: Optional[int], severity: str, message: str, tool: str
) -> Dict[str, Any]:
    return {
        "file": _normalise_path(file),
        "line": line,
        "column": column,
        "severity": severity,
        "message": _clip(message.strip()),
        "tool": tool,
    }


def _parse_javac(lines: List[str], i: int) -> Optional[Tuple[Dict[str, Any], int]]:
    m = _JAVAC_RE.match(lines[i])
    if not m:
        return None
    message = m.group("msg")
    column: Optional[int] = None
    j = i + 1
    # Source line followed by caret line gives the column. javac writes to stderr, so a
    # stdout line can land in between when both streams are merged; look a little further.
    for k in range(j + 1, min(j + 4, len(lines))):
        if _JAVAC_RE.match(lines[k - 1]):
            break
        caret = _CARET_RE.match(lines[k])
        if caret:
            column = len(caret.group("pad")) + 1
            j = k + 1
            break
    while j < len(lines) and _JAVAC_DETAIL_RE.match(lines[j]):
        message += "\n" + lines[j].strip()
        j += 1
    err = _make_error(m.group("file"), int(m.group("line")), column, m.group("sev"), message, "javac")
    return err, j


def _parse_kotlin(line: str) -> Optional[Dict[str, Any]]:
    m = _KOTLIN_K1_RE.match(line) or _KOTLIN_K2_RE.match(line)
    if not m:
        return None
    severity = "error" if m.group("sev") == "e" else "warning"
    return _make_error(
        m.group("file"), int(m.group("line")), int(m.group("col")), severity, m.group("msg"), "kotlinc"
    )


def _parse_groovyc(lines: List[str], i: int) -> Optional[Tuple[Dict[str, Any], int]]:
    m = _GROOVYC_RE.match(lines[i])
    if not m:
        return None
    line_no = int(m.group("line"))
    column: Optional[int] = None
    j = i + 1
    if j < len(lines):
        at = _GROOVY_AT_RE.match(lines[j])
        if at:
            column = int(at.group("col"))
            j += 1
    message = m.group("msg")
    # Groovy appends " @ line N, column M." to the message itself in some versions.
    inline = re.search(r"\s*@ line (\d+), column (\d+)\.?\s*$", message)
    if inline:
        column = column or int(inline.group(2))
        message = message[: inline.start()]
    return _make_error(m.group("file"), line_no, column, "error", message, "groovyc"), j


def _parse_other(line: str) -> Optional[Dict[str, Any]]:
    m = _OTHER_RE.match(line)
    if not m:
        return None
    return _make_error(
        m.group("file"), int(m.group("line")), int(m.group("col")), m.group("sev"), m.group("msg"), "other"
    )


def _extract_compile_errors(lines: List[str]) -> List[Dict[str, Any]]:
    errors: List[Dict[str, Any]] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        parsed = _parse_javac(lines, i) or _parse_groovyc(lines, i)
        if parsed:
            errors.append(parsed[0])
            i = parsed[1]
            continue
        single = _parse_kotlin(line) or _parse_other(line)
        if single:
            errors.append(single)
        i += 1
    return errors


# ---------------------------------------------------------------- tasks / blocks


def _extract_what_went_wrong(lines: List[str]) -> Optional[str]:
    blocks: List[str] = []
    i = 0
    while i < len(lines):
        if lines[i].strip() != _WWW_START:
            i += 1
            continue
        i += 1
        block: List[str] = []
        while i < len(lines) and not _WWW_END_RE.match(lines[i].strip()):
            block.append(lines[i].rstrip())
            i += 1
        text = "\n".join(block).strip("\n")
        if text.strip():
            blocks.append(text)
    if not blocks:
        return None
    return _clip("\n\n".join(_dedupe(blocks, lambda b: b)), MAX_WHAT_WENT_WRONG_CHARS)


def _extract_failed_tasks(lines: List[str], what_went_wrong: Optional[str]) -> List[str]:
    tasks: List[str] = []
    for line in lines:
        m = _TASK_FAILED_RE.match(line.strip())
        if m:
            tasks.append(m.group("task"))
    if what_went_wrong:
        tasks.extend(m.group("task") for m in _EXEC_FAILED_RE.finditer(what_went_wrong))
    return _dedupe(tasks, lambda t: t)


def _extract_build_result(lines: List[str]) -> Tuple[Optional[bool], Optional[str]]:
    result: Optional[bool] = None
    build_time: Optional[str] = None
    for line in lines:
        m = _BUILD_RE.match(line.strip())
        if not m:
            continue
        # Any FAILED line wins over a SUCCESSFUL one.
        ok = m.group("result") == "SUCCESSFUL"
        result = ok if result is None else (result and ok)
        build_time = m.group("time") or build_time
    return result, build_time


# ---------------------------------------------------------------- tests (console)


def _parse_frame(line: str) -> Optional[Tuple[str, str, Optional[str], Optional[int]]]:
    """Return (class, method, source_file, line) for a stack frame line."""
    m = _FRAME_RE.match(line)
    if not m or "." not in m.group("qual"):
        return None
    cls, method = m.group("qual").rsplit(".", 1)
    src = m.group("src")
    src_file: Optional[str] = None
    src_line: Optional[int] = None
    if ":" in src:
        name, _, num = src.rpartition(":")
        src_file = name or None
        src_line = int(num) if num.isdigit() else None
    elif src and src not in ("Native Method", "Unknown Source"):
        src_file = src
    return cls, method, src_file, src_line


def _is_test_class_frame(frame_cls: str, test_cls: str) -> bool:
    return frame_cls == test_cls or frame_cls.startswith(test_cls + "$")


def _trim_stack(stack_lines: List[str], test_cls: str) -> Tuple[str, Optional[Tuple]]:
    """Keep frames up to (and including) the first frame inside the test class.

    Returns the trimmed stack (at most MAX_STACK_LINES lines) and the parsed
    test-class frame, which is searched for in the whole stack.
    """
    kept: List[str] = []
    test_frame = None
    for line in stack_lines:
        if not line.strip():
            continue
        frame = _parse_frame(line)
        if len(kept) < MAX_STACK_LINES and test_frame is None:
            kept.append(line.strip())
        if frame and _is_test_class_frame(frame[0], test_cls):
            test_frame = frame
            break
    return "\n".join(kept), test_frame


def _extract_console_tests(lines: List[str]) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, int]]]:
    failures: List[Dict[str, Any]] = []
    totals: Optional[Dict[str, int]] = None
    i = 0
    while i < len(lines):
        line = lines[i]
        summary = _TEST_SUMMARY_RE.match(line.strip())
        if summary:
            # One summary line per test task; sum them.
            totals = totals or {"total": 0, "failed": 0, "skipped": 0}
            totals["total"] += int(summary.group("total"))
            totals["failed"] += int(summary.group("failed") or 0)
            totals["skipped"] += int(summary.group("skipped") or 0)
        m = _CONSOLE_TEST_RE.match(line)
        if not m or line.startswith(">"):
            i += 1
            continue
        i += 1
        body: List[str] = []
        while i < len(lines) and (lines[i].startswith((" ", "\t")) or not lines[i].strip()):
            if not lines[i].strip() and (i + 1 >= len(lines) or not lines[i + 1].startswith((" ", "\t"))):
                break
            body.append(lines[i])
            i += 1
        cls = m.group("cls")
        message_lines = [b.strip() for b in body if b.strip() and not b.strip().startswith("at ")]
        stack, frame = _trim_stack(body, cls)
        src_file, src_line = (frame[2], frame[3]) if frame else (None, None)
        if frame is None and message_lines:
            # Gradle's default "short" format: "java.lang.X at FooTest.java:30"
            short = _SHORT_LOCATION_RE.search(message_lines[0])
            if short:
                src_file, src_line = short.group("file"), int(short.group("line"))
        failures.append({
            "class": cls,
            "method": m.group("rest").strip(),
            "message": _clip(message_lines[0] if message_lines else ""),
            "stack": stack,
            "file": None,
            "line": src_line,
            "report": None,
            "_src": src_file,
        })
    return failures, totals


# ---------------------------------------------------------------- output parsing


def _parse_output(text: str) -> Dict[str, Any]:
    result = _empty_result()
    lines = strip_ansi(text if isinstance(text, str) else str(text or "")).split("\n")

    result["what_went_wrong"] = _extract_what_went_wrong(lines)
    result["failed_tasks"] = _extract_failed_tasks(lines, result["what_went_wrong"])
    result["compile_errors"] = _dedupe(_extract_compile_errors(lines), _compile_key)
    tests, totals = _extract_console_tests(lines)
    result["test_failures"] = _dedupe(tests, _test_key)
    result["tests"] = totals
    build_ok, build_time = _extract_build_result(lines)
    result["build_time"] = build_time
    result["_build_ok"] = build_ok
    return result


def _finalise(result: Dict[str, Any]) -> Dict[str, Any]:
    build_ok = result.pop("_build_ok", None)
    for failure in result["test_failures"]:
        failure.pop("_src", None)
    if build_ok is None:
        has_errors = any(e["severity"] == "error" for e in result["compile_errors"])
        build_ok = not (
            result["failed_tasks"] or result["what_went_wrong"] or has_errors or result["test_failures"]
        )
    result["success"] = bool(build_ok)
    for key in ("failed_tasks", "compile_errors", "test_failures"):
        if len(result[key]) > MAX_ITEMS:
            result[key] = result[key][:MAX_ITEMS]
            result["truncated"] = True
    result["summary"] = _summarise(result)
    return result


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _summarise(result: Dict[str, Any]) -> str:
    head = "BUILD SUCCESSFUL" if result["success"] else "BUILD FAILED"
    if result["build_time"]:
        head += f" in {result['build_time']}"
    parts: List[str] = []
    errors = [e for e in result["compile_errors"] if e["severity"] == "error"]
    warnings = len(result["compile_errors"]) - len(errors)
    if errors:
        parts.append(_plural(len(errors), "compile error"))
    if warnings:
        parts.append(_plural(warnings, "warning"))
    tests = result["tests"]
    failed_tests = len(result["test_failures"])
    if failed_tests or (tests and tests.get("failed")):
        count = max(failed_tests, tests["failed"] if tests else 0)
        text = _plural(count, "test failure")
        if tests:
            text += f" of {tests['total']} tests"
        parts.append(text)
    elif tests:
        parts.append(f"{_plural(tests['total'], 'test')} passed")
    if result["failed_tasks"]:
        parts.append("failed: " + ", ".join(result["failed_tasks"][:5]))
    if not parts and not result["success"] and result["what_went_wrong"]:
        first = next((ln.strip() for ln in result["what_went_wrong"].splitlines() if ln.strip()), "")
        parts.append(_clip(first, 160))
    return head + (": " + "; ".join(parts) if parts else "")


def apply_run_status(result: Dict[str, Any], status: Optional[str], exit_code: Optional[int] = None,
                     error: Optional[str] = None) -> Dict[str, Any]:
    """Make a parsed result agree with how the run actually ended.

    The console text alone cannot tell a clean build from one that never started (no
    executable wrapper), was cancelled, or died without printing ``BUILD FAILED``; the
    recorded status can. Returns ``result``, changed in place.
    """
    if status not in ("failed", "cancelled") or not result.get("success"):
        return result
    result["success"] = False
    if status == "cancelled":
        result["summary"] = "CANCELLED"
        return result
    if error and not result.get("what_went_wrong"):
        result["what_went_wrong"] = error
    summary = _summarise(result)
    if summary.startswith("BUILD FAILED") and ":" not in summary:
        summary += f": Gradle exited with code {exit_code}" if exit_code is not None else ": the run failed"
    result["summary"] = summary
    return result


def parse_output(text: str) -> Dict[str, Any]:
    """Parse Gradle console output into the structured failure dict. Never raises."""
    try:
        return _finalise(_parse_output(text))
    except Exception as exc:  # defensive: odd input must never crash callers
        result = _empty_result()
        result["summary"] = f"Could not parse Gradle output: {exc}"
        return result


# ---------------------------------------------------------------- JUnit XML


def _scan_project(project_dir: str) -> Tuple[List[str], Dict[str, List[str]]]:
    """Return (junit xml paths, test source index filename -> paths)."""
    reports: List[str] = []
    sources: Dict[str, List[str]] = {}
    visited = 0
    for root, dirs, files in os.walk(project_dir):
        visited += len(dirs) + len(files)
        if visited > MAX_WALK_ENTRIES:
            break
        rel_parts = os.path.relpath(root, project_dir).split(os.sep)
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        if root != project_dir and os.path.basename(root) == "build" and "src" not in rel_parts:
            dirs[:] = [d for d in dirs if d == "test-results"]
            continue
        in_reports = "test-results" in rel_parts and "build" in rel_parts
        in_test_src = "src" in rel_parts and any(
            p.lower().startswith("test") or p.endswith("Test") for p in rel_parts[rel_parts.index("src") + 1:][:1]
        )
        for name in files:
            if in_reports and name.endswith(".xml"):
                reports.append(os.path.join(root, name))
            elif in_test_src and name.endswith((".java", ".kt", ".groovy", ".scala")):
                sources.setdefault(name, []).append(os.path.join(root, name))
    return sorted(reports), sources


def _resolve_source(test_cls: str, src_file: Optional[str], sources: Dict[str, List[str]]) -> Optional[str]:
    if not src_file:
        return None
    candidates = sources.get(os.path.basename(src_file), [])
    if not candidates:
        return None
    package = test_cls.split("$")[0].rpartition(".")[0]
    suffix = os.sep.join(package.split(".") + [os.path.basename(src_file)]) if package else src_file
    for path in candidates:
        if path.endswith(os.sep + suffix):
            return os.path.abspath(path)
    return os.path.abspath(candidates[0]) if len(candidates) == 1 else None


def _parse_report(path: str) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    failures: List[Dict[str, Any]] = []
    totals = {"total": 0, "failed": 0, "skipped": 0}
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError, ValueError):
        return failures, totals
    for case in root.iter("testcase"):
        totals["total"] += 1
        cls = case.get("classname") or ""
        method = case.get("name") or ""
        if case.find("skipped") is not None:
            totals["skipped"] += 1
            continue
        problem = case.find("failure")
        if problem is None:
            problem = case.find("error")
        if problem is None:
            continue
        totals["failed"] += 1
        stack_text = (problem.text or "").strip("\n")
        msg = problem.get("message")
        ftype = problem.get("type")
        if msg and ftype and not msg.startswith(ftype):
            message = f"{ftype}: {msg}"
        else:
            message = msg or next((ln.strip() for ln in stack_text.splitlines() if ln.strip()), ftype or "")
        stack, frame = _trim_stack(stack_text.splitlines(), cls)
        failures.append({
            "class": cls,
            "method": method,
            "message": _clip(message),
            "stack": stack,
            "file": None,
            "line": frame[3] if frame else None,
            "report": os.path.abspath(path),
            "_src": frame[2] if frame else None,
        })
    return failures, totals


def _collect_reports(
    reports: List[str], since: Optional[float], until: Optional[float] = None
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, int]]]:
    failures: List[Dict[str, Any]] = []
    totals: Optional[Dict[str, int]] = None
    for path in reports:
        if since is not None or until is not None:
            try:
                modified = os.path.getmtime(path)
            except OSError:
                continue
            if since is not None and modified < since:
                continue
            if until is not None and modified > until:
                continue
        case_failures, case_totals = _parse_report(path)
        failures.extend(case_failures)
        if case_totals["total"]:
            totals = totals or {"total": 0, "failed": 0, "skipped": 0}
            for key in totals:
                totals[key] += case_totals[key]
    return failures, totals


def collect_failures(project_dir: str, output_text: str, since: Optional[float] = None,
                     until: Optional[float] = None) -> Dict[str, Any]:
    """Parse console output and enrich it with JUnit XML results from ``project_dir``.

    ``since`` and ``until`` are Unix timestamps bounding the run: XML reports modified
    before ``since`` or after ``until`` belong to another run and are ignored.
    Relative compile-error paths are resolved against ``project_dir``. Never raises.
    """
    try:
        result = _parse_output(output_text)
    except Exception:
        result = _empty_result()
    try:
        base = os.path.abspath(project_dir) if project_dir else None
        if base:
            for err in result["compile_errors"]:
                if err["file"] and not os.path.isabs(err["file"]):
                    err["file"] = os.path.normpath(os.path.join(base, err["file"]))
        if base and os.path.isdir(base):
            reports, sources = _scan_project(base)
            xml_failures, xml_totals = _collect_reports(reports, since, until)
            # XML is authoritative; console-only failures are appended after it.
            xml_keys = {_simple_test_key(f) for f in xml_failures}
            console_only = [f for f in result["test_failures"] if _simple_test_key(f) not in xml_keys]
            merged = _dedupe(xml_failures, _test_key) + console_only
            for failure in merged:
                if failure.get("file") is None:
                    failure["file"] = _resolve_source(failure["class"], failure.get("_src"), sources)
            result["test_failures"] = merged
            if xml_totals:
                result["tests"] = xml_totals
        return _finalise(result)
    except Exception as exc:
        fallback = parse_output(output_text)
        fallback["summary"] += f" (report scan failed: {exc})"
        return fallback
