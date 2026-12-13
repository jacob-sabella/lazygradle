"""UI-free helpers for opening failure locations in an editor.

Everything here is pure except ``open_location``, which runs the planned
commands with ``subprocess`` (never through a shell).
"""

from __future__ import annotations

import os
import shlex
import subprocess
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional

# Lua run inside Neovim; prints 1 when the lazygradle plugin handled it, else 0.
_LUA_OPEN = (
    "(function() local ok,m=pcall(require,[[lazygradle]]) "
    "if ok and type(m)==[[table]] and m.open_location then "
    "m.open_location(_A[1],_A[2],_A[3]) return 1 end return 0 end)()"
)


@dataclass(frozen=True)
class Location:
    file: str
    line: int
    col: int = 1
    label: str = ""

    @property
    def short(self) -> str:
        return f"{self.file}:{self.line}"


@dataclass(frozen=True)
class OpenResult:
    ok: bool
    method: str  # "nvim", "editor_cmd" or "none"
    message: str


def extract_locations(failures: Mapping[str, Any], project_dir: Optional[str] = None) -> List[Location]:
    """Failure locations from a ``failure_parser`` result: errors first, then test failures."""
    found: List[Location] = []
    seen = set()

    def add(file: Any, line: Any, col: Any, label: str) -> None:
        if not file or not isinstance(line, int) or line <= 0:
            return
        path = str(file)
        if project_dir and not os.path.isabs(path):
            path = os.path.join(project_dir, path)
        key = (path, line)
        if key in seen:
            return
        seen.add(key)
        found.append(Location(path, line, col if isinstance(col, int) and col > 0 else 1, label))

    errors = list(failures.get("compile_errors") or [])
    errors.sort(key=lambda e: e.get("severity") != "error")
    for err in errors:
        add(err.get("file"), err.get("line"), err.get("column"), _one_line(err.get("message"))[:80])
    for test in failures.get("test_failures") or []:
        name = f"{test.get('class', '')}.{test.get('method', '')}".strip(".")
        add(test.get("file"), test.get("line"), 1, _one_line(name)[:80])
    return found


def _one_line(text: Any) -> str:
    """Collapse whitespace (compiler messages span several lines) for single-line labels."""
    return " ".join(str(text or "").split())


def _vim_string(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def nvim_remote_expr(server: str, loc: Location) -> List[str]:
    args = f"[{_vim_string(loc.file)}, {loc.line}, {loc.col}]"
    expr = 'luaeval("%s", %s)' % (_LUA_OPEN.replace("\\", "\\\\").replace('"', '\\"'), args)
    return ["nvim", "--server", server, "--remote-expr", expr]


def nvim_fallback_commands(server: str, loc: Location) -> List[List[str]]:
    """Plain --remote open plus a cursor jump, for when the plugin is absent."""
    cursor = f"<C-\\><C-N>:call cursor({loc.line},{loc.col})<CR>"
    return [
        ["nvim", "--server", server, "--remote", loc.file],
        ["nvim", "--server", server, "--remote-send", cursor],
    ]


def editor_command(template: str, loc: Location) -> List[str]:
    """Split ``template`` with shlex, then substitute {file} {line} {col} per token."""
    subs = {"{file}": loc.file, "{line}": str(loc.line), "{col}": str(loc.col)}
    out = []
    for token in shlex.split(template):
        for key, value in subs.items():
            token = token.replace(key, value)
        out.append(token)
    return out


def open_location(
    loc: Location,
    env: Optional[Mapping[str, str]] = None,
    run: Callable[..., Any] = subprocess.run,
) -> OpenResult:
    """Open ``loc`` via Neovim ($NVIM) or $LAZYGRADLE_EDITOR_CMD; else report none."""
    env = os.environ if env is None else env

    def call(cmd: List[str]) -> Any:
        # Never let the child inherit our stdin: it is the TUI's terminal, and nvim switches
        # its stdin to non-blocking, which makes Textual's input thread fail with EAGAIN.
        return run(cmd, capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL)

    try:
        server = env.get("NVIM")
        if server:
            proc = call(nvim_remote_expr(server, loc))
            if proc.returncode == 0 and str(proc.stdout).strip() == "1":
                return OpenResult(True, "nvim", f"Opened {loc.short} in Neovim")
            results = [call(cmd) for cmd in nvim_fallback_commands(server, loc)]
            if all(r.returncode == 0 for r in results):
                return OpenResult(True, "nvim", f"Opened {loc.short} in Neovim")
            return OpenResult(False, "nvim", f"Neovim could not open {loc.short}")
        template = (env.get("LAZYGRADLE_EDITOR_CMD") or "").strip()
        if template:
            cmd = editor_command(template, loc)
            if cmd:
                proc = call(cmd)
                if proc.returncode == 0:
                    return OpenResult(True, "editor_cmd", f"Opened {loc.short}")
                return OpenResult(False, "editor_cmd", f"Editor command failed for {loc.short}")
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        return OpenResult(False, "none", f"Could not open {loc.short}: {error}")
    return OpenResult(False, "none", loc.short)
