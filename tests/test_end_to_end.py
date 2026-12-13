from pathlib import Path
"""Phase 1-5 through the real server code, the file bridge and the mock agent."""
import time
import unittest

from tests.helpers import Env, Package


class Phase1ReadOnly(Env):
    mode = "read"

    def test_status_and_sessions(self):
        time.sleep(1.2)  # first heartbeat
        st = self.svc.call("agent_status")
        self.assertTrue(st["agent_online"], st)
        r = self.ok(self.svc.call("list_sessions"))
        verdicts = [s["policy"] for c in r["data"]["connections"] for s in c["sessions"]]
        self.assertEqual(verdicts[0], "approved_sandbox")
        self.assertTrue(verdicts[1].startswith("refused: PRODUCTION"))

    def test_select_validates_identity(self):
        r = self.svc.call("select_session", connection=0, session=0, expected_sid="S4D", expected_client="200")
        self.assertEqual(r["code"], "IDENTITY_MISMATCH")
        r = self.svc.call("select_session", connection=1, session=0, expected_sid="PRD", expected_client="100")
        self.assertEqual(r["code"], "PRODUCTION_SYSTEM")
        self.assertIsNone(self.svc.target)
        self.select()

    def test_requires_session(self):
        self.assertEqual(self.svc.call("get_screen")["code"], "NO_SESSION")

    def test_screen_inspection(self):
        self.select()
        r = self.ok(self.svc.call("get_screen"))
        self.assertEqual(r["data"]["source"], "GetObjectTree")
        self.assertEqual(r["state"]["info"]["transaction"], "SESSION_MANAGER")
        self.assertTrue(any(s["subtype"] == "Tree" for s in r["data"]["summary"]["shells"]))
        m = self.ok(self.svc.call("get_messages"))
        self.assertIn("diagnosis", m)

    def test_read_mode_blocks_navigation(self):
        self.select()
        self.assertEqual(self.svc.call("start_transaction", tcode="OBB8")["code"], "MODE_DISABLED")
        self.assertEqual(self.svc.call("begin_run", package_id="PT-Z030")["code"], "MODE_DISABLED")


class Phase2Navigation(Env):
    mode = "navigate"

    def test_navigation_and_controls(self):
        self.select()
        r = self.ok(self.svc.call("start_transaction", tcode="OBB8"))
        self.assertTrue(r["data"]["confirmed"])
        t = self.ok(self.svc.call("table", action="read", id="wnd[0]/usr/tblSAPL0F52TCTRL_V_T052"))
        self.assertEqual(t["data"]["rows"][0][0], "Z001")
        f = self.ok(self.svc.call("find_controls", query="New Entries"))
        self.assertEqual(f["data"]["matches"][0]["id"], "wnd[0]/tbar[1]/btn[5]")
        self.ok(self.svc.call("press", id="wnd[0]/tbar[1]/btn[5]"))
        r = self.ok(self.svc.call("set_text", id="wnd[0]/usr/ctxtV_T052-ZTERM", value="Z999"))
        self.assertEqual(r["data"], {"previous": "", "new": "Z999"})
        self.ok(self.svc.call("set_checkbox", id="wnd[0]/usr/chkV_T052-KOARD", selected=True))
        self.ok(self.svc.call("select", id="wnd[0]/usr/radV_T052-ZDART_B"))
        summary = self.ok(self.svc.call("get_screen"))["data"]["summary"]
        zterm = [f for f in summary["fields"] if f["id"].endswith("ZTERM")][0]
        self.assertEqual((zterm["text"], zterm["left_label"]), ("Z999", "Payt Terms"))

    def test_no_saving_outside_run(self):
        self.select()
        self.detail_screen()
        self.assertEqual(self.svc.call("send_key", key="save")["code"], "SAVE_NOT_ALLOWED")
        self.assertEqual(self.svc.call("press", id="wnd[0]/tbar[0]/btn[11]")["code"], "SAVE_NOT_ALLOWED")
        self.assertEqual(self.ses.popup, None)

    def test_destructive_and_blocked(self):
        self.select()
        self.ok(self.svc.call("start_transaction", tcode="OBB8"))
        r = self.svc.call("press", id="wnd[0]/tbar[1]/btn[14]")
        self.assertEqual(r["status"], "blocked")
        self.assertIn("Delete", r["data"]["reason"])
        r = self.svc.call("select", id="wnd[0]/mbar/menu[0]/menu[5]")
        self.assertEqual(r["status"], "blocked")
        for t in ("SE09", "STMS", "SU01", "SE38"):
            self.assertEqual(self.svc.call("start_transaction", tcode=t)["code"], "BLOCKED_TRANSACTION")
        self.assertEqual(self.svc.call("set_text", id="wnd[0]/tbar[0]/okcd", value="/nSE38")["code"], "OKCODE_BLOCKED")
        self.assertEqual(self.svc.call("send_key", key="execute")["code"], "EXECUTE_NOT_ALLOWED")

    def test_grid_and_tree(self):
        self.select()
        info = self.ok(self.svc.call("tree", action="info", id="wnd[0]/usr/cntlIMAGE_CONTAINER/shellcont/shell/shellcont[0]/shell"))
        self.assertEqual(len(info["data"]["nodes"]), 3)
        self.ok(self.svc.call("tree", action="double_click", node_key="F00003",
                              id="wnd[0]/usr/cntlIMAGE_CONTAINER/shellcont/shell/shellcont[0]/shell"))
        self.assertEqual(self.ses.transaction, "SE16")
        g = self.ok(self.svc.call("grid", action="read", id="wnd[0]/usr/cntlGRID1/shellcont/shell", columns=["ZTERM"]))
        self.assertEqual(g["data"]["rows"][0], {"ZTERM": "Z001"})
        r = self.svc.call("grid", action="press_toolbar", id="wnd[0]/usr/cntlGRID1/shellcont/shell", button="&DELETE")
        self.assertEqual(r["status"], "blocked")


