"""Pure tests for ui.editor_bridge (no Neovim or editor needed)."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

from ui.editor_bridge import (
    Location,
    editor_command,
    extract_locations,
    nvim_fallback_commands,
    nvim_remote_expr,
    open_location,
)

LOC = Location("/p/src/Foo it's.java", 12, 5)


def test_extract_orders_errors_first_and_dedupes():
    failures = {
        "compile_errors": [
            {"file": "a/W.java", "line": 3, "column": None, "severity": "warning", "message": "w"},
            {"file": "a/E.java", "line": 7, "column": 4, "severity": "error", "message": "e"},
        ],
        "test_failures": [
            {"class": "T", "method": "m", "file": "/abs/T.java", "line": 9},
            {"class": "T", "method": "m2", "file": "/abs/T.java", "line": 9},
            {"class": "T", "method": "x", "file": None, "line": 1},
        ],
    }
    locs = extract_locations(failures, "/proj")
    assert [(l.file, l.line, l.col) for l in locs] == [
        ("/proj/a/E.java", 7, 4),
        ("/proj/a/W.java", 3, 1),
        ("/abs/T.java", 9, 1),
    ]


def test_extract_empty():
    assert extract_locations({}) == []


def test_remote_expr_escapes_quotes_and_is_one_argv_item():
    cmd = nvim_remote_expr("/tmp/sock", LOC)
    assert cmd[:4] == ["nvim", "--server", "/tmp/sock", "--remote-expr"]
    assert len(cmd) == 5
    assert "'/p/src/Foo it''s.java', 12, 5" in cmd[4]
    assert "[[lazygradle]]" in cmd[4]


def test_fallback_commands():
    open_cmd, send_cmd = nvim_fallback_commands("S", LOC)
    assert open_cmd == ["nvim", "--server", "S", "--remote", LOC.file]
    assert send_cmd[-1] == "<C-\\><C-N>:call cursor(12,5)<CR>"


def test_editor_command_substitutes_per_token():
    cmd = editor_command("code -g '{file}:{line}:{col}' --x", Location("/a b/c.kt", 2, 3))
    assert cmd == ["code", "-g", "/a b/c.kt:2:3", "--x"]


def _runner(results):
    calls = []

    def run(cmd, **_):
        calls.append(cmd)
        rc, out = results.pop(0)
        return SimpleNamespace(returncode=rc, stdout=out, stderr="")

    return run, calls


def test_open_nvim_plugin_success():
    run, calls = _runner([(0, "1\n")])
    res = open_location(LOC, {"NVIM": "S"}, run)
    assert res.ok and res.method == "nvim" and len(calls) == 1


def test_open_nvim_falls_back_when_plugin_absent():
    run, calls = _runner([(0, "0\n"), (0, ""), (0, "")])
    res = open_location(LOC, {"NVIM": "S"}, run)
    assert res.ok and len(calls) == 3
    assert calls[1][3] == "--remote"


def test_open_editor_cmd_and_none():
    run, calls = _runner([(0, "")])
    res = open_location(LOC, {"LAZYGRADLE_EDITOR_CMD": "ed +{line} {file}"}, run)
    assert res.ok and res.method == "editor_cmd"
    assert calls[0] == ["ed", "+12", LOC.file]
    res = open_location(LOC, {}, run)
    assert not res.ok and res.method == "none" and res.message == LOC.short


def test_open_handles_missing_binary():
    def run(cmd, **_):
        raise FileNotFoundError("nvim")

    res = open_location(LOC, {"NVIM": "S"}, run)
    assert not res.ok and "nvim" in res.message


def test_open_handles_timeout():
    def run(cmd, **_):
        raise subprocess.TimeoutExpired(cmd, 5)

    assert not open_location(LOC, {"NVIM": "S"}, run).ok


def test_labels_are_single_line():
    from ui.editor_bridge import extract_locations

    failures = {"compile_errors": [{"file": "/p/A.java", "line": 3, "column": 1, "severity": "error",
                                    "message": "cannot find symbol\nsymbol:   class Greeter\nlocation: class App"}]}
    (loc,) = extract_locations(failures)
    assert loc.label == "cannot find symbol symbol: class Greeter location: class App"


def test_remote_expr_against_real_nvim(tmp_path):
    """Smoke test of the --remote-expr quoting against a real `nvim --listen` (skipped without nvim)."""
    import os
    import shutil
    import time
    from pathlib import Path

    from ui.editor_bridge import Location, open_location

    nvim = shutil.which("nvim")
    if not nvim:
        import pytest
        pytest.skip("nvim not installed")
    repo = str(Path(__file__).resolve().parent.parent)
    sock = str(tmp_path / "nvim.sock")
    target = tmp_path / "it's here.java"
    target.write_text("a\nb\nccc\n")
    proc = subprocess.Popen([nvim, "--headless", "-u", "NONE", "-i", "NONE", "--listen", sock,
                             "--cmd", f"set rtp^={repo}"], cwd=str(tmp_path),
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 10
        while not os.path.exists(sock) and time.monotonic() < deadline:
            time.sleep(0.05)
        result = open_location(Location(str(target), 3, 2), env={"NVIM": sock})
        assert result.ok and result.method == "nvim"
        state = subprocess.run([nvim, "--server", sock, "--remote-expr",
                                'expand("%:p") . "|" . line(".") . "|" . col(".")'],
                               capture_output=True, text=True, timeout=10).stdout
        assert state == f"{target}|3|2"
    finally:
        proc.kill()
        proc.wait()


def test_child_never_inherits_the_tui_terminal_as_stdin():
    """nvim makes an inherited stdin non-blocking, which crashes Textual's input thread."""
    seen = []

    def run(cmd, **kwargs):
        seen.append(kwargs.get("stdin"))
        return subprocess.CompletedProcess(cmd, 0, stdout="1", stderr="")

    assert open_location(LOC, {"NVIM": "S"}, run).ok
    assert open_location(LOC, {"LAZYGRADLE_EDITOR_CMD": "edit {file}"}, run).ok
    assert seen == [subprocess.DEVNULL, subprocess.DEVNULL]
