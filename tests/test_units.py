import io
import json
import unittest

from tests.helpers import ROOT  # noqa: F401  (sets sys.path)
from sapagent import diagnostics, screen
from sapagent.audit import AuditLog
from sapagent.policy import Policy, PolicyViolation, field_name
from sapagent.signing import SignatureError, seal, unseal
from sapagent.packages import Package


class SigningTests(unittest.TestCase):
    def test_roundtrip_and_tamper(self):
        key = b"k" * 32
        env = seal({"a": 1, "text": "Zahlungsbedingung ü"}, key)
        self.assertEqual(unseal(env, key)["a"], 1)
        env["payload"] = seal({"a": 2}, key)["payload"]
        with self.assertRaises(SignatureError):
            unseal(env, key)
        with self.assertRaises(SignatureError):
            unseal(seal({"a": 1}, key), b"x" * 32)


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.p = Policy.load(ROOT / "config/policy.example.toml")

    def test_field_name(self):
        self.assertEqual(field_name("wnd[0]/usr/ctxtV_T052-ZTERM"), "V_T052-ZTERM")
        self.assertEqual(field_name("wnd[0]/usr/tblX/txtV_T052-TEXT1[1,3]"), "V_T052-TEXT1")

    def test_transactions(self):
        self.assertEqual(self.p.check_transaction("/nobb8", None), "OBB8")
        for t in ("STMS", "SE09", "SU01", "SE38", "SCC4"):
            with self.assertRaises(PolicyViolation):
                self.p.check_transaction(t, None)
        with self.assertRaises(PolicyViolation):
            self.p.check_transaction("FS00", ["OBB8"])
        with self.assertRaises(PolicyViolation):
            self.p.check_transaction("OBB8; SE38", None)

    def test_systems(self):
        self.p.check_system("S4D", "100")
        for sid, client in (("PRD", "100"), ("S4D", "200"), ("XYZ", "100")):
            with self.assertRaises(PolicyViolation) as cm:
                self.p.check_system(sid, client)
            self.assertTrue(cm.exception.halt)

    def test_config_can_only_extend_defaults(self):
        self.assertIn("SE09", self.p.blocked_transactions)


class PackageTests(unittest.TestCase):
    def test_values(self):
        pkg = Package.load(ROOT / "packages/examples/payment-terms-z030.toml")
        pkg.check_value("wnd[0]/usr/ctxtV_T052-ZTERM", "Z030")
        pkg.check_value("wnd[0]/usr/ctxtSOMEFIELD", "T052")
        with self.assertRaises(PolicyViolation):
            pkg.check_value("wnd[0]/usr/txtV_T052-ZTAG1", "45")
        with self.assertRaises(PolicyViolation):
            pkg.check_value("wnd[0]/usr/txtOTHER", "anything")


class ScreenTests(unittest.TestCase):
    def test_normalize_object_tree(self):
        raw = {"children": [{"properties": {"Id": "/app/con[0]/ses[0]/wnd[0]", "Type": "GuiMainWindow", "Text": "T"},
                             "children": [{"properties": {"Id": "/app/con[0]/ses[0]/wnd[0]/usr/pwdRSYST-BCODE",
                                                          "Type": "GuiPasswordField", "Text": "secret"}}]}]}
        nodes = screen.parse_tree_result({"tree_json": json.dumps(raw)})
        self.assertEqual(nodes[0]["id"], "wnd[0]")
        self.assertEqual(nodes[0]["children"][0]["text"], "***")

    def test_diagnose(self):
        d = diagnostics.diagnose({"statusbar": {"type": "E", "id": "SV", "number": "009",
                                                "text": "An entry already exists with the same key"}})
        self.assertEqual(d["findings"][0]["category"], "duplicate_key")
        self.assertTrue(d["must_stop"])
        d = diagnostics.diagnose({"statusbar": {"type": "S", "text": "Data was saved"}})
        self.assertFalse(d["must_stop"])
        d = diagnostics.diagnose({"statusbar": {"type": "E", "text": "You are not authorized to use transaction OBB8"}})
        self.assertEqual(d["recommended_action"], "stop")


class AuditTests(unittest.TestCase):
    def test_chain_detects_tampering(self):
        import tempfile
        from pathlib import Path
        path = Path(tempfile.mkdtemp()) / "a.jsonl"
        log = AuditLog(path)
        log.append("action", previous="0", new="30")
        log.append("action", previous="", new="Z030")
        self.assertTrue(log.verify()[0])
        lines = path.read_text().splitlines()
        lines[0] = lines[0].replace('"new": "30"', '"new": "31"')
        path.write_text("\n".join(lines) + "\n")
        self.assertFalse(AuditLog(path).verify()[0])


class McpProtocolTests(unittest.TestCase):
    def test_initialize_list_call(self):
        from sapagent.mcp_stdio import McpServer

        class Fake:
            def call(self, name, **kw):
                return {"status": "ok", "tool": name, "kw": kw}

        server = McpServer(Fake())
        msgs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "sap_read_control", "arguments": {"id": "wnd[0]"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "sap_set_text", "arguments": {"id": "x", "bogus": 1}}},
            {"jsonrpc": "2.0", "id": 5, "method": "nope"},
        ]
        out = io.StringIO()
        server.serve(io.StringIO("\n".join(json.dumps(m) for m in msgs) + "\n"), out)
        replies = [json.loads(l) for l in out.getvalue().splitlines()]
        self.assertEqual(len(replies), 5)  # notification gets no reply
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2025-06-18")
        names = {t["name"] for t in replies[1]["result"]["tools"]}
        self.assertIn("sap_begin_run", names)
        self.assertNotIn("sap_approve_package", names)  # approval is human-only
        self.assertEqual(replies[2]["result"]["structuredContent"]["tool"], "read_control")
        self.assertTrue(replies[3]["result"]["isError"])
        self.assertEqual(replies[4]["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()


class CrossLanguageVector(unittest.TestCase):
    """The same vector is verified by windows/tests/SapBridgeAgent.Tests.ps1."""

    def test_vector(self):
        env = {"v": 1, "payload": "eyJhcmdzIjoge30sICJjb21tYW5kX2lkIjogInZlY3Rvci0xIiwgIm5vdGUiOiAiWmFobHVuZ3NiZWRpbmd1bmcgw7wiLCAib3AiOiAiYWdlbnQucGluZyJ9",
               "hmac": "4ad6edbb70b01048d8627d7c781a7a217b2c10db2e94f06352fe7240352ec863"}
        self.assertEqual(unseal(env, bytes(range(32)))["note"], "Zahlungsbedingung ü")


class StateTextsTest(unittest.TestCase):
    def test_nested_window_texts_are_flattened(self):
        from sapagent import screen
        st = {"statusbar": {"text": "x"}, "windows": [{"title": "T", "texts": [["a", ["b"]], {"k": "c"}, None, 5]}]}
        self.assertEqual(screen.state_texts(st), ["x", "T", "a", "b", "c", "5"])
