"""Output helpers for the headless CLI: JSON emission, run summaries, failure text."""

import json
import sys
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional

from gradle.events import EVENT_PREFIX
from gradle.failure_parser import strip_ansi

_print_lock = threading.Lock()


def emit_json(data: Any) -> None:
    """Write one JSON document to stdout."""
    sys.stdout.write(json.dumps(data, indent=2) + "\n")
    sys.stdout.flush()


def emit_jsonl(data: Any) -> None:
    """Write one compact JSON line to stdout (thread-safe)."""
    with _print_lock:
        sys.stdout.write(json.dumps(data, separators=(",", ":")) + "\n")
        sys.stdout.flush()


def out(line: str = "") -> None:
    """Write a text line to stdout (thread-safe)."""
    with _print_lock:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def err(line: str = "") -> None:
    """Write a text line to stderr (thread-safe)."""
    with _print_lock:
        sys.stderr.write(line + "\n")
        sys.stderr.flush()


def clean_lines(text: Optional[str]) -> List[str]:
    """Split raw run output into lines, dropping init-script event lines and ANSI codes."""
    if not text:
        return []
    return [strip_ansi(line) for line in text.splitlines() if EVENT_PREFIX not in line]


def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def started_timestamp(record: Dict[str, Any]) -> Optional[float]:
    started = _parse_iso(record.get("started_at"))
    return started.timestamp() if started else None


def finished_timestamp(record: Dict[str, Any]) -> Optional[float]:
    finished = _parse_iso(record.get("finished_at"))
    return finished.timestamp() if finished else None


def duration_s(record: Dict[str, Any]) -> Optional[float]:
    """Seconds between started_at and finished_at (or now, if still running)."""
    started = _parse_iso(record.get("started_at"))
    if started is None:
        return None
    finished = _parse_iso(record.get("finished_at")) or datetime.now().astimezone()
    return round(max(0.0, (finished - started).total_seconds()), 3)


def run_info(record: Dict[str, Any], store) -> Dict[str, Any]:
    """Stable run summary used by `status`, `history` and `run --background`.

    Shape: {run_id, project_dir, task, args, gradle_args, status, exit_code,
    started_at, finished_at, duration_s, pid, log_path}
    """
    return {
        "run_id": record["run_id"],
        "project_dir": record.get("project_dir"),
        "task": record.get("task"),
        "args": list(record.get("parameters") or []),
        "gradle_args": list(record.get("gradle_args") or []),
        "status": record.get("status"),
        "exit_code": record.get("exit_code"),
        "started_at": record.get("started_at"),
        "finished_at": record.get("finished_at"),
        "duration_s": duration_s(record),
        "pid": record.get("pid"),
        "log_path": str(store.log_path(record["run_id"])),
    }


def format_run_line(info: Dict[str, Any]) -> str:
    duration = f"{info['duration_s']:.1f}s" if info.get("duration_s") is not None else "-"
    exit_code = "-" if info.get("exit_code") is None else str(info["exit_code"])
    command = " ".join([info.get("task") or "", *info.get("args", [])]).strip()
    return f"{info['run_id']}  {info.get('status') or '?':<9} exit={exit_code:<4} {duration:>8}  {command}"


def format_failures(failures: Dict[str, Any]) -> List[str]:
    """Human-readable compile errors, test failures and what-went-wrong text."""
    lines: List[str] = []
    for e in failures.get("compile_errors") or []:
        location = ":".join(str(p) for p in (e.get("file"), e.get("line"), e.get("column")) if p is not None)
        lines.append(f"{location}: {e.get('severity')}: {e.get('message')}")
    for t in failures.get("test_failures") or []:
        name = f"{t.get('class')}.{t.get('method')}" if t.get("method") else str(t.get("class"))
        lines.append(f"FAILED {name}: {t.get('message') or ''}".rstrip())
        if t.get("file"):
            lines.append(f"    at {t['file']}" + (f":{t['line']}" if t.get("line") else ""))
    what_went_wrong = failures.get("what_went_wrong")
    if what_went_wrong:
        if lines:
            lines.append("")
        lines.append("* What went wrong:")
        lines.extend(what_went_wrong.splitlines())
    return lines
