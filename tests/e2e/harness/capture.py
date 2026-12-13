"""Turn terminal frames into screenshots (SVG, PNG) and videos (GIF, MP4).

The SVGs come from Rich, the same renderer Textual uses for the README screenshots, so
captures from the TUI alone and from a real terminal look alike. PNG needs Chromium and
GIF/MP4 need ffmpeg as well; when a tool is missing that output is skipped and reported.
"""

from __future__ import annotations

import io
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from rich.ansi import AnsiDecoder
from rich.console import Console
from rich.terminal_theme import TerminalTheme
from rich.text import Text

from .term import Frame

THEME = TerminalTheme(
    (30, 30, 46), (205, 214, 244),
    [(69, 71, 90), (243, 139, 168), (166, 227, 161), (249, 226, 175), (137, 180, 250), (245, 194, 231), (148, 226, 213), (186, 194, 222)],
    [(88, 91, 112), (243, 139, 168), (166, 227, 161), (249, 226, 175), (137, 180, 250), (245, 194, 231), (148, 226, 213), (166, 173, 200)],
)
MIN_HOLD = 0.08
MAX_HOLD = 2.5


def find_chromium() -> Optional[str]:
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        path = shutil.which(name)
        if path:
            return path
    return None


def render_svg(ansi: str, cols: int, rows: int, title: str = "", cursor: Optional[Tuple[int, int, bool]] = None) -> str:
    """One terminal screen as an SVG. The cursor cell is drawn in reverse video."""
    # tmux carries colours over from one line to the next, so decode the screen as a whole.
    lines = list(AnsiDecoder().decode(ansi))
    lines = (lines + [Text()] * rows)[:rows]
    console = Console(record=True, width=cols, height=rows, file=io.StringIO(), force_terminal=True,
                      color_system="truecolor", legacy_windows=False)
    for y, text in enumerate(lines):
        text.truncate(cols, pad=True)
        if cursor and cursor[2] and cursor[1] == y and cursor[0] < cols:
            text.stylize("reverse", cursor[0], cursor[0] + 1)
        console.print(text, end="" if y == rows - 1 else "\n", overflow="crop", no_wrap=True, soft_wrap=True)
    return console.export_svg(title=title, theme=THEME)


def rasterize(chromium: str, svg: Path, png: Path, width: int) -> None:
    """Render an SVG to PNG with headless Chromium at the SVG's aspect ratio."""
    view_box = svg.read_text().split('viewBox="', 1)[1].split('"', 1)[0].split()
    height = round(width * float(view_box[3]) / float(view_box[2]))
    height += height % 2  # video encoders need even dimensions
    page = svg.with_suffix(".html")
    page.write_text(
        f'<html><body style="margin:0;background:transparent">'
        f'<img src="{svg.name}" width="{width}" height="{height}"></body></html>'
    )
    try:
        subprocess.run(
            [chromium, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-sandbox",
             "--allow-file-access-from-files", "--default-background-color=00000000",
             f"--window-size={width},{height}", f"--screenshot={png}", page.as_uri()],
            check=True, capture_output=True, timeout=120,
        )
    finally:
        page.unlink(missing_ok=True)


def frame_holds(frames: Sequence[Frame]) -> List[Tuple[Frame, float]]:
    """Pair each frame with how long it stayed on screen. Long idle stretches are capped so
    a video does not sit on a Gradle build; the final frame only marks the end time."""
    out = []
    for frame, following in zip(frames, frames[1:]):
        out.append((frame, min(max(following[0] - frame[0], MIN_HOLD), MAX_HOLD)))
    if frames and not out:
        out.append((frames[0], MAX_HOLD))
    elif out:
        out[-1] = (out[-1][0], MAX_HOLD)
    return out


class Recorder:
    """Writes the captures of one scenario under `out_dir`."""

    def __init__(self, out_dir: Path, cols: int, rows: int, width: int = 1400, formats: Sequence[str] = ("svg", "png", "gif")):
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.cols, self.rows, self.width = cols, rows, width
        self.formats = set(formats)
        self.chromium = find_chromium()
        self.ffmpeg = shutil.which("ffmpeg")
        self.written: List[Path] = []
        self.skipped: List[str] = []

    def _slug(self, name: str) -> str:
        return re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-")

    def screenshot(self, name: str, frame: Frame, title: str = "") -> Path:
        svg = self.out_dir / f"{self._slug(name)}.svg"
        svg.write_text(render_svg(frame[1], self.cols, self.rows, title, frame[2]))
        self.written.append(svg)
        if "png" in self.formats:
            if self.chromium:
                png = svg.with_suffix(".png")
                rasterize(self.chromium, svg, png, self.width)
                self.written.append(png)
            else:
                self.skipped.append(f"{svg.stem}.png (no chromium)")
        return svg

    def video(self, name: str, frames: Sequence[Frame], title: str = "") -> List[Path]:
        wanted = [fmt for fmt in ("gif", "mp4") if fmt in self.formats]
        if not wanted or len(frames) < 2:
            return []
        if not (self.chromium and self.ffmpeg):
            self.skipped.append(f"{self._slug(name)} video (needs chromium and ffmpeg)")
            return []
        outputs = []
        with tempfile.TemporaryDirectory(prefix="lazygradle-e2e-frames-") as tmp:
            concat = []
            last_png = None
            for index, (frame, hold) in enumerate(frame_holds(frames)):
                svg = Path(tmp) / f"frame-{index:05d}.svg"
                svg.write_text(render_svg(frame[1], self.cols, self.rows, title, frame[2]))
                last_png = svg.with_suffix(".png")
                rasterize(self.chromium, svg, last_png, self.width)
                concat += [f"file '{last_png}'", f"duration {hold:.3f}"]
            concat.append(f"file '{last_png}'")
            listing = Path(tmp) / "frames.txt"
            listing.write_text("\n".join(concat) + "\n")
            source = ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(listing)]
            if "gif" in wanted:
                gif = self.out_dir / f"{self._slug(name)}.gif"
                subprocess.run(source + ["-vf", "split[a][b];[a]palettegen=max_colors=128:stats_mode=diff[p];"
                                                "[b][p]paletteuse=dither=none:diff_mode=rectangle",
                                         "-loop", "0", str(gif)], check=True, timeout=600)
                outputs.append(gif)
            if "mp4" in wanted:
                mp4 = self.out_dir / f"{self._slug(name)}.mp4"
                subprocess.run(source + ["-vf", "fps=30,format=yuv420p", "-movflags", "+faststart", str(mp4)],
                               check=True, timeout=600)
                outputs.append(mp4)
        self.written += outputs
        return outputs
