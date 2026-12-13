"""A minimal MCP client over stdio, for driving `lazygradle mcp` the way an agent host does."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional

from .sandbox import Sandbox


class McpClient:
    def __init__(self, box: Sandbox, cwd: Path, *launcher_args: str, protocol: str = "2025-06-18"):
        self.proc = subprocess.Popen([box.lazygradle, *launcher_args, "mcp"], cwd=str(cwd), env=box.env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, bufsize=1)
        self._id = 0
        self.server = self.request("initialize", {"protocolVersion": protocol, "capabilities": {},
                                                  "clientInfo": {"name": "lazygradle-e2e", "version": "0"}})
        self.notify("notifications/initialized")

    def notify(self, method: str, params: Optional[dict] = None) -> None:
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method, "params": params or {}}) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: Optional[dict] = None) -> Dict[str, Any]:
        self._id += 1
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method,
                                          "params": params or {}}) + "\n")
        self.proc.stdin.flush()
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise AssertionError(f"MCP server closed stdout; stderr:\n{self.proc.stderr.read()}")
            message = json.loads(line)  # anything that is not JSON on stdout is a protocol violation
            if message.get("id") == self._id:
                if "error" in message:
                    raise AssertionError(f"{method} failed: {message['error']}")
                return message["result"]

    def tool(self, name: str, **arguments: Any) -> Dict[str, Any]:
        """Call a tool and return its decoded payload, with `_is_error` added."""
        result = self.request("tools/call", {"name": name, "arguments": arguments})
        payload = json.loads(result["content"][0]["text"])
        if not isinstance(payload, dict):
            payload = {"value": payload}
        payload["_is_error"] = bool(result.get("isError"))
        return payload

    def close(self) -> int:
        self.proc.stdin.close()
        try:
            return self.proc.wait(timeout=30)
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
            self.proc.stdout.close()
            self.proc.stderr.close()
