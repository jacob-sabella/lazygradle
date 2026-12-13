"""One way to name a project directory, shared by the config, the run store and the CLI."""

import os


def project_key(path) -> str:
    """Canonical form of a project directory: absolute, with symlinks resolved.

    The TUI, the CLI, the MCP server and Neovim all key saved configurations and run
    history on this, so a project reached through a symlink is still the same project.
    """
    return os.path.realpath(os.path.expanduser(os.fspath(path)))
