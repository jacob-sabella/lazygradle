"""Persistent store for Gradle task runs.

Each run is two files under the state directory:

- ``<run_id>.json``: metadata (written atomically via temp file + os.replace)
- ``<run_id>.log``: combined stdout/stderr, appended line by line as it streams

The state directory is ``$LAZYGRADLE_STATE_DIR`` if set, otherwise
``$XDG_STATE_HOME/lazygradle/runs`` (default ``~/.local/state/lazygradle/runs``).

Read-modify-write updates hold a per-run ``fcntl.flock`` lock (``.<run_id>.lock``) so
the CLI, the background child and the MCP server can update the same run safely.
Each record names the process responsible for finishing it (``owner_pid`` plus its
start time); a ``running`` record whose owner has gone is marked ``failed`` with
``"lost": true`` the next time it is read.
"""

import json
import os
import re
import secrets
import tempfile
import threading
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from gradle.paths import project_key

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None

RUN_STATUSES = ("running", "success", "failed", "cancelled")
TERMINAL_STATUSES = ("success", "failed", "cancelled")
DEFAULT_KEEP = 200
LOST_MESSAGE = "the process running this build exited without recording a result"

_RUN_ID_PATTERN = re.compile(r"^[0-9A-Za-z-]+$")


def default_state_dir() -> Path:
    """Return the directory runs are stored in, honouring env overrides."""
    override = os.environ.get("LAZYGRADLE_STATE_DIR")
    if override:
        return Path(override)
    xdg_state = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return Path(xdg_state) / "lazygradle" / "runs"


_id_lock = threading.Lock()
_last_id_time: Optional[datetime] = None


def new_run_id() -> str:
    """Return a short, lexicographically sortable, unique run id: UTC timestamp with
    microseconds (strictly increasing within a process) plus a random suffix, e.g.
    ``20261213-142700-329123-a1b2c3``."""
    global _last_id_time
    with _id_lock:
        now = datetime.now(timezone.utc)
        if _last_id_time is not None and now <= _last_id_time:
            now = _last_id_time + timedelta(microseconds=1)
        _last_id_time = now
    return f"{now.strftime('%Y%m%d-%H%M%S')}-{now.microsecond:06d}-{secrets.token_hex(3)}"


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _proc_stat(pid: int) -> Optional[List[str]]:
    """Fields of /proc/<pid>/stat after the command name (index 0 is the state)."""
    try:
        data = Path(f"/proc/{int(pid)}/stat").read_text()
    except (OSError, ValueError):
        return None
    return data[data.rindex(")") + 2:].split()


def process_start_time(pid: Optional[int]) -> Optional[str]:
    """Kernel start time of ``pid`` (clock ticks since boot), or None if unavailable."""
    fields = _proc_stat(pid) if pid else None
    return fields[19] if fields and len(fields) > 19 else None


def process_alive(pid: Optional[int], start_time: Optional[str] = None) -> bool:
    """True if ``pid`` exists, is not a zombie and (when given) started at ``start_time``."""
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    except (OSError, ValueError, OverflowError):
        return False
    fields = _proc_stat(pid)
    if fields is None:
        return True  # no /proc (non-Linux): trust kill(0)
    if fields[0] in ("Z", "X"):
        return False
    return start_time is None or len(fields) <= 19 or fields[19] == start_time


