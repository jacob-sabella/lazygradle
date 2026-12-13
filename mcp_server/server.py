"""Dependency-free MCP server over stdio (newline-delimited JSON-RPC 2.0, UTF-8).

``serve()`` claims the process's stdin/stdout for the protocol: file descriptor 1 is
pointed at stderr and fd 0 at /dev/null, so nothing else (logging, stray prints, child
processes) can write to the protocol stream or steal its input.

Supported methods: initialize, ping, tools/list, tools/call, plus the
notifications/initialized notification (other notifications are ignored). Each
tools/call runs in its own thread so a long ``run_task`` wait does not block other
requests; writes to stdout are serialised by a lock.

JSON-RPC batches are accepted for protocol versions before 2025-06-18 (which removed
them) and rejected with -32600 once 2025-06-18 is negotiated; a batch containing a
tools/call is processed on a worker thread. When stdin closes, in-flight calls get
``SHUTDOWN_GRACE_SECONDS`` to answer, then runs this session started that are still
going are cancelled (an MCP client disconnecting ends its builds).

Error handling: malformed JSON (including the non-standard NaN/Infinity) -> -32700; not a JSON-RPC request -> -32600; unknown
method -> -32601; bad params (including an unknown tool name) -> -32602; unexpected
server failure -> -32603. Tool failures, including invalid tool arguments, are returned
as normal results with ``isError: true`` so the model can read and correct them.
"""

import json
import os
import sys
import threading
import time
import traceback
from typing import Any, BinaryIO, Callable, Dict, Optional, Tuple

from mcp_server.tools import TOOLS, TOOLS_BY_NAME, ToolError, cancel_session_runs, validate_arguments

SERVER_NAME = "lazygradle"
SUPPORTED_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18")
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[-1]
SHUTDOWN_GRACE_SECONDS = 5.0  # how long to let in-flight tool calls finish after stdin closes
ANNOTATIONS_SINCE = "2025-03-26"
STRUCTURED_CONTENT_SINCE = "2025-06-18"
NO_BATCHES_SINCE = "2025-06-18"

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

INSTRUCTIONS = (
    "LazyGradle runs Gradle tasks for you and reports structured results. Typical flow: "
    "list_projects or describe_project to orient, list_tasks to find a task, run_task (or run_test "
    "for one test file) with wait_seconds to run it, then get_failures to see compile errors and "
    "failing tests. Long runs return a run_id; poll get_run_status. If a run needs confirmation, "
    "ask the user before repeating the call with confirm: true."
)


class ProtocolError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def package_version() -> str:
    """Installed lazygradle version, else the version in pyproject.toml, else 0.0.0."""
    from cli.main import package_version as cli_package_version

    return cli_package_version()


def _log(message: str) -> None:
    sys.stderr.write(f"lazygradle-mcp: {message}\n")
    sys.stderr.flush()


