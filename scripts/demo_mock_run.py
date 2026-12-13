"""Runs the payment terms Z030 scenario against the mock SAP and writes the generated record.

    PYTHONPATH=src python3 scripts/demo_mock_run.py
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.helpers import Env  # noqa: E402


class Demo(Env):
    def runTest(self):
        run_id = self.begin()
        self.detail_screen()
        for fid, val in (("ctxtV_T052-ZTERM", "Z030"), ("txtV_T052-TEXT1", "Net 30 days"),
                         ("txtV_T052-ZTAG1", "30"), ("txtV_T052-ZPRZ1", "0")):
            self.ok(self.svc.call("set_text", id=f"wnd[0]/usr/{fid}", value=val))
        self.ok(self.svc.call("set_checkbox", id="wnd[0]/usr/chkV_T052-KOARD", selected=True))
        self.ok(self.svc.call("set_checkbox", id="wnd[0]/usr/chkV_T052-KOARK", selected=True))
        self.ok(self.svc.call("select", id="wnd[0]/usr/radV_T052-ZDART_B"))
        self.ok(self.svc.call("send_key", key="save"))
        self.ok(self.svc.call("assign_transport"))
        self.ok(self.svc.call("checkpoint", label="Z030 saved", completed_changes=["Z030"]))
        self.ok(self.svc.call("verify_fields", label="Reopen Z030",
                              expectations=[{"field": "V_T052-ZTERM", "expected": "Z030"},
                                            {"field": "V_T052-ZTAG1", "expected": "30"}]))
        self.ok(self.svc.call("end_run", outcome="completed", summary="Z030 created"))
        md = self.ok(self.svc.call("generate_documentation", run_id=run_id))["markdown"]
        out = ROOT / "docs/examples/configuration-record-mock-z030.md"
        out.write_text(md, encoding="utf-8")
        print(f"wrote {out}")


if __name__ == "__main__":
    unittest.TextTestRunner(verbosity=0).run(Demo())