class RunStore:
    """File-backed store of run metadata and output logs. Safe to share between threads."""

    def __init__(self, root: Optional[os.PathLike] = None):
        self.root = Path(root) if root is not None else default_state_dir()
        self._lock = threading.RLock()

    # -- paths -----------------------------------------------------------

    def _check_id(self, run_id: str) -> str:
        if not isinstance(run_id, str) or not _RUN_ID_PATTERN.match(run_id):
            raise ValueError(f"Invalid run id: {run_id!r}")
        return run_id

    def _meta_path(self, run_id: str) -> Path:
        return self.root / f"{self._check_id(run_id)}.json"

    def log_path(self, run_id: str) -> Path:
        """Path of the combined output log for a run."""
        return self.root / f"{self._check_id(run_id)}.log"

    def _lock_path(self, run_id: str) -> Path:
        return self.root / f".{self._check_id(run_id)}.lock"

    @contextmanager
    def _locked(self, run_id: str) -> Iterator[None]:
        """Thread lock plus an inter-process flock on the run's lock file."""
        with self._lock:
            if fcntl is None:
                yield
                return
            self._ensure_root()
            fd = os.open(self._lock_path(run_id), os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                os.close(fd)  # releases the flock

    # -- low-level IO ----------------------------------------------------

    def _write_meta(self, record: Dict[str, Any]) -> None:
        self._ensure_root()
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=f".{record['run_id']}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(record, f, indent=2)
            os.replace(tmp, self._meta_path(record["run_id"]))
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _read_meta(self, run_id: str) -> Optional[Dict[str, Any]]:
        try:
            with open(self._meta_path(run_id), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError):
            return None

    # -- public API ------------------------------------------------------

    def create_run(self, project_dir: str, task: str, parameters: Optional[List[str]] = None,
                   pid: Optional[int] = None, gradle_args: Optional[List[str]] = None) -> Dict[str, Any]:
        """Create a new run in status ``running`` and an empty log. Returns the record."""
        record = {
            "run_id": new_run_id(),
            "project_dir": project_key(project_dir),
            "task": task,
            "parameters": list(parameters or []),
            "gradle_args": list(gradle_args or []),
            "status": "running",
            "exit_code": None,
            "started_at": _now_iso(),
            "finished_at": None,
            "pid": pid,
            "pgid": None,
            "owner_pid": os.getpid(),
            "owner_start": process_start_time(os.getpid()),
        }
        with self._lock:
            self._write_meta(record)
            self._open_log(record["run_id"]).close()
        return record

    def _ensure_root(self) -> None:
        """Create the state directory, private to the user: build output can hold secrets."""
        if not self.root.is_dir():
            self.root.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(self.root, 0o700)
            except OSError:
                pass

    def _open_log(self, run_id: str):
        """Open the run's log for appending, creating it readable by the owner only."""
        self._ensure_root()
        fd = os.open(self.log_path(run_id), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        return os.fdopen(fd, "a", encoding="utf-8")

    def update_run(self, run_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
        """Merge fields into a run's metadata. Returns the updated record, or None if unknown."""
        with self._locked(run_id):
            record = self._read_meta(run_id)
            if record is None:
                return None
            record.update(fields)
            self._write_meta(record)
            return record

    def revert_cancel(self, run_id: str) -> Optional[Dict[str, Any]]:
        """Undo a ``cancelled`` mark that could not be delivered; leaves other statuses alone."""
        with self._locked(run_id):
            record = self._read_meta(run_id)
            if record is None or record.get("status") != "cancelled":
                return record
            record.update(status="running", finished_at=None, exit_code=None)
            self._write_meta(record)
            return record

    def append_output(self, run_id: str, line: str) -> None:
        """Append one line of output to the run's log."""
        with self._lock:
            with self._open_log(run_id) as f:
                f.write(line.rstrip("\n") + "\n")

    def finish_run(self, run_id: str, status: str, exit_code: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Mark a run finished. A run already marked ``cancelled`` stays cancelled
        (only its exit code is filled in), so a cancel is never overwritten by the
        process exiting afterwards."""
        if status not in TERMINAL_STATUSES:
            raise ValueError(f"Invalid terminal status: {status!r}")
        with self._locked(run_id):
            record = self._read_meta(run_id)
            if record is None:
                return None
            if record.get("status") == "cancelled":
                if record.get("exit_code") is None:
                    record["exit_code"] = exit_code
            else:
                record["status"] = status
                record["exit_code"] = exit_code
            if not record.get("finished_at"):
                record["finished_at"] = _now_iso()
            self._write_meta(record)
            return record

    def mark_lost(self, run_id: str) -> Optional[Dict[str, Any]]:
        """Mark a still-``running`` run as failed because its owner process is gone."""
        with self._locked(run_id):
            record = self._read_meta(run_id)
            if record is None or record.get("status") != "running":
                return record
            record.update(status="failed", finished_at=_now_iso(), lost=True, error=LOST_MESSAGE)
            self._write_meta(record)
            return record

    def _reconcile(self, record: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """Return ``record``, marked lost first if it is running but its owner has exited."""
        if record is None or record.get("status") != "running" or not record.get("owner_pid"):
            return record
        if process_alive(record["owner_pid"], record.get("owner_start")):
            return record
        return self.mark_lost(record["run_id"])

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        """Return a run's metadata, or None if unknown or the id is malformed."""
        try:
            return self._reconcile(self._read_meta(run_id))
        except ValueError:
            return None

    def _run_ids_newest_first(self) -> List[str]:
        if not self.root.is_dir():
            return []
        ids = [p.stem for p in self.root.glob("*.json") if _RUN_ID_PATTERN.match(p.stem)]
        return sorted(ids, reverse=True)

    def list_runs(self, project_dir: Optional[str] = None, limit: Optional[int] = 50) -> List[Dict[str, Any]]:
        """Return run records, newest first, optionally filtered by project directory."""
        wanted = project_key(project_dir) if project_dir else None
        runs: List[Dict[str, Any]] = []
        if limit is not None and limit <= 0:
            return runs
        for run_id in self._run_ids_newest_first():
            record = self._read_meta(run_id)
            if record is None:
                continue
            if wanted and project_key(record.get("project_dir") or "") != wanted:
                continue
            runs.append(self._reconcile(record) or record)
            if limit is not None and len(runs) >= limit:
                break
        return runs

    def read_output(self, run_id: str, tail: Optional[int] = None) -> Optional[str]:
        """Return the run's output (optionally only the last ``tail`` lines), or None if unknown."""
        if self.get_run(run_id) is None:
            return None
        try:
            with open(self.log_path(run_id), encoding="utf-8", errors="replace") as f:
                if tail is None:
                    return f.read()
                if tail <= 0:
                    return ""
                return "".join(deque(f, maxlen=tail))
        except FileNotFoundError:
            return ""

    def prune(self, keep: int = DEFAULT_KEEP) -> List[str]:
        """Delete the oldest finished runs beyond ``keep``. Running runs are never deleted.
        Returns the deleted run ids."""
        removed: List[str] = []
        for run_id in self._run_ids_newest_first()[keep:]:
            record = self._reconcile(self._read_meta(run_id))
            if record is not None and record.get("status") == "running":
                continue
            with self._lock:
                for path in (self._meta_path(run_id), self.log_path(run_id), self._lock_path(run_id)):
                    try:
                        path.unlink()
                    except FileNotFoundError:
                        pass
            removed.append(run_id)
        return removed
