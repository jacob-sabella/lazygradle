"""A scenario's terminal plus its captures.

Scenarios call `scene.shot("name")` at the moments worth a screenshot. In a normal test
run that only checks the screen can be read; with `--e2e-capture DIR` it also writes the
screenshot, and the whole scenario is saved as a video when it ends.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Sequence

from .capture import Recorder
from .term import Terminal


class Scene:
    def __init__(self, name: str, terminal: Terminal, title: str, capture_dir: Optional[Path],
                 formats: Sequence[str]):
        self.name = name
        self.term = terminal
        self.title = title
        self.shots: Dict[str, str] = {}
        self.recorder = Recorder(capture_dir, terminal.cols, terminal.rows, formats=formats) if capture_dir else None
        if self.recorder:
            terminal.start_recording()

    def __getattr__(self, attr: str):
        return getattr(self.term, attr)

    def shot(self, name: str) -> str:
        """Record a screenshot named `<scenario>-<name>` and return the screen text."""
        self.term.settle()
        frame = self.term.snapshot()
        self.shots[name] = self.term.screen()
        if self.recorder:
            self.recorder.screenshot(f"{self.name}-{name}", frame, self.title)
            self.term.hold(1.2)
        return self.shots[name]

    def finish(self) -> List[Path]:
        frames = self.term.stop_recording()
        try:
            if self.recorder:
                self.recorder.video(self.name, frames, self.title)
                return self.recorder.written
            return []
        finally:
            self.term.close()
