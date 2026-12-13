"""Project resolution and shared errors for the headless CLI."""

import os
from pathlib import Path
from typing import Optional

from gradle.paths import project_key

SETTINGS_MARKERS = ("settings.gradle.kts", "settings.gradle")
WRAPPER_MARKERS = ("gradlew", "gradlew.bat")
ROOT_MARKERS = SETTINGS_MARKERS + WRAPPER_MARKERS

# Exit codes shared by every subcommand.
EXIT_OK = 0
EXIT_ERROR = 1  # operational failure (unknown run id, Gradle could not list tasks, ...)
EXIT_USAGE = 2  # bad arguments, project not found, invalid test target
EXIT_DENIED = 3  # policy denied the run
EXIT_CONFIRM = 4  # policy requires confirmation and --yes was not given
EXIT_INTERRUPTED = 130  # run cancelled (Ctrl-C or `cancel`)


class CliError(Exception):
    """An error reported to the user with a specific exit code."""

    def __init__(self, message: str, exit_code: int = EXIT_ERROR):
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code


def find_gradle_root(start: str) -> Optional[str]:
    """The Gradle project that owns ``start``, as a canonical path.

    The nearest directory at or above ``start`` that has a Gradle wrapper wins, because
    that is where ``./gradlew`` can run: from inside ``buildSrc`` or an included build
    this is the outer project. Without any wrapper, the outermost settings file wins.
    """
    path = Path(project_key(start))
    if path.is_file():
        path = path.parent
    outermost_settings = None
    for candidate in (path, *path.parents):
        if any((candidate / name).is_file() for name in WRAPPER_MARKERS):
            return str(candidate)
        if any((candidate / name).is_file() for name in SETTINGS_MARKERS):
            outermost_settings = candidate
    return str(outermost_settings) if outermost_settings else None


def make_manager():
    """Create a GradleManager (honours ``LAZYGRADLE_CONFIG_DIR``) that shares the config
    file with a running TUI: it re-reads the file before each change it makes."""
    from gradle.gradle_manager import GradleManager

    return GradleManager(shared=True)


def resolve_project_dir(explicit: Optional[str], manager=None, cwd: Optional[str] = None) -> str:
    """Return the Gradle root to operate on.

    ``explicit`` (``--project``) is resolved to its Gradle root. Without it, the Gradle root
    above ``cwd`` is used, else the project selected in the config if it still exists (so a
    command started inside one repository never builds a different, TUI-selected one).
    Raises CliError(EXIT_USAGE) when nothing can be found.
    """
    if explicit:
        if not os.path.exists(os.path.expanduser(explicit)):
            raise CliError(f"project directory does not exist: {explicit}", EXIT_USAGE)
        root = find_gradle_root(explicit)
        if root is None:
            raise CliError(
                f"not a Gradle project (no settings.gradle(.kts) or gradlew at or above {explicit})",
                EXIT_USAGE,
            )
        return root

    root = find_gradle_root(cwd or os.getcwd())
    if root is not None:
        return root
    selected = manager.get_selected_project() if manager is not None else None
    if selected and os.path.isdir(selected):
        return project_key(selected)
    raise CliError(
        "no project: pass --project DIR, select one in the TUI, or run inside a Gradle project",
        EXIT_USAGE,
    )
