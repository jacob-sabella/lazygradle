"""Run the Neovim plugin for real: headless specs for behaviour, a tmux session for visuals."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional

from .sandbox import REPO_ROOT, Sandbox

LUA_DIR = Path(__file__).resolve().parents[1] / "lua"
INIT_LUA = LUA_DIR / "init.lua"


def nvim_path() -> Optional[str]:
    return shutil.which("nvim")


def nvim_version() -> Optional[tuple]:
    exe = nvim_path()
    if not exe:
        return None
    first = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=20).stdout.splitlines()[0]
    digits = first.split("v", 1)[-1].split("-")[0].split(".")
    return tuple(int(d) for d in digits[:3] if d.isdigit())


def nvim_env(box: Sandbox) -> Dict[str, str]:
    env = dict(box.env)
    env.update(LAZYGRADLE_REPO=str(REPO_ROOT), LAZYGRADLE_EXE=box.lazygradle, LAZYGRADLE_E2E_LUA=str(LUA_DIR),
               XDG_CONFIG_HOME=str(box.root / "xdg-config"), XDG_DATA_HOME=str(box.root / "xdg-data"),
               XDG_STATE_HOME=str(box.root / "xdg-state"), XDG_CACHE_HOME=str(box.root / "xdg-cache"))
    return env


def nvim_command(*files: str) -> list:
    return [nvim_path() or "nvim", "-u", str(INIT_LUA), "-i", "NONE", *files]


class SpecResult(dict):
    """Facts recorded by a Lua spec, plus everything the plugin sent to vim.notify."""

    notes: list

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError:
            raise AttributeError(f"the spec recorded no fact named {name!r}; it has {sorted(self)}") from None


def run_spec(box: Sandbox, name: str, cwd: Path, timeout: float = 420, **args: Any) -> SpecResult:
    """Run tests/e2e/lua/specs/<name>.lua in headless Neovim and return its facts."""
    out = box.root / f"spec-{name}.json"
    out.unlink(missing_ok=True)
    env = nvim_env(box)
    env.update(LAZYGRADLE_SPEC_OUT=str(out), LAZYGRADLE_SPEC_ARGS=json.dumps(args))
    spec = LUA_DIR / "specs" / f"{name}.lua"
    lua = f"dofile([[{LUA_DIR / 'spec.lua'}]]).run([[{spec}]])"
    proc = subprocess.run([*nvim_command(), "--headless", "-c", f"lua {lua}"], cwd=str(cwd), env=env,
                          capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    if not out.exists():
        raise AssertionError(f"spec {name} wrote no result (exit {proc.returncode})\n{proc.stdout}\n{proc.stderr}")
    doc = json.loads(out.read_text())
    if not doc["ok"]:
        raise AssertionError(f"spec {name} failed in Neovim {doc.get('nvim')}:\n{doc['error']}\n"
                             f"notifications: {json.dumps(doc.get('notes'), indent=1)}")
    result = SpecResult(doc.get("facts") or {})
    result.notes = doc.get("notes") or []
    return result
