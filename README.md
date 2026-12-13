<a id="readme-top"></a>

[![Contributors][contributors-shield]][contributors-url]
[![Forks][forks-shield]][forks-url]
[![Stargazers][stars-shield]][stars-url]
[![Issues][issues-shield]][issues-url]
[![MIT License][license-shield]][license-url]
[![PyPI Downloads](https://static.pepy.tech/personalized-badge/lazygradle?period=total&units=INTERNATIONAL_SYSTEM&left_color=BLACK&right_color=GREEN&left_text=downloads)](https://pepy.tech/projects/lazygradle)

# lazygradle

`lazygradle` is a Textual-based TUI for browsing Gradle tasks, running them quickly, and reviewing task output without leaving the terminal. The same engine is available as a [headless CLI](#headless-cli) with JSON output, an [MCP server](#using-from-ai-agents-mcp) for AI agents, and a [Neovim plugin](#neovim).

![lazygradle demo: search for a task, run it, yank lines from its output, and re-run it with parameters](screenshots/readme/demo.gif)

It is built for the workflow of:

- keeping multiple Gradle projects cached and switchable
- searching a large task list quickly
- running tasks with or without saved parameter sets
- reviewing recent task history and output in a dedicated task manager tab
- staying mostly keyboard-driven
- jumping from a compile error or failed test to the line that caused it

## Screenshots

### Current Setup

![Current Setup](screenshots/readme/current-setup-overview.svg)

Browse available tasks, search with `/`, inspect task details, and run tasks or saved configurations from the same screen.

### Task Manager

![Task Manager](screenshots/readme/task-manager-output.svg)

Review task history on the left and inspect structured output on the right with vim-style motions, visual selection, yanking, and pane-focused navigation.

### Run With Parameters

![Run Task With Parameters](screenshots/readme/run-task-with-parameters.svg)

Launch tasks with custom CLI flags and environment variables, then save those inputs as reusable configurations.

### Keys Guide

![Keys Guide](screenshots/readme/keys-guide.svg)

The command palette includes a contextual keys guide that explains global controls plus tab- and pane-specific actions.

### Inside Neovim

![The TUI in a Neovim float: run a failing task, press o, and the error opens in the editor behind it](screenshots/readme/e2e/nvim-float-to-open-location.gif)

`:LazyGradle` opens the TUI in a floating terminal. Press `o` on a failed run and the float hides while the file opens at the failing line and column. More in [Neovim](#neovim).

### From a shell

![The CLI in a shell: list tasks, print only the errors of a failed build, and answer the policy prompt](screenshots/readme/e2e/cli-in-a-shell.gif)

The [headless CLI](#headless-cli) runs the same tasks without the TUI and can print results as JSON.

## Highlights

- Multi-project support with cached Gradle metadata
- Fast task search and keyboard-first task execution
- Saved task configurations with parameters and environment variables
- Recent task history with re-run support
- Dedicated Task Manager tab for output review
- Vim-style Task Output navigation, visual selection, and yank support
- Contextual key guide from the command palette
- Headless CLI with JSON output for scripts
- Compile errors and test failures parsed into file, line and column
- Run history shared by the TUI, the CLI, the MCP server and Neovim
- MCP server for AI agents, with a safety policy for tasks such as `publish`
- Neovim plugin with a floating TUI, quickfix, diagnostics and a statusline component
- Optional JSONL build events from a Gradle init script
- Optional file logging via environment variable

## Installation

### pip

```sh
pip install lazygradle
```

Run it with:

```sh
lazygradle
```

`lazygradle --project DIR` opens the TUI on that project and adds it to your saved projects if it is new. `DIR` can be any directory inside the project.

### From source

```sh
git clone https://github.com/jacob-sabella/lazygradle.git
cd lazygradle
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

## Requirements

- Python 3.13+
- A Gradle project
- Either a working `gradlew` wrapper in the project or `gradle` available on `PATH`
- Neovim 0.10+ for the plugin (optional)

## Quick start

1. Launch `lazygradle`.
2. Press `p` to open the project chooser.
3. Add or select a Gradle project.
4. Use `/` to focus task search on the Current Setup tab.
5. Press `r` to run the highlighted task or `R` to run it with parameters.
6. Press `2` to open Task Manager and inspect recent runs and output.

## Keyboard workflow

### Global

- `1` / `2` switch between tabs
- `p` opens the project chooser
- `Ctrl+h/j/k/l` moves between panes in the active tab
- `Ctrl+Arrow` keys do the same pane movement if you prefer arrows

### Current Setup

- `/` focuses the task search input
- `Enter` in search jumps to the first result
- `r` runs the selected task
- `R` runs the selected task with parameters
- `F5` refreshes the task list

### Task Output

- `j` / `k` or arrow up/down move the cursor line
- `h` / `l` or arrow left/right scroll horizontally
- `gg`, `G`, `Ctrl+d`, `Ctrl+u`, `0`, `$` work as expected
- `v` toggles visual mode
- mouse drag also enters visual selection
- `y` yanks the current visual selection
- `yy` yanks the current line
- `+` / `-` adjusts readability zoom for the output pane

### Task Manager

- `o` opens a failure location from the selected run in your editor (see [Open in editor from the TUI](#open-in-editor-from-the-tui))
- `c` cancels the selected running task
- `C` clears the history

## Headless CLI

Every TUI feature that matters to scripts has a headless subcommand. Without a subcommand, `lazygradle` launches the TUI.

![lazygradle run with --errors-only printing two compile errors as file:line:column](screenshots/readme/e2e/cli-in-a-shell-errors-only.png)

| Command | What it does |
| --- | --- |
| `lazygradle projects` | List configured projects |
| `lazygradle tasks [--refresh] [--filter SUBSTR]` | List tasks (cached; `--refresh` asks Gradle) |
| `lazygradle describe [--refresh]` | Static description of the project (modules, DSL, wrapper) |
| `lazygradle saved` | List saved run configurations |
| `lazygradle history [--limit N]` | List recent runs of the project |
| `lazygradle run TASK [options] -- [gradle args]` | Run a Gradle task |
| `lazygradle test --file PATH [--method NAME \| --line N] [options]` | Run the tests in one source file, method or line |
| `lazygradle status RUN_ID` | Show one run |
| `lazygradle output RUN_ID [--tail N]` | Print a run's output |
| `lazygradle failures [RUN_ID]` | Structured failures of a run (default: latest) |
| `lazygradle cancel RUN_ID` | Cancel a running run |
| `lazygradle mcp` | Serve the MCP server on stdio |

Global options (also accepted after the subcommand): `--project DIR` and `--json`. Without `--project`, the Gradle root above the current directory is used, then the project selected in the TUI. `--version` prints the version.

`run` and `test` share these options:

- `--saved ID_OR_LABEL` (`run` only) uses a saved configuration's args and env
- `--events` streams init-script events as JSONL on stdout
- `--tail N` shows only the last N output lines (JSON `output_tail` defaults to 50)
- `--errors-only` prints only compile errors, test failures and what went wrong
- `--quiet` prints only the summary on success, structured failures on failure
- `--dry-run` prints the command and the policy decision and runs nothing
- `--yes` accepts runs the [policy](#policy-file) marks as needing confirmation; on a terminal, `run` asks `[y/N]` instead of exiting
- `--background` starts the run detached and prints the run id

Gradle arguments go after `--`:

```sh
lazygradle run build -- -Pfoo=1
lazygradle --json test --file src/test/java/com/acme/FooTest.java --line 42
```

With `--json`, stdout carries exactly one JSON document and diagnostics go to stderr. Errors, including usage errors, print `{"error": "...", "exit_code": N}`.

### Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Success |
| 1 | The build failed, or an operational failure (unknown run id, Gradle could not list tasks, cancel failed) |
| 2 | Usage error, project not found, or invalid test target |
| 3 | Run denied by policy |
| 4 | Run needs confirmation (pass `--yes`) |
| 130 | Run cancelled (Ctrl-C, SIGTERM, SIGHUP or `cancel`) |
| 141 | stdout was closed early (broken pipe) |

A failed build always exits 1. Gradle's own exit code is the `exit_code` field of the JSON result, so it cannot be mistaken for 3, 4 or 130.

### Build events

`run --events` and `test --events` print one JSON object per line while the build runs: `run_started`, `build_started`, `task_started`, `task_finished` (with `outcome` and `duration_ms`), `build_finished`, then a final `result` line with the same content as `--json`. The events come from a Gradle init script that `lazygradle` passes with `-I`, so the project itself is not changed. The end-to-end suite runs this on Gradle 8.10, 8.13 and 9.8.

```sh
lazygradle run build --events | jq -c 'select(.event == "task_finished")'
```

### Run history

Every run is recorded, whether it started in the TUI, the CLI, the MCP server or Neovim. `history`, `status`, `output` and `failures` read those records, so you can start a build in the TUI and ask for its failures from a script. Records live in `~/.local/state/lazygradle/runs` (honours `XDG_STATE_HOME`; `LAZYGRADLE_STATE_DIR` overrides the path), and the newest 200 are kept.

### Failures JSON

`lazygradle --json failures` returns the run and its parsed failures. Compile errors from javac, kotlinc and groovyc carry file, line and column. Test failures are read from the JUnit XML reports when present and carry the source location of the failing assertion.

```json
{
  "run_id": "...",
  "task": "compileJava",
  "status": "failed",
  "exit_code": 1,
  "failures": {
    "success": false,
    "failed_tasks": [":compileJava"],
    "what_went_wrong": "Execution failed for task ':compileJava'.\n> Compilation failed; see the compiler error output for details.",
    "compile_errors": [
      {"file": "src/main/java/A.java", "line": 3, "column": 3,
       "severity": "error", "message": "cannot find symbol", "tool": "javac"}
    ],
    "test_failures": [],
    "tests": null,
    "build_time": "1s",
    "summary": "BUILD FAILED in 1s: 1 compile error; failed: :compileJava",
    "truncated": false
  }
}
```

## Using from AI agents (MCP)

`lazygradle mcp` is a dependency-free MCP server over stdio. It lets an agent list tasks, run builds and tests, and read structured failures without parsing console output. Install `lazygradle` first so the command is on `PATH`.

Register it with Claude Code:

```sh
claude mcp add lazygradle -- lazygradle mcp
```

Or add it to any MCP client that takes a JSON config:

```json
{
  "mcpServers": {
    "lazygradle": {
      "command": "lazygradle",
      "args": ["mcp"]
    }
  }
}
```

To pin a default project, use `lazygradle --project /path/to/project mcp` (sets `LAZYGRADLE_MCP_PROJECT`). Every tool also takes an optional `project` argument.

### Tools

| Tool | Purpose |
| --- | --- |
| `list_projects` | Configured projects and the default project |
| `list_tasks` | Tasks of a project, with optional `filter` and `refresh` |
| `describe_project` | Project structure without running Gradle |
| `resolve_test` | Which test task and arguments run the tests in one file |
| `run_task` | Run a Gradle task, optionally waiting (`wait_seconds`) for the result |
| `run_test` | Run the tests in one file (optionally one method) |
| `get_run_status` | Status of a run |
| `get_run_output` | Console output of a run, with `tail` and `grep` |
| `get_failures` | Structured failures of a run |
| `list_runs` | Recent runs, newest first |
| `cancel_run` | Cancel a running run |
| `list_saved_executions` | Saved run configurations of a project |

`run_task` and `run_test` return a `run_id` and, if the run finishes within `wait_seconds`, the status and structured failures. Runs still going when the MCP client disconnects are cancelled.

### Policy file

Unattended runs are checked against a safety policy. Rules are glob patterns on task names, in a JSON file with three lists:

```json
{
  "deny": ["clean*"],
  "confirm": ["bootRun"],
  "allow": ["publishToMavenLocal"]
}
```

The user file is `~/.config/lazygradle/policy.json` (honours `XDG_CONFIG_HOME`; `LAZYGRADLE_POLICY` overrides the path). A project can add rules under the `"policy"` key of `<project>/.lazygradle.json`:

```json
{ "policy": { "deny": ["deploy*"] } }
```

A task matching `deny` is refused: `run` exits 3 with status `denied`. A task matching `confirm` needs approval. On a terminal the CLI asks `[y/N]`; otherwise it exits 4 with status `confirmation_required` until you pass `--yes`. Over MCP the call fails with an explanation, and the agent should ask you, then repeat the call with `confirm: true`. In Neovim you get a confirm dialog. A task matching `allow` runs without asking.

Built-in confirm rules cover `publish*`, `upload*`, `deploy*`, `release*`, `uninstall*` and `wrapper`. Android variants such as `assembleRelease` are not affected. Arguments that look like credentials (names containing `password`, `token` or `secret`) also need confirmation.

Precedence is deny (any source) over user allow, over built-in and user confirm, over project allow, over project confirm. A project file can tighten the policy but cannot loosen it.

Every task Gradle would run is checked: the task, bare words in the arguments, and abbreviated names (`pTML`), which are expanded against the project's task list. Options that change the project, init scripts or Gradle home (`-p`, `-I`, `-g`, `-c`, `-b` and their long forms) are always refused. The first `run` or `test` in a project with no cached task list calls `./gradlew tasks --all` once, which also adds the project to your saved projects. If Gradle cannot list the tasks, a name that no rule mentions needs confirmation, because it might abbreviate a guarded task.

If a policy file exists but cannot be read (invalid JSON, or a rule list that is not a list of strings), every run is denied until you fix or remove it. Unknown keys only produce a warning.

Use `--dry-run` to see the decision for a command without running it. A dry run never calls Gradle and never changes your saved projects, so in a project with no cached task list it matches names literally and says so in the reason.

## Neovim

The repo is also a Neovim plugin (Neovim 0.10+). It shells out to the `lazygradle` CLI, so install the Python package too (`pip install lazygradle`).

![:LazyGradleRun compileJava with two errors in the quickfix window and as inline diagnostics](screenshots/readme/e2e/nvim-run-to-quickfix-quickfix.png)

`:LazyGradleRun` puts compile errors and test failures in the quickfix list and shows them as diagnostics. The cursor stays in the window you were editing.

With lazy.nvim:

```lua
{
  "jacob-sabella/lazygradle",
  cmd = {
    "LazyGradle", "LazyGradleRun", "LazyGradleTasks", "LazyGradleTestNearest",
    "LazyGradleTestFile", "LazyGradleLast", "LazyGradleCancel",
    "LazyGradleOutput", "LazyGradleFailures",
  },
  opts = {
    keymap = "<leader>gg",
  },
}
```

### Commands

| Command | What it does |
| --- | --- |
| `:LazyGradle` | Toggle the TUI in a floating terminal (`q` in normal mode hides it) |
| `:LazyGradleRun {task} [args...]` | Run a task; failures fill quickfix and diagnostics |
| `:LazyGradleTasks` | Pick a saved configuration, recent task or any task |
| `:LazyGradleTestNearest` | Run the test under the cursor |
| `:LazyGradleTestFile` | Run the tests in the current file |
| `:LazyGradleLast` | Re-run the last invocation |
| `:LazyGradleCancel` | Cancel the running invocation |
| `:LazyGradleOutput` | Open the last run's output in a scratch buffer |
| `:LazyGradleFailures` | Reload quickfix and diagnostics from the latest run |

### Running tests

![Run the test under the cursor, fix the assertion, and re-run it with :LazyGradleLast](screenshots/readme/e2e/nvim-red-green-test-loop.gif)

`:LazyGradleTestNearest` finds the Gradle module, test task and class for the current file and runs the method under the cursor. A failed assertion lands in quickfix at its line. `:LazyGradleLast` runs the same test again, and the quickfix window closes once it passes.

### Task picker

`:LazyGradleTasks` uses `vim.ui.select`, so it shows up in Telescope, fzf-lua or snacks if one of them has replaced the built-in picker. Saved configurations and recent tasks are listed first.

![The built-in vim.ui.select picker listing recent tasks and all Gradle tasks](screenshots/readme/e2e/nvim-task-picker-picker.png)

### Setup options

`setup()` is optional. Defaults:

```lua
require("lazygradle").setup({
  executable = "lazygradle",
  float = { width = 0.9, height = 0.9, border = "rounded" }, -- fraction of the editor, or cells when > 1
  keymap = nil,                    -- e.g. "<leader>gg" to toggle the TUI
  diagnostics = true,              -- publish failures with vim.diagnostic
  quickfix = { open_on_failure = true },
  notify = true,                   -- progress and summary notifications
  treesitter = false,              -- find the test method with Treesitter instead of --line
})
```

### Statusline

`require("lazygradle").statusline()` returns `gradle: idle`, `gradle: running {task}`, `gradle: ok`, `gradle: {n} failed`, `gradle: failed` or `gradle: cancelled`. For lualine:

```lua
sections = { lualine_x = { require("lazygradle").statusline } }
```

### Health check

`:checkhealth lazygradle` checks the Neovim version, the executable, `lazygradle --version`, the JSON CLI and the project root of the current buffer. Full help is in `:help lazygradle`.

### Open in editor from the TUI

In the Task Manager, press `o` to open a failure location in your editor. If the run has more than one, a list lets you pick.

![The location list after pressing o on a run with two compile errors](screenshots/readme/e2e/nvim-float-to-open-location-pick-location.png)

Inside Neovim (the `:LazyGradle` float sets `$NVIM`), the float hides and the file opens at the right line and column in a normal window. The TUI keeps running, and `:LazyGradle` brings it back. Outside Neovim, set `LAZYGRADLE_EDITOR_CMD` to a command template with `{file}`, `{line}` and `{col}` placeholders, for example:

```sh
LAZYGRADLE_EDITOR_CMD='code --goto {file}:{line}:{col}' lazygradle
```

## Logging

Logging is disabled by default.

Enable it by setting `LAZYGRADLE_LOG_FILE`:

```sh
LAZYGRADLE_LOG_FILE=1 lazygradle
```

That writes to `lazygradleapp.log` in the current directory. You can also provide an explicit path:

```sh
LAZYGRADLE_LOG_FILE=~/.local/state/lazygradle/app.log lazygradle
```

`LAZYGRADLE_LOG_LEVEL` is also supported. When logging is enabled, it defaults to `DEBUG`.

## Configuration

Project state is stored in:

```text
~/.config/lazygradle/gradle_cache.json
```

That cache includes saved projects, recent task history, saved run configurations, theme selection, and Task Output settings. `LAZYGRADLE_CONFIG_DIR` moves it.

Other files:

| Path | Holds | Override |
| --- | --- | --- |
| `~/.local/state/lazygradle/runs` | Run records and output logs | `LAZYGRADLE_STATE_DIR` |
| `~/.config/lazygradle/policy.json` | Your [policy](#policy-file) | `LAZYGRADLE_POLICY` |
| `<project>/.lazygradle.json` | Per-project policy rules | |

## Contributing

Issues and pull requests are welcome.

If you want to contribute:

1. Fork the repository
2. Create a feature branch
3. Make the change
4. Open a pull request

### Tests

`python -m pytest` runs the unit and integration suite. It needs a JDK that the fixture's Gradle 8.10 wrapper can run (17 to 23). If your default Java is newer, the suite picks a suitable one from `/usr/lib/jvm` or `$JAVA_HOME_<N>_X64`.

`scripts/e2e.sh` runs the end-to-end suite in `tests/e2e/`. It drives the real `lazygradle` executable against real Gradle builds and JUnit tests, talks to the MCP server over stdio, runs every plugin command in a real Neovim, and uses tmux to operate the TUI, the plugin and the CLI in a real terminal. Tests whose tools are missing are skipped. [tests/e2e/README.md](tests/e2e/README.md) has the details.

### Screenshots and videos

The terminal scenarios in the end-to-end suite also produce the Neovim and CLI images in this README:

```sh
scripts/e2e.sh --capture screenshots/readme/e2e -k terminal_scenarios
```

Each `scene.shot("name")` call in `tests/e2e/test_terminal_scenarios.py` writes an SVG and a PNG, and each scenario is recorded as a GIF. PNG needs `chromium`, and GIF needs `ffmpeg` as well. A capture run is a test run: if the app stops doing what a scenario expects, the run fails before it can write a stale screenshot.

The TUI screenshots at the top and `demo.gif` come from `scripts/capture_readme_screenshots.py`, which drives the app with simulated task output and does not need Gradle.

## License

Distributed under the MIT License. See [LICENSE](LICENSE).

## Acknowledgments

- [Textual](https://textual.textualize.io/)
- [Rich](https://github.com/Textualize/rich)
- [Shields.io](https://shields.io/)

[contributors-shield]: https://img.shields.io/github/contributors/jacob-sabella/lazygradle.svg?style=for-the-badge
[contributors-url]: https://github.com/jacob-sabella/lazygradle/graphs/contributors
[forks-shield]: https://img.shields.io/github/forks/jacob-sabella/lazygradle.svg?style=for-the-badge
[forks-url]: https://github.com/jacob-sabella/lazygradle/network/members
[stars-shield]: https://img.shields.io/github/stars/jacob-sabella/lazygradle.svg?style=for-the-badge
[stars-url]: https://github.com/jacob-sabella/lazygradle/stargazers
[issues-shield]: https://img.shields.io/github/issues/jacob-sabella/lazygradle.svg?style=for-the-badge
[issues-url]: https://github.com/jacob-sabella/lazygradle/issues
[license-shield]: https://img.shields.io/github/license/jacob-sabella/lazygradle.svg?style=for-the-badge
[license-url]: https://github.com/jacob-sabella/lazygradle/blob/main/LICENSE