class Phase3to5Scenario(Env):
    def test_full_payment_terms_scenario(self):
        self.select()
        self.assertEqual(self.svc.call("begin_run", package_id="PT-Z030")["code"], "PACKAGE_NOT_APPROVED")
        self.approve()
        run_id = self.ok(self.svc.call("begin_run", package_id="PT-Z030"))["run_id"]
        self.assertEqual(self.svc.call("start_transaction", tcode="FS00")["code"], "OUT_OF_SCOPE_TRANSACTION")
        self.detail_screen()
        for fid, val in (("ctxtV_T052-ZTERM", "Z030"), ("txtV_T052-TEXT1", "Net 30 days"),
                         ("txtV_T052-ZTAG1", "30"), ("txtV_T052-ZPRZ1", "0")):
            self.ok(self.svc.call("set_text", id=f"wnd[0]/usr/{fid}", value=val))
        self.ok(self.svc.call("set_checkbox", id="wnd[0]/usr/chkV_T052-KOARD", selected=True))
        self.ok(self.svc.call("set_checkbox", id="wnd[0]/usr/chkV_T052-KOARK", selected=True))
        self.ok(self.svc.call("select", id="wnd[0]/usr/radV_T052-ZDART_B"))
        self.assertEqual(self.svc.call("set_text", id="wnd[1]/usr/ctxtKO008-TRKORR", value="S4DK900001")["code"],
                         "TRANSPORT_FIELD")
        r = self.ok(self.svc.call("send_key", key="save"))
        self.assertEqual(r["state"]["windows"][1]["title"], "Prompt for Customizing Request")
        self.assertEqual(self.svc.call("press", id="wnd[1]/tbar[0]/btn[8]")["status"], "blocked")  # create request
        t = self.ok(self.svc.call("assign_transport"))
        self.assertEqual(t["state"]["statusbar"]["text"], "Data was saved")
        self.assertEqual(self.ses.saved_log[0]["request"], "S4DK900123")
        self.ok(self.svc.call("checkpoint", label="Z030 saved", completed_changes=["Z030"]))
        v = self.ok(self.svc.call("verify_fields", expectations=[{"field": "V_T052-ZTERM", "expected": "Z030"},
                                                                 {"field": "V_T052-ZTAG1", "expected": "30"}]))
        self.assertTrue(v["passed"], v)
        # second save exceeds max_saves=1
        self.assertEqual(self.svc.call("send_key", key="save")["code"], "SAVE_NOT_ALLOWED")
        self.ok(self.svc.call("end_run", outcome="completed", summary="Z030 created"))
        doc = self.ok(self.svc.call("generate_documentation", run_id=run_id))["markdown"]
        self.assertIn("| Field entry | `wnd[0]/usr/txtV_T052-ZTAG1` | (empty) | 30 |", doc)
        self.assertIn("S4DK900123", doc)
        self.assertIn("PASSED", doc)
        pb = self.ok(self.svc.call("save_playbook_draft", name="obb8-from-run", from_run=run_id))
        self.assertIn({"intent": "assign_transport", "request": "{transport_request}"}, pb["playbook"]["steps"])
        self.assertTrue(self.svc.audit.verify()[0])

    def test_undeclared_value_halts_run(self):
        self.begin()
        self.detail_screen()
        r = self.svc.call("set_text", id="wnd[0]/usr/txtV_T052-ZTAG1", value="45")
        self.assertEqual(r["code"], "VALUE_NOT_APPROVED")
        self.assertTrue(r["halted"])
        self.assertEqual(self.svc.call("set_text", id="wnd[0]/usr/txtV_T052-ZTAG1", value="30")["code"], "RUN_HALTED")
        self.assertEqual(self.ok(self.svc.call("get_screen"))["status"], "ok")  # reads still allowed

    def test_existing_key_is_a_decision(self):
        self.begin()
        self.ses.terms["Z030"] = {"TEXT1": "Someone else's term", "ZTAG1": "30"}
        self.detail_screen()
        self.ok(self.svc.call("set_text", id="wnd[0]/usr/ctxtV_T052-ZTERM", value="Z030"))
        r = self.svc.call("send_key", key="save")
        self.assertEqual(r["diagnosis"]["findings"][0]["category"], "duplicate_key")
        self.assertTrue(r["diagnosis"]["must_stop"])

    def test_data_loss_popup_halts(self):
        self.begin()
        self.detail_screen()
        self.ok(self.svc.call("set_text", id="wnd[0]/usr/ctxtV_T052-ZTERM", value="Z030"))
        r = self.svc.call("send_key", key="back")
        self.assertTrue(r["halted"], r)
        self.assertEqual(self.svc.journal.active_run()["status"], "halted")

    def test_package_changed_after_approval(self):
        self.select()
        self.approve()
        p = self.tmp / "packages/z030.toml"
        p.write_text(p.read_text().replace('"30"', '"45"'))
        self.assertEqual(self.svc.call("begin_run", package_id="PT-Z030")["code"], "PACKAGE_CHANGED")

    def test_released_transport_rejected(self):
        self.begin()
        self.ses.requests["S4DK900123"] = "released"
        self.detail_screen()
        for fid, val in (("ctxtV_T052-ZTERM", "Z030"), ("txtV_T052-TEXT1", "Net 30 days")):
            self.ok(self.svc.call("set_text", id=f"wnd[0]/usr/{fid}", value=val))
        self.ok(self.svc.call("send_key", key="save"))
        r = self.svc.call("assign_transport")
        self.assertEqual(r["diagnosis"]["findings"][0]["category"], "transport")
        self.assertTrue(r["diagnosis"]["must_stop"])
        self.assertEqual(self.ses.saved_log, [])

    def test_retry_budget(self):
        self.begin()
        self.ok(self.svc.call("start_transaction", tcode="OBB8"))
        for _ in range(3):
            r = self.svc.call("set_text", id="wnd[0]/usr/ctxtV_T052-ZTERM", value="Z030")  # not on this screen
            self.assertEqual(r["status"], "error")
        self.assertTrue(r["halted"])
        self.assertIn("Retry budget", self.svc.journal.active_run()["halted_reason"])

    def test_session_identity_change_detected(self):
        self.begin()
        self.ses.client = "200"
        r = self.svc.call("get_screen")
        self.assertEqual(r["error"]["code"], "TARGET_CHANGED")