def _error(request_id: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not valid JSON")


def _valid_id(value: Any) -> bool:
    return isinstance(value, (str, int)) and not isinstance(value, bool)


def _is_tool_call(message: Any) -> bool:
    return isinstance(message, dict) and message.get("method") == "tools/call" and "id" in message


class McpServer:
    """Protocol state and dispatch. ``output`` is a binary stream for protocol messages."""

    def __init__(self, output: BinaryIO):
        self._output = output
        self._write_lock = threading.Lock()
        self.protocol_version: Optional[str] = None
        self.initialized = False
        self._calls: list = []  # in-flight tools/call threads
        self._methods: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]] = {
            "initialize": self._initialize,
            "ping": lambda params: {},
            "tools/list": self._tools_list,
            "tools/call": self._tools_call,
        }

    # -- transport -------------------------------------------------------

    def send(self, message: Any) -> None:
        data = json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._write_lock:
            self._output.write(data.encode("utf-8"))
            self._output.flush()

    def handle_line(self, line: bytes, threaded: bool = True) -> None:
        """Process one line from the client; responses are written with ``send``."""
        text = line.strip()
        if not text:
            return
        try:
            message = json.loads(text.decode("utf-8"), parse_constant=_reject_constant)
        except (UnicodeDecodeError, ValueError) as e:
            self.send(_error(None, PARSE_ERROR, f"Parse error: {e}"))
            return
        if isinstance(message, list):
            if threaded and any(_is_tool_call(m) for m in message):
                self._spawn(self._handle_batch, message, "mcp-batch")
            else:
                self._handle_batch(message)
        elif threaded and _is_tool_call(message):
            self._spawn(self._respond, message, f"mcp-call-{message.get('id')}")
        else:
            self._respond(message)

    def _spawn(self, target: Callable[[Any], None], message: Any, name: str) -> None:
        thread = threading.Thread(target=target, args=(message,), daemon=True, name=name)
        self._calls = [t for t in self._calls if t.is_alive()] + [thread]
        thread.start()

    def drain(self, timeout: float) -> None:
        """Wait (up to ``timeout`` seconds in total) for in-flight tool calls to answer."""
        deadline = time.monotonic() + timeout
        for thread in list(self._calls):
            thread.join(max(0.0, deadline - time.monotonic()))

    def _handle_batch(self, messages: list) -> None:
        if not messages:
            self.send(_error(None, INVALID_REQUEST, "Invalid Request: empty batch"))
            return
        if self.protocol_version is not None and self.protocol_version >= NO_BATCHES_SINCE:
            self.send(_error(None, INVALID_REQUEST,
                             f"Invalid Request: JSON-RPC batches are not supported in protocol {self.protocol_version}"))
            return
        responses = [r for r in (self.handle_message(m) for m in messages) if r is not None]
        if responses:
            self.send(responses)

    def _respond(self, message: Any) -> None:
        response = self.handle_message(message)
        if response is not None:
            self.send(response)

    # -- dispatch --------------------------------------------------------

    def handle_message(self, message: Any) -> Optional[Dict[str, Any]]:
        """Handle one decoded JSON-RPC message; returns the response, or None for notifications."""
        if not isinstance(message, dict):
            return _error(None, INVALID_REQUEST, "Invalid Request: expected a JSON object")
        request_id = message.get("id")
        if "method" not in message:
            if "result" in message or "error" in message:
                return None  # a response to a server request; this server sends none
            return _error(request_id if _valid_id(request_id) else None, INVALID_REQUEST,
                          "Invalid Request: missing method")
        if message.get("jsonrpc") != "2.0" or not isinstance(message["method"], str):
            return _error(request_id if _valid_id(request_id) else None, INVALID_REQUEST,
                          "Invalid Request: jsonrpc must be \"2.0\" and method a string")
        if "id" not in message:
            self._handle_notification(message["method"])
            return None
        if not _valid_id(request_id):
            return _error(None, INVALID_REQUEST, "Invalid Request: id must be a string or number")

        method = message["method"]
        params = message.get("params", {})
        if params is None:
            params = {}
        handler = self._methods.get(method)
        if handler is None:
            return _error(request_id, METHOD_NOT_FOUND, f"Method not found: {method}")
        if not isinstance(params, dict):
            return _error(request_id, INVALID_PARAMS, "Invalid params: params must be an object")
        try:
            result = handler(params)
        except ProtocolError as e:
            return _error(request_id, e.code, e.message)
        except Exception as e:
            _log(f"internal error in {method}: {e}\n{traceback.format_exc()}")
            return _error(request_id, INTERNAL_ERROR, f"Internal error: {e}")
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def _handle_notification(self, method: str) -> None:
        if method == "notifications/initialized":
            self.initialized = True
        # Everything else (notifications/cancelled, progress, ...) is ignored.

    def _version(self) -> str:
        return self.protocol_version or LATEST_PROTOCOL_VERSION

    # -- methods ---------------------------------------------------------

    def _initialize(self, params: Dict[str, Any]) -> Dict[str, Any]:
        requested = params.get("protocolVersion")
        if not isinstance(requested, str):
            raise ProtocolError(INVALID_PARAMS, "Invalid params: protocolVersion (string) is required")
        self.protocol_version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else LATEST_PROTOCOL_VERSION
        return {
            "protocolVersion": self.protocol_version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": package_version()},
            "instructions": INSTRUCTIONS,
        }

    def _tools_list(self, params: Dict[str, Any]) -> Dict[str, Any]:
        with_annotations = self._version() >= ANNOTATIONS_SINCE
        return {"tools": [tool.definition(with_annotations) for tool in TOOLS]}

    def _tools_call(self, params: Dict[str, Any]) -> Dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str):
            raise ProtocolError(INVALID_PARAMS, "Invalid params: 'name' (string) is required")
        tool = TOOLS_BY_NAME.get(name)
        if tool is None:
            raise ProtocolError(INVALID_PARAMS, f"Unknown tool: {name}")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise ProtocolError(INVALID_PARAMS, "Invalid params: 'arguments' must be an object")

        problem = validate_arguments(tool.input_schema, arguments)
        if problem:
            return self._tool_result({"error": f"invalid arguments for {name}: {problem}"}, is_error=True)
        try:
            return self._tool_result(tool.handler(arguments), is_error=False)
        except ToolError as e:
            return self._tool_result({"error": str(e)}, is_error=True)
        except Exception as e:
            _log(f"tool {name} failed: {e}\n{traceback.format_exc()}")
            return self._tool_result({"error": f"internal error in {name}: {e}"}, is_error=True)

    def _tool_result(self, payload: Dict[str, Any], is_error: bool) -> Dict[str, Any]:
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
        result: Dict[str, Any] = {"content": [{"type": "text", "text": text}], "isError": is_error}
        if self._version() >= STRUCTURED_CONTENT_SINCE:
            result["structuredContent"] = json.loads(text)
        return result


def _claim_stdio() -> Tuple[BinaryIO, BinaryIO]:
    """Take private copies of fds 0/1 for the protocol and neutralise the originals.

    Afterwards fd 1 (and ``sys.stdout``) write to stderr and fd 0 reads /dev/null, so
    prints, logging and inherited child processes cannot corrupt the protocol stream.
    """
    sys.stdout.flush()
    protocol_in = os.dup(0)
    protocol_out = os.dup(1)
    os.dup2(2, 1)
    devnull = os.open(os.devnull, os.O_RDONLY)
    os.dup2(devnull, 0)
    os.close(devnull)
    sys.stdout = sys.stderr
    sys.stdin = open(os.devnull, encoding="utf-8")
    return os.fdopen(protocol_in, "rb"), os.fdopen(protocol_out, "wb")


def serve(stdin: Optional[BinaryIO] = None, stdout: Optional[BinaryIO] = None) -> int:
    """Run the MCP server until stdin closes. Returns the process exit code.

    With no arguments the process's own stdio is used (see ``_claim_stdio``); tests may
    pass binary streams instead.
    """
    if stdin is None or stdout is None:
        stdin, stdout = _claim_stdio()
    server = McpServer(stdout)
    _log(f"serving MCP on stdio (version {package_version()})")
    try:
        for line in iter(stdin.readline, b""):
            server.handle_line(line)
    except KeyboardInterrupt:
        cancel_session_runs()
        return 0
    server.drain(SHUTDOWN_GRACE_SECONDS)
    cancelled = cancel_session_runs()
    if cancelled:
        _log(f"client disconnected; cancelled {len(cancelled)} running run(s): {', '.join(cancelled)}")
    return 0
