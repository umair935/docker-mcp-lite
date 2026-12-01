"""MCP server over stdio (newline-delimited JSON-RPC 2.0)."""
from __future__ import annotations

import json
import sys
from typing import IO

from . import __version__
from .docker_api import DockerClient
from .tools import TOOLS, TOOLS_BY_NAME, Settings, call_tool

SUPPORTED_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602

INSTRUCTIONS = (
    "Inspect the local Docker host. Start with list_containers, then use inspect_container, "
    "container_logs and container_stats to diagnose problems. restart_container only works for "
    "containers the user has allowed."
)


class Server:
    def __init__(self, docker: DockerClient | None = None, settings: Settings | None = None):
        self.docker = docker or DockerClient()
        self.settings = settings or Settings.from_env()

    def handle(self, msg) -> dict | None:
        """Handle one decoded JSON-RPC message. Returns a response, or None for notifications."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
            return _error(msg.get("id") if isinstance(msg, dict) else None, INVALID_REQUEST, "Invalid request")
        method = msg["method"]
        params = msg.get("params") or {}
        is_notification = "id" not in msg
        if is_notification:
            return None  # notifications/initialized, notifications/cancelled, ...

        rid = msg["id"]
        if method == "initialize":
            requested = params.get("protocolVersion")
            version = requested if requested in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
            return _result(rid, {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "docker-mcp-lite", "title": "Docker MCP Lite", "version": __version__},
                "instructions": INSTRUCTIONS,
            })
        if method == "ping":
            return _result(rid, {})
        if method == "tools/list":
            return _result(rid, {"tools": [t.definition() for t in TOOLS]})
        if method == "tools/call":
            name = params.get("name")
            if name not in TOOLS_BY_NAME:
                return _error(rid, INVALID_PARAMS, f"Unknown tool: {name}")
            args = params.get("arguments") or {}
            if not isinstance(args, dict):
                return _error(rid, INVALID_PARAMS, "arguments must be an object")
            text, is_error = call_tool(self.docker, self.settings, name, args)
            return _result(rid, {"content": [{"type": "text", "text": text}], "isError": is_error})
        return _error(rid, METHOD_NOT_FOUND, f"Method not found: {method}")

    def serve(self, stdin: IO[str] = sys.stdin, stdout: IO[str] = sys.stdout) -> None:
        log(f"docker-mcp-lite {__version__} using {self.docker.socket_path}; "
            f"restart allowed for: {', '.join(sorted(self.settings.allow_restart)) or 'nothing'}")
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                self._write(stdout, _error(None, PARSE_ERROR, "Parse error"))
                continue
            if isinstance(msg, list):  # batches were allowed in older protocol versions
                replies = [r for r in (self.handle(m) for m in msg) if r is not None]
                if replies:
                    self._write(stdout, replies)
                continue
            reply = self.handle(msg)
            if reply is not None:
                self._write(stdout, reply)

    @staticmethod
    def _write(stdout: IO[str], payload) -> None:
        stdout.write(json.dumps(payload, separators=(",", ":")) + "\n")
        stdout.flush()


def _result(rid, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _error(rid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def log(message: str) -> None:
    # stdout carries the protocol, so diagnostics go to stderr
    print(message, file=sys.stderr, flush=True)