class ReliabilityTests(Env):
    timeout = 0.4

    def test_duplicate_command_not_reexecuted(self):
        self.select()
        cmd_ids = []
        orig = self.bridge.send

        def spy(cmd):
            cmd_ids.append(cmd)
            return orig(cmd)

        self.bridge.send = spy
        self.ok(self.svc.call("start_transaction", tcode="OBB8"))
        self.ok(self.svc.call("press", id="wnd[0]/tbar[1]/btn[5]"))
        self.ok(self.svc.call("set_text", id="wnd[0]/usr/ctxtV_T052-ZTERM", value="Z1"))
        self.ses.form["ZTERM"] = "CHANGED"
        orig(cmd_ids[-1])  # replay the exact signed command
        replay = self.bridge.wait_result(cmd_ids[-1]["command_id"], 1)
        self.assertIsNone(replay)  # known id: ignored, not executed again
        self.assertEqual(self.ses.form["ZTERM"], "CHANGED")
        # after an agent restart the ledger still prevents re-execution
        from sapagent.mock.agent import MockAgent
        self.agent.stop()
        self.agent = MockAgent(self.policy.bridge_dir, self.key, self.sap, self.tmp / "agent").start()
        orig(cmd_ids[-1])
        self.assertIsNone(self.bridge.wait_result(cmd_ids[-1]["command_id"], 1))
        self.assertEqual(self.ses.form["ZTERM"], "CHANGED")

    def test_timeout_then_recover(self):
        self.begin()
        self.sap.op_delays["session.start_transaction"] = 1.2
        r = self.svc.call("start_transaction", tcode="OBB8")
        self.assertEqual((r["status"], r["outcome"]), ("timeout", "unknown"))
        time.sleep(1.5)
        self.sap.op_delays.clear()
        rec = self.ok(self.svc.call("recover"))
        self.assertEqual(rec["reconciled"][0]["agent_state"], "done")
        self.assertEqual(rec["remaining_changes"], ["Z030"])
        self.assertEqual(rec["state"]["info"]["transaction"], "OBB8")

    def test_agent_offline_command_withdrawn(self):
        self.select()
        self.agent.paused = True
        r = self.svc.call("start_transaction", tcode="OBB8")
        self.assertEqual(r["outcome"], "unknown")  # a changing command is never assumed 'not run'
        self.agent.paused = False
        time.sleep(0.2)
        self.assertEqual(self.ses.transaction, "SESSION_MANAGER")  # withdrawn, never ran later
        rec = self.ok(self.svc.call("recover"))
        self.assertEqual(rec["reconciled"][0]["agent_state"], "never_seen")
        self.assertEqual(self.svc.journal.command(rec["reconciled"][0]["command_id"])["status"], "not_executed")

    def test_read_timeout_is_not_executed(self):
        self.select()
        self.agent.paused = True
        r = self.svc.call("get_messages")
        self.assertEqual(r["outcome"], "not_executed")
        self.agent.paused = False

    def test_crash_mid_command_halts_run(self):
        self.begin()
        self.sap.crash_on.add("session.start_transaction")
        r = self.svc.call("start_transaction", tcode="OBB8")
        self.assertEqual(r["outcome"], "unknown")
        # restart the agent (as a human would after a crash)
        from sapagent.mock.agent import MockAgent
        self.agent = MockAgent(self.policy.bridge_dir, self.key, self.sap, self.tmp / "agent").start()
        rec = self.ok(self.svc.call("recover"))
        self.assertEqual(rec["reconciled"][0]["agent_state"], "started")
        self.assertEqual(self.svc.journal.active_run()["status"], "halted")

    def test_expired_and_forged_commands(self):
        import json
        self.select()
        (self.bridge.inbox / "forged.cmd.json").write_text(json.dumps({"v": 1, "payload": "e30=", "hmac": "00" * 32}))
        r = self.bridge.wait_result("forged", 2)
        self.assertEqual(r["error"]["code"], "BAD_SIGNATURE")


