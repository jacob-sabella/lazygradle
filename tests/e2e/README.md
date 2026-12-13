# End-to-end suite

Everything here runs the real thing: the `lazygradle` executable, real Gradle builds, a real Neovim and a real terminal. Nothing touches your `~/.config/lazygradle` or `~/.local/state/lazygradle`; each test gets a sandbox with its own config, run state and policy file.

```sh
scripts/e2e.sh                 # run every scenario
scripts/e2e.sh -k float        # extra arguments go to pytest
scripts/e2e.sh --capture       # also write screenshots and videos to screenshots/e2e/
scripts/e2e.sh --capture DIR   # ... to DIR
```

The suite is excluded from a plain `python -m pytest`; `-m e2e` selects it.

## What it needs

| Tool | Used for | Without it |
|---|---|---|
| JDK 17 to 23 | every test (the wrapper is Gradle 8.10) | everything is skipped |
| `tmux` | terminal scenarios | those are skipped |
| `nvim` 0.10+ | plugin specs and Neovim scenarios | those are skipped |
| `chromium`, `ffmpeg` | PNG and GIF/MP4 captures | SVGs are still written |

Set `LAZYGRADLE_E2E_STRICT=1` to turn a missing tool into a failure, as CI does. The first run downloads JUnit from Maven Central; after that `LAZYGRADLE_E2E_OFFLINE=1` runs Gradle offline.

## What it covers

| File | Covers |
|---|---|
| `test_cli_tour.py` | every headless subcommand: JSON shapes, exit codes, output modes, `--events`, real JUnit through `test --file`, policy confirm/deny, background run with status, output and cancel |
| `test_mcp_session.py` | an agent session over MCP stdio: handshake, tool discovery, `run_test` on real JUnit, the confirm flow, cancel, `--project` pinning |
| `test_gradle_versions.py` | the run pipeline and the events init script on Gradle 7.6, 8.5, 8.10, 8.13, 9.0 and 9.8 |
| `test_nvim_plugin.py` | every plugin command in headless Neovim: quickfix, diagnostics, output buffer, test nearest/file, task picker, cancel, policy prompt, float lifecycle (both the `jobstart` and the Neovim 0.10 `termopen` path), `:checkhealth`, behaviour outside a project |
| `test_terminal_scenarios.py` | what a person sees: the TUI alone, Neovim with quickfix, the float with `o` opening the error in the editor behind it, a red-to-green test loop, the task picker, and the CLI in a shell |

A Gradle version in `test_gradle_versions.py` runs when its distribution is already under `~/.gradle/wrapper/dists` and a JDK that can run it is installed. `LAZYGRADLE_E2E_ONLINE=1` lets the wrapper download the missing ones.

## How it is built

- `harness/sandbox.py`: the isolated environment, the `lazygradle` launcher for this checkout, JDK selection, and copies of the demo project in `projects/` (`broken=True` swaps in a `Calc.java` with two compile errors).
- `harness/term.py`: a terminal on a private tmux server. `press`, `type`, `wait_for` and `screen` drive and read it.
- `harness/nvim.py` and `lua/`: `run_spec` runs a Lua spec from `lua/specs/` in headless Neovim. The spec records facts with `S.fact(name, value)` and the Python test asserts on them.
- `harness/capture.py` and `harness/scene.py`: screenshots and videos.

## Screenshots and videos

A terminal scenario calls `scene.shot("name")` at each moment worth showing. In a normal run that only reads the screen. With `--capture`, each shot is written as `<scenario>-<name>.svg` and `.png`, and the whole scenario is recorded and written as `<scenario>.gif`. The scenario name is the test name without `test_`.

To add a capture, add a `scene.shot(...)` to a scenario or write a new scenario in `test_terminal_scenarios.py`; the assertions around it keep the picture honest. `--e2e-formats svg,png,gif,mp4` picks the formats. Long waits such as a Gradle build are shortened in videos, and typing is slowed down so it can be followed.
