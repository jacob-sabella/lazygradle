#!/usr/bin/env bash
# End-to-end suite: real Gradle, real Neovim, a real terminal (tmux).
#
#   scripts/e2e.sh                      run every scenario
#   scripts/e2e.sh --capture            also write screenshots + videos to screenshots/e2e/
#   scripts/e2e.sh --capture DIR        ... to DIR
#   scripts/e2e.sh -k float             anything else goes to pytest
#
# Environment:
#   LAZYGRADLE_E2E_STRICT=1   a missing tool (JDK, tmux, nvim) fails instead of skipping
#   LAZYGRADLE_E2E_ONLINE=1   let the wrapper download Gradle versions not yet in ~/.gradle
#   LAZYGRADLE_E2E_OFFLINE=1  run Gradle offline (the JUnit jars must already be cached)
#   LAZYGRADLE_E2E_FORMATS    capture formats, default svg,png,gif (mp4 is also available)

set -euo pipefail
cd "$(dirname "$0")/.."

python="python"
[ -x venv/bin/python ] && python="venv/bin/python"

args=()
while [ $# -gt 0 ]; do
  case "$1" in
    --capture)
      dir="screenshots/e2e"
      if [ $# -gt 1 ] && [[ "$2" != -* ]]; then dir="$2"; shift; fi
      args+=("--e2e-capture" "$dir")
      ;;
    *) args+=("$1") ;;
  esac
  shift
done

for tool in tmux nvim java; do
  command -v "$tool" >/dev/null || echo "note: $tool not found; the tests that need it will be skipped" >&2
done

exec "$python" -m pytest tests/e2e -m e2e -rs "${args[@]}"