if __name__ == "__main__":
    unittest.main()


class BatchTests(Env):
    def test_fill_form_full_entry_in_two_round_trips(self):
        run_id = self.begin()
        self.detail_screen()
        sent = []
        orig = self.bridge.send
        self.bridge.send = lambda c: (sent.append(c["op"]), orig(c))[1]
        r = self.ok(self.svc.call("fill_form", steps=[
            {"action": "set_text", "id": "wnd[0]/usr/ctxtV_T052-ZTERM", "value": "Z030"},
            {"action": "set_text", "id": "wnd[0]/usr/txtV_T052-TEXT1", "value": "Net 30 days"},
            {"action": "set_text", "id": "wnd[0]/usr/txtV_T052-ZTAG1", "value": "30"},
            {"action": "set_checkbox", "id": "wnd[0]/usr/chkV_T052-KOARD", "selected": True},
            {"action": "select", "id": "wnd[0]/usr/radV_T052-ZDART_B"},
            {"action": "key", "key": "save"}]))
        self.assertEqual(len(r["data"]["steps"]), 6)
        self.assertEqual(r["state"]["windows"][1]["title"], "Prompt for Customizing Request")
        self.ok(self.svc.call("assign_transport"))
        self.assertEqual(sent.count("batch"), 1)
        self.assertEqual(self.ses.saved_log[0]["values"]["ZTAG1"], "30")
        actions = [e for e in self.svc.audit.entries(run_id) if e["event"] == "action" and "batch_step" in e]
        self.assertEqual([e["new"] for e in actions[:3]], ["Z030", "Net 30 days", "30"])
        self.assertEqual(actions[0]["previous"], "")

    def test_batch_checks_every_step(self):
        self.begin()
        self.detail_screen()
        r = self.svc.call("fill_form", steps=[
            {"action": "set_text", "id": "wnd[0]/usr/ctxtV_T052-ZTERM", "value": "Z030"},
            {"action": "set_text", "id": "wnd[0]/usr/txtV_T052-ZTAG1", "value": "45"}])
        self.assertEqual(r["code"], "VALUE_NOT_APPROVED")
        self.assertEqual(self.ses.form, {})  # refused before anything was sent
        r = self.svc.call("fill_form", steps=[{"action": "key", "key": "save"},
                                              {"action": "set_text", "id": "wnd[0]/usr/ctxtV_T052-ZTERM", "value": "Z030"}])
        self.assertEqual(r["code"], "RUN_HALTED")  # previous refusal halted the run

    def test_batch_save_must_be_last_and_stops_on_block(self):
        self.begin()
        self.detail_screen()
        r = self.svc.call("fill_form", steps=[{"action": "key", "key": "save"},
                                              {"action": "set_text", "id": "wnd[0]/usr/ctxtV_T052-ZTERM", "value": "Z030"}])
        self.assertEqual(r["code"], "SAVE_NOT_ALLOWED")
        r = self.svc.call("fill_form", steps=[
            {"action": "set_text", "id": "wnd[0]/usr/ctxtV_T052-ZTERM", "value": "Z030"},
            {"action": "press", "id": "wnd[0]/tbar[0]/btn[3]"},
            {"action": "set_text", "id": "wnd[0]/usr/txtV_T052-ZTAG1", "value": "30"}])
        self.assertEqual(r["status"], "error")  # back opened the data-loss popup; next step fails
        self.assertTrue(r["halted"])

    def test_batch_can_end_with_reads(self):
        self.select()
        self.detail_screen()
        r = self.ok(self.svc.call("fill_form", steps=[
            {"action": "set_text", "id": "wnd[0]/usr/ctxtV_T052-ZTERM", "value": "Z1"},
            {"action": "read_control", "id": "wnd[0]/usr/ctxtV_T052-ZTERM"},
            {"action": "read_screen"}]))
        steps = r["data"]["steps"]
        self.assertEqual(steps[1]["data"]["text"], "Z1")
        self.assertIn("fields", steps[2]["data"]["summary"])

    def test_screenshot(self):
        self.select()
        r = self.ok(self.svc.call("screenshot", name="CFG-001"))
        self.assertTrue(Path(r["data"]["path"]).exists())
        self.assertEqual(self.svc.call("screenshot", name="../x")["status"], "error")

    def test_navigate_mode_batch_cannot_save(self):
        self.select()
        self.detail_screen()
        r = self.svc.call("fill_form", steps=[{"action": "set_text", "id": "wnd[0]/usr/ctxtV_T052-ZTERM", "value": "Z1"},
                                              {"action": "press", "id": "wnd[0]/tbar[0]/btn[11]"}])
        self.assertEqual(r["code"], "SAVE_NOT_ALLOWED")
