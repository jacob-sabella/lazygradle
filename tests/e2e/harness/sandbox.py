"""An isolated place to run the real `lazygradle` executable against real Gradle projects.

Nothing here touches the user's ~/.config or ~/.local/state: config, run state and the
policy file live under the sandbox root, and `lazygradle` on the sandbox PATH is a small
wrapper around this checkout.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parents[3]
WRAPPER_SOURCE = REPO_ROOT / "tests" / "fixtures" / "sample-project"
PROJECTS = Path(__file__).resolve().parents[1] / "projects"
WRAPPER_FILES = ("gradlew", "gradlew.bat", "gradle")

# Newest JDK each Gradle line can run on (https://docs.gradle.org/current/userguide/compatibility.html).
_MAX_JAVA = [((9, 0), 25), ((8, 14), 24), ((8, 10), 23), ((8, 8), 22), ((8, 5), 21), ((8, 0), 19), ((7, 6), 19), ((7, 0), 17)]
_MIN_JAVA = [((9, 0), 17), ((0, 0), 8)]


def _version_tuple(version: str) -> tuple:
    return tuple(int(p) for p in re.findall(r"\d+", version)[:2])


def java_range(gradle_version: str) -> tuple[int, int]:
    """(min, max) JDK major versions that can run this Gradle version."""
    v = _version_tuple(gradle_version)
    high = next((j for floor, j in _MAX_JAVA if v >= floor), 11)
    low = next(j for floor, j in _MIN_JAVA if v >= floor)
    return low, high


def java_major(java_home: Path) -> Optional[int]:
    release = java_home / "release"
    try:
        match = re.search(r'JAVA_VERSION="(\d+)(?:\.(\d+))?', release.read_text())
    except OSError:
        return None
    if not match:
        return None
    major = int(match.group(1))
    return int(match.group(2)) if major == 1 and match.group(2) else major


def installed_jdks() -> Dict[int, Path]:
    """JDKs on this machine by major version: $JAVA_HOME, $JAVA_HOME_<N>_X64 (GitHub runners), /usr/lib/jvm."""
    candidates: List[Path] = []
    for key, value in os.environ.items():
        if key == "JAVA_HOME" or re.fullmatch(r"JAVA_HOME_\d+_\w+", key):
            candidates.append(Path(value))
    for base in (Path("/usr/lib/jvm"), Path("/Library/Java/JavaVirtualMachines")):
        if base.is_dir():
            candidates += sorted(base.iterdir())
    found: Dict[int, Path] = {}
    for home in candidates:
        home = home / "Contents" / "Home" if (home / "Contents" / "Home").is_dir() else home
        major = java_major(home)
        if major and (home / "bin" / "java").exists():
            found.setdefault(major, home.resolve())
    return found


def java_home_for(gradle_version: str) -> Optional[Path]:
    """The newest installed JDK that can run `gradle_version`, or None."""
    low, high = java_range(gradle_version)
    usable = {m: p for m, p in installed_jdks().items() if low <= m <= high}
    return usable[max(usable)] if usable else None


def wrapper_version(project: Path) -> str:
    props = (project / "gradle" / "wrapper" / "gradle-wrapper.properties").read_text()
    return re.search(r"gradle-([\d.]+)-", props).group(1)


def set_wrapper_version(project: Path, version: str) -> None:
    props = project / "gradle" / "wrapper" / "gradle-wrapper.properties"
    props.write_text(re.sub(r"gradle-[\d.]+-(bin|all)\.zip", f"gradle-{version}-bin.zip", props.read_text()))


def distribution_cached(version: str) -> bool:
    dists = Path(os.environ.get("GRADLE_USER_HOME", Path.home() / ".gradle")) / "wrapper" / "dists"
    return any(dists.glob(f"gradle-{version}-bin/*/gradle-{version}/bin/gradle"))


def online_allowed() -> bool:
    """Set LAZYGRADLE_E2E_ONLINE=1 (CI does) to let the wrapper download Gradle distributions
    that are not in ~/.gradle yet. Without it, those versions are skipped."""
    return os.environ.get("LAZYGRADLE_E2E_ONLINE") == "1"


@dataclass
class Sandbox:
    root: Path
    env: Dict[str, str] = field(default_factory=dict)

    @classmethod
    def create(cls, root: Path) -> "Sandbox":
        box = cls(root)
        for name in ("config", "state", "bin", "work"):
            (root / name).mkdir(parents=True, exist_ok=True)
        launcher = root / "bin" / "lazygradle"
        launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{REPO_ROOT / "app.py"}" "$@"\n')
        launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        env = dict(os.environ)
        env.update(
            LAZYGRADLE_CONFIG_DIR=str(root / "config"),
            LAZYGRADLE_STATE_DIR=str(root / "state"),
            LAZYGRADLE_POLICY=str(root / "policy.json"),
            PATH=f"{root / 'bin'}{os.pathsep}{env.get('PATH', '')}",
            TERM="xterm-256color",
            COLORTERM="truecolor",
        )
        for noisy in ("NVIM", "NVIM_LISTEN_ADDRESS", "TMUX", "TMUX_PANE", "LAZYGRADLE_EDITOR_CMD", "LAZYGRADLE_MCP_PROJECT"):
            env.pop(noisy, None)
        java = java_home_for(wrapper_version(WRAPPER_SOURCE))
        if java:
            env["JAVA_HOME"] = str(java)
        box.env = env
        return box

    @property
    def lazygradle(self) -> str:
        return str(self.root / "bin" / "lazygradle")

    @property
    def state_dir(self) -> Path:
        return self.root / "state"

    def project(self, name: str = "orders-service", *, broken: bool = False, gradle: Optional[str] = None) -> Path:
        """A fresh copy of the demo project. `broken` swaps in a Calc.java with two compile errors."""
        dest = self.root / "work" / name
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(PROJECTS / "demo", dest)
        for item in WRAPPER_FILES:
            src = WRAPPER_SOURCE / item
            shutil.copytree(src, dest / item) if src.is_dir() else shutil.copy2(src, dest / item)
        if broken:
            shutil.copytree(PROJECTS / "broken", dest, dirs_exist_ok=True)
        if gradle:
            set_wrapper_version(dest, gradle)
        return dest

    def run(self, *argv: str, cwd: Optional[Path] = None, timeout: float = 300,
            env: Optional[Dict[str, str]] = None, input: Optional[str] = None) -> subprocess.CompletedProcess:
        """Run the `lazygradle` launcher with the sandbox environment."""
        return subprocess.run([self.lazygradle, *argv], cwd=str(cwd or self.root / "work"), env=env or self.env,
                              capture_output=True, text=True, timeout=timeout, input=input,
                              stdin=None if input is not None else subprocess.DEVNULL)

    def gradle(self, project: Path, *argv: str, timeout: float = 600) -> subprocess.CompletedProcess:
        return subprocess.run(["./gradlew", *argv], cwd=str(project), env=self.env,
                              capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)

    def stop_daemons(self, projects: Sequence[Path]) -> None:
        for project in projects:
            try:
                self.gradle(project, "--stop", timeout=60)
            except (OSError, subprocess.SubprocessError):
                pass
