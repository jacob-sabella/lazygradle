"""A real terminal for end-to-end scenarios, backed by a private tmux server.

tmux gives us a pty with a fixed size, key input, and the rendered screen both as plain
text (for assertions) and with colours (for screenshots and videos). Each Terminal owns
its own tmux server and socket, so it never sees the user's sessions or config.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Pattern, Sequence, Tuple, Union

Frame = Tuple[float, str, Tuple[int, int, bool]]  # (seconds since start, ansi screen, (cursor x, y, visible))


class TerminalTimeout(AssertionError):
    pass


class Terminal:
    def __init__(self, socket_dir: Path, env: Dict[str, str], cols: int = 120, rows: int = 34,
                 name: str = "lazygradle-e2e"):
        if not shutil.which("tmux"):
            raise RuntimeError("tmux is required for terminal scenarios")
        self.socket = str(Path(socket_dir) / f"{name}.sock")
        self.env = dict(env)
        self.cols, self.rows = cols, rows
        self.frames: List[Frame] = []
        self._recording: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._started_at = 0.0

    # ------------------------------------------------------------------ lifecycle

    def _tmux(self, *args: str, check: bool = True) -> str:
        proc = subprocess.run(["tmux", "-S", self.socket, "-f", "/dev/null", *args],
                              env=self.env, capture_output=True, text=True, timeout=20)
        if check and proc.returncode != 0:
            raise RuntimeError(f"tmux {' '.join(args)}: {proc.stderr.strip()}")
        return proc.stdout

    def start(self, command: Sequence[str], cwd: Path) -> "Terminal":
        self._tmux("new-session", "-d", "-s", "main", "-x", str(self.cols), "-y", str(self.rows),
                   "-c", str(cwd), "--", *command)
        for option in (("status", "off"), ("escape-time", "0"), ("remain-on-exit", "on"),
                       ("default-terminal", "tmux-256color")):
            self._tmux("set-option", "-g", *option)
        self._tmux("set-option", "-ga", "terminal-features", ",*:RGB")
        self._started_at = time.monotonic()
        return self

    def close(self) -> None:
        self.stop_recording()
        self._tmux("kill-server", check=False)

    def __enter__(self) -> "Terminal":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @property
    def exited(self) -> bool:
        return self._tmux("display-message", "-p", "-t", "main", "#{pane_dead}", check=False).strip() == "1"

    # ------------------------------------------------------------------ input

    def press(self, *keys: str, delay: float = 0.05) -> None:
        """Send named keys, tmux style: 'Enter', 'Escape', 'C-l', 'F5', 'Down', or a single character."""
        for key in keys:
            self._tmux("send-keys", "-t", "main", key)
            time.sleep(delay)

    def type(self, text: str, delay: float = 0.0) -> None:
        """Type literal text. A per-character `delay` makes it look typed in recordings."""
        if delay <= 0:
            self._tmux("send-keys", "-t", "main", "-l", "--", text)
            return
        for char in text:
            # A lone ";" is tmux's command separator, even after "--".
            self._tmux("send-keys", "-t", "main", "-l", "--", "\\;" if char == ";" else char)
            time.sleep(delay)

    # ------------------------------------------------------------------ reading the screen

    def screen(self) -> str:
        return self._tmux("capture-pane", "-p", "-t", "main")

    def ansi(self) -> str:
        return self._tmux("capture-pane", "-p", "-e", "-N", "-t", "main")

    def cursor(self) -> Tuple[int, int, bool]:
        x, y, visible = self._tmux("display-message", "-p", "-t", "main",
                                   "#{cursor_x} #{cursor_y} #{cursor_flag}").split()
        return int(x), int(y), visible == "1"

    def wait_for(self, expected: Union[str, Pattern[str], Callable[[str], bool]], timeout: float = 30,
                 what: Optional[str] = None) -> str:
        """Wait until the screen contains `expected` (substring, regex or predicate). Returns the screen."""
        deadline = time.monotonic() + timeout
        screen = ""
        while time.monotonic() < deadline:
            screen = self.screen()
            if callable(expected):
                hit = expected(screen)
            elif isinstance(expected, re.Pattern):
                hit = expected.search(screen) is not None
            else:
                hit = expected in screen
            if hit:
                return screen
            time.sleep(0.1)
        label = what or (expected.pattern if isinstance(expected, re.Pattern) else str(expected))
        raise TerminalTimeout(f"timed out after {timeout}s waiting for {label!r}; screen was:\n{screen}")

    def wait_gone(self, text: str, timeout: float = 30) -> str:
        return self.wait_for(lambda s: text not in s, timeout, what=f"{text} to disappear")

    def settle(self, quiet: float = 0.4, timeout: float = 10) -> str:
        """Wait until the screen has not changed for `quiet` seconds."""
        deadline = time.monotonic() + timeout
        last, since = self.screen(), time.monotonic()
        while time.monotonic() < deadline:
            time.sleep(0.1)
            now = self.screen()
            if now != last:
                last, since = now, time.monotonic()
            elif time.monotonic() - since >= quiet:
                break
        return last

    def hold(self, seconds: float) -> None:
        """Pause so a recording lingers on the current screen. Skipped when not recording."""
        if self._recording:
            time.sleep(seconds)

    # ------------------------------------------------------------------ recording

    def snapshot(self) -> Frame:
        return (time.monotonic() - self._started_at, self.ansi(), self.cursor())

    def start_recording(self, fps: float = 10) -> None:
        if self._recording:
            return
        self._stop.clear()

        def loop() -> None:
            while not self._stop.is_set():
                try:
                    frame = self.snapshot()
                except Exception:
                    break
                if not self.frames or self.frames[-1][1:] != frame[1:]:
                    self.frames.append(frame)
                self._stop.wait(1 / fps)

        self._recording = threading.Thread(target=loop, daemon=True)
        self._recording.start()

    def stop_recording(self) -> List[Frame]:
        if self._recording:
            self._stop.set()
            self._recording.join(timeout=5)
            self._recording = None
            try:
                self.frames.append(self.snapshot())  # marks the end time of the last frame
            except Exception:
                pass
        return self.frames
