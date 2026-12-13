"""Minimal, dependency-free MCP server over stdio (JSON-RPC 2.0, one message per line)."""
from __future__ import annotations

import json
import sys
import traceback

from . import __version__
from .tools import TOOLS

SUPPORTED_VERSIONS = ["2025-06-18", "2025-03-26", "2024-11-05"]
INSTRUCTIONS = ("SAP GUI configuration tools for an approved sandbox. Read AGENTS.md first. Always select and verify "
                "the session, read the screen before acting, stop when a result says must_stop/halted, and never try to "
                "work around a refusal.")


class McpServer:
    def __init__(self, service, prefix: str = "sap_"):
        self.service = service
        self.prefix = prefix

    def tool_list(self) -> list[dict]:
        return [{"name": self.prefix + name, "description": desc, "inputSchema": schema}
                for name, (desc, schema) in TOOLS.items()]

    def handle(self, msg: dict) -> dict | None:
        method, mid = msg.get("method"), msg.get("id")
        if mid is None:  # notification
            return None
        try:
            if method == "initialize":
                wanted = (msg.get("params") or {}).get("protocolVersion")
                version = wanted if wanted in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
                result = {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                          "serverInfo": {"name": "sap-config-agent", "version": __version__},
                          "instructions": INSTRUCTIONS}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": self.tool_list()}
            elif method == "tools/call":
                result = self.call_tool(msg.get("params") or {})
            else:
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
            return {"jsonrpc": "2.0", "id": mid, "result": result}
        except Exception as exc:  # never crash the stdio loop
            traceback.print_exc(file=sys.stderr)
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(exc)}}

    def call_tool(self, params: dict) -> dict:
        name = params.get("name", "")
        args = params.get("arguments") or {}
        short = name[len(self.prefix):] if name.startswith(self.prefix) else name
        if short not in TOOLS:
            return {"content": [{"type": "text", "text": f"Unknown tool {name}"}], "isError": True}
        schema = TOOLS[short][1]
        missing = [r for r in schema.get("required", []) if r not in args]
        unknown = [k for k in args if k not in schema["properties"]]
        if missing or unknown:
            return {"content": [{"type": "text", "text": f"Bad arguments. missing={missing} unknown={unknown}"}], "isError": True}
        try:
            result = self.service.call(short, **args)
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            result = {"status": "error", "error": {"code": type(exc).__name__, "message": str(exc)}}
        is_error = result.get("status") in ("error", "refused", "timeout", "invalid")
        return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, default=str)}],
                "structuredContent": result, "isError": is_error}

    def serve(self, stdin=None, stdout=None) -> None:
        stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
            else:
                reply = self.handle(msg)
            if reply is not None:
                stdout.write(json.dumps(reply, ensure_ascii=False, default=str) + "\n")
                stdout.flush()
