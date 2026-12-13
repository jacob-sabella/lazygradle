"""Structured build events emitted by the LazyGradle Gradle init script.

The init script prints one line per event: ``EVENT_PREFIX`` followed by compact JSON
with an ``"event"`` key (build_started, task_started, task_finished, test_started,
test_finished, build_finished). Everything else on stdout is ordinary Gradle output.
"""

import json
from importlib import resources
from typing import Any, Dict, List, Optional, Tuple

EVENT_PREFIX = "##LAZYGRADLE## "
INIT_SCRIPT_NAME = "lazygradle-events.init.gradle"


def init_script_path() -> str:
    """Filesystem path of the bundled init script (works from an installed package)."""
    return str(resources.files("gradle.resources").joinpath(INIT_SCRIPT_NAME))


def gradle_args() -> List[str]:
    """Arguments that make Gradle load the events init script."""
    return ["-I", init_script_path()]


def parse_event_line(line: str) -> Optional[Dict[str, Any]]:
    """Parse a marker line into an event dict, or None if it is not a valid event line."""
    stripped = line.rstrip("\r\n")
    idx = stripped.find(EVENT_PREFIX)
    if idx < 0:
        return None
    try:
        event = json.loads(stripped[idx + len(EVENT_PREFIX):])
    except ValueError:
        return None
    if not isinstance(event, dict) or "event" not in event:
        return None
    return event


def split_stream(line: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Split one stdout line into (event, passthrough).

    Event lines return (event, None). Other lines return (None, line). A marker
    line with malformed JSON is dropped: (None, None).
    """
    if EVENT_PREFIX not in line:
        return None, line
    return parse_event_line(line), None
