"""Starts `python -m sapagent serve` as an MCP client would and talks MCP over stdio."""
import json
import os
import subprocess
import sys
import time

from tests.helpers import ROOT, Env


class StdioServerTest(Env):
    mode = "navigate"

    def test_codex_style_session(self):
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
        proc = subprocess.Popen([sys.executable, "-m", "sapagent", "--config", str(self.tmp / "policy.toml"), "serve"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        try:
            def rpc(i, method, params=None):
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}}) + "\n")
                proc.stdin.flush()
                return json.loads(proc.stdout.readline())

            init = rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test"}})
            self.assertEqual(init["result"]["serverInfo"]["name"], "sap-config-agent")
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
            tools = rpc(2, "tools/list")["result"]["tools"]
            self.assertEqual(len(tools), 35)
            time.sleep(1.2)
            sel = rpc(3, "tools/call", {"name": "sap_select_session", "arguments": {
                "connection": 0, "session": 0, "expected_sid": "S4D", "expected_client": "100"}})
            self.assertFalse(sel["result"]["isError"], sel)
            nav = rpc(4, "tools/call", {"name": "sap_start_transaction", "arguments": {"tcode": "OBB8"}})
            self.assertTrue(nav["result"]["structuredContent"]["data"]["confirmed"])
            blocked = rpc(5, "tools/call", {"name": "sap_start_transaction", "arguments": {"tcode": "STMS"}})
            self.assertTrue(blocked["result"]["isError"])
        finally:
            proc.stdin.close()
            proc.wait(timeout=5)
            proc.stdout.close()
            proc.stderr.close()
