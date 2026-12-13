"""Core service behind the MCP tools: enforcement, execution, recovery."""
from __future__ import annotations

import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import PROTOCOL_VERSION, diagnostics, docs_gen, playbooks, screen
from .audit import AuditLog
from .bridge import FileBridge, utcnow
from .journal import Journal
from .packages import ApprovalStore, Package, find_packages
from .policy import (EASY_ACCESS, NAMED_KEYS, TRANSPORT_FIELD, Policy, PolicyViolation)
from .signing import load_key

MUTATING_OPS = {
    "control.set_text", "control.set_checkbox", "control.set_combo", "control.select", "control.press",
    "session.send_vkey", "session.start_transaction", "grid.set_current_cell", "grid.select_rows",
    "grid.double_click", "grid.press_toolbar", "grid.modify_cell", "tree.expand", "tree.select",
    "tree.double_click", "table.scroll", "table.set_cell", "table.select_row", "batch",
    "toolbar.press", "toolbar.press_context",
}
BATCH_KEYS = {"enter", "choose", "back", "value_help", "save", "cancel", "page_up", "page_down", "execute"}
GRID_ACTIONS = {"info": "grid.info", "read": "grid.read", "set_current_cell": "grid.set_current_cell",
                "select_rows": "grid.select_rows", "double_click": "grid.double_click",
                "press_toolbar": "grid.press_toolbar", "modify_cell": "grid.modify_cell"}
TREE_ACTIONS = {"info": "tree.info", "expand": "tree.expand", "select": "tree.select",
                "double_click": "tree.double_click"}
TOOLBAR_ACTIONS = {"info": "toolbar.info", "press": "toolbar.press", "press_context": "toolbar.press_context"}
TABLE_ACTIONS = {"read": "table.read", "scroll": "table.scroll", "set_cell": "table.set_cell",
                 "select_row": "table.select_row"}


def exp_ids_only(expectations: list[dict], node: dict) -> bool:
    """Labels are compared only when addressed by exact id, never by field name."""
    return any(e.get("id") == node["id"] for e in expectations)


class SapAgentService:
    def __init__(self, policy: Policy, bridge: FileBridge | None = None):
        self.policy = policy
        policy.state_dir.mkdir(parents=True, exist_ok=True)
        self.bridge = bridge or FileBridge(policy.bridge_dir, load_key(policy.key_file))
        self.journal = Journal(policy.state_dir / "journal.sqlite")
        self.audit = AuditLog(policy.state_dir / "audit" / "audit.jsonl")
        self.approvals = ApprovalStore(policy.state_dir)
        self.target: dict | None = None
        self.lock = threading.RLock()

    # ==================================================================
    # execution core
    # ==================================================================
    def _run(self) -> dict | None:
        return self.journal.active_run()

    def _package(self, run: dict | None) -> Package | None:
        if not run:
            return None
        pkgs = find_packages(self.policy.packages_dir)
        pkg = pkgs.get(run["package_id"])
        if not isinstance(pkg, Package) or pkg.sha256 != run["package_sha"]:
            raise PolicyViolation("PACKAGE_CHANGED", "The package file changed during the run. Stop.", halt=True)
        return pkg

    def _execute(self, op: str, args: dict | None = None, *, guard: dict | None = None,
                 timeout: float | None = None, needs_target: bool = True) -> dict:
        args = args or {}
        mutating = op in MUTATING_OPS
        if needs_target and not self.target:
            raise PolicyViolation("NO_SESSION", "No SAP session selected. Call sap_list_sessions and sap_select_session.")
        run = self._run()
        if mutating and run and run["status"] == "halted":
            raise PolicyViolation("RUN_HALTED", f"Run {run['run_id']} is halted: {run['halted_reason']}. "
                                  "A human must review SAP and run 'sapagent clear-halt'.")
        if mutating and run:
            pkg = self._package(run)
            if run["commands"] >= pkg.max_commands:
                raise PolicyViolation("COMMAND_BUDGET", f"Run reached max_commands={pkg.max_commands}.", halt=True)
        timeout = float(timeout or self.policy.command_timeout_s)
        attempts = 1 + (0 if mutating else int(self.policy.read_retries))
        last_id = None
        for _ in range(attempts):
            command_id = uuid.uuid4().hex
            last_id = command_id
            now = datetime.now(timezone.utc)
            cmd = {
                "protocol": PROTOCOL_VERSION, "command_id": command_id, "op": op, "args": args,
                "issued_at": now.isoformat(timespec="milliseconds"),
                "expires_at": (now + timedelta(seconds=timeout + self.policy.result_grace_s)).isoformat(timespec="milliseconds"),
                "timeout_ms": int(timeout * 1000), "target": self.target if needs_target else None,
                "guard": guard or self.policy.guard(allow_save=False),
            }
            self.journal.add_command(command_id, run["run_id"] if run else None, op, args, mutating)
            self.bridge.send(cmd)
            self.journal.mark_sent(command_id)
            result = self.bridge.wait_result(command_id, timeout + self.policy.result_grace_s)
            if result is not None:
                return self._after(cmd, result, run)
            claimed = self.bridge.withdraw(command_id)
            if mutating or claimed:
                # A changing command may have run even if no claim is visible yet.
                self.journal.finish_command(command_id, "unknown", None)
                status = "unknown"
            else:
                self.journal.finish_command(command_id, "not_executed", None)
                status = "not_executed"
            self.audit.append("timeout", command_id=command_id, op=op, status=status,
                              run_id=run["run_id"] if run else None)
            if mutating:
                break
        hb = self.bridge.heartbeat()
        return {"status": "timeout", "command_id": last_id, "outcome": status,
                "agent_heartbeat": hb,
                "next_step": ("The agent never picked the command up; check that it is running (sap_agent_status)."
                              if status == "not_executed" else
                              "Outcome unknown. Do NOT repeat the action; call sap_recover first.")}

    def _after(self, cmd: dict, result: dict, run: dict | None) -> dict:
        op, args = cmd["op"], cmd["args"]
        status = result.get("status", "error")
        self.journal.finish_command(cmd["command_id"], status, result)
        state = result.get("state") or {}
        data = result.get("data") or {}
        mutating = op in MUTATING_OPS
        info = state.get("info", {})
        entry = {"command_id": cmd["command_id"], "op": op, "status": status,
                 "run_id": run["run_id"] if run else None, "package_id": run["package_id"] if run else None,
                 "transaction": info.get("transaction"), "program": info.get("program"),
                 "screen": info.get("screen"), "statusbar": state.get("statusbar")}
        if op == "batch":
            # One audit entry per executed step, so batches document like single actions.
            for i, step in enumerate(data.get("steps", [])):
                sargs = args["steps"][i]["args"]
                sdata = step.get("data") or {}
                self.audit.append("action", **{**entry, "op": step.get("op"), "status": step.get("status"),
                                                "batch_step": i, "target": sargs.get("id") or sargs.get("vkey"),
                                                "previous": sdata.get("previous"), "new": sdata.get("new"),
                                                "error": step.get("error")})
        elif mutating:
            entry.update(target=args.get("id") or args.get("tcode") or args.get("vkey"),
                         previous=data.get("previous"), new=data.get("new"),
                         row=args.get("row"), column=args.get("column"), error=result.get("error"))
            self.audit.append("action", **entry)
        else:
            self.audit.append("read", **entry)
        out = {"status": status, "command_id": cmd["command_id"], "data": data, "state": state}
        if result.get("error"):
            out["error"] = result["error"]
        # -- stop detection --------------------------------------------
        if info.get("system") and self.target:
            if info["system"].upper() != self.target["sid"] or str(info.get("client")).zfill(3) != self.target["client"]:
                self._halt(run, "Session identity changed under the agent.")
                out["halted"] = bool(run)
                out["stop"] = "Session identity changed; reselect the session."
                self.target = None
        reason = self.policy.halt_reason(screen.state_texts(state))
        if (state.get("statusbar") or {}).get("type") in ("A", "X"):
            reason = reason or "SAP abort message"
        if reason:
            out["stop"] = reason
            if run:
                self._halt(run, reason)
                out["halted"] = True
        if mutating and run:
            self.journal.bump_run(run["run_id"], "commands")
            failed = status != "ok" or (state.get("statusbar") or {}).get("type") == "E"
            if failed:
                key = f"{op}:{args.get('id') or args.get('tcode') or args.get('vkey')}"
                if op == "batch":
                    failed_steps = [st for st in data.get("steps", []) if st.get("status") != "ok"]
                    sargs = args["steps"][len(data.get("steps", [])) - 1]["args"] if data.get("steps") else {}
                    key = f"{failed_steps[0]['op'] if failed_steps else 'batch'}:{sargs.get('id') or sargs.get('vkey')}"
                n = self.journal.record_failure(run["run_id"], key)
                out["retry_budget"] = {"step": key, "failures": n, "max": self.policy.max_retries_per_step}
                if n >= self.policy.max_retries_per_step:
                    self._halt(run, f"Retry budget exhausted for {key}")
                    out["halted"] = True
        if (state.get("statusbar") or {}).get("type") in ("E", "W", "A") or state.get("windows", [{}])[1:]:
            out["diagnosis"] = diagnostics.diagnose(state)
        return out

    def _halt(self, run: dict | None, reason: str) -> None:
        if run and run["status"] == "active":
            self.journal.update_run(run["run_id"], status="halted", halted_reason=reason)
            self.audit.append("halt", run_id=run["run_id"], package_id=run["package_id"], reason=reason)

    def _guarded(self, fn, *args, **kwargs) -> dict:
        with self.lock:
            try:
                return fn(*args, **kwargs)
            except PolicyViolation as exc:
                run = self._run()
                if exc.halt:
                    self._halt(run, f"{exc.code}: {exc}")
                self.audit.append("refused", code=exc.code, message=str(exc), run_id=run["run_id"] if run else None)
                return {"status": "refused", "code": exc.code, "message": str(exc),
                        "halted": bool(exc.halt and run), "must_stop": exc.halt}

    def call(self, tool: str, /, **kwargs) -> dict:
        method = getattr(self, f"t_{tool}", None)
        if method is None:
            raise KeyError(tool)
        return self._guarded(method, **kwargs)

    # helpers -----------------------------------------------------------
    def _write_context(self) -> tuple[dict | None, Package | None]:
        self.policy.require_mode("navigate")
        run = self._run()
        if run and run["status"] == "halted":
            raise PolicyViolation("RUN_HALTED", f"Run {run['run_id']} is halted: {run['halted_reason']}. "
                                  "A human must review SAP and run 'sapagent clear-halt'.")
        return run, self._package(run)

    def _check_value(self, control_id: str, value: str, run, pkg) -> None:
        if control_id.rstrip("/").endswith("okcd"):
            raise PolicyViolation("OKCODE_BLOCKED", "Do not type into the command field; use sap_start_transaction.")
        if TRANSPORT_FIELD.search(control_id):
            raise PolicyViolation("TRANSPORT_FIELD", "Transport requests are set only by sap_assign_transport.")
        if pkg is not None:
            pkg.check_value(control_id, value)

    def _save_allowed(self, run, pkg) -> bool:
        return bool(run and pkg and run["status"] == "active" and run["saves"] < pkg.max_saves
                    and self.policy.mode_allows("change"))

    def _note_save(self, run, out: dict) -> None:
        if run and out.get("status") == "ok":
            self.journal.bump_run(run["run_id"], "saves")
            self.journal.update_run(run["run_id"], dirty=0)

    def _mark_dirty(self, run, out: dict) -> None:
        if run and out.get("status") == "ok":
            self.journal.update_run(run["run_id"], dirty=1)

    # ==================================================================
    # Phase 1: connection and read-only inspection
    # ==================================================================
    def t_agent_status(self) -> dict:
        hb = self.bridge.heartbeat()
        age = None
        if hb and hb.get("time"):
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(hb["time"])).total_seconds()
        run = self._run()
        return {"status": "ok", "agent_online": age is not None and age < 45, "heartbeat_age_s": age,
                "heartbeat": hb, "max_mode": self.policy.max_mode, "target": self.target,
                "active_run": run, "unresolved_commands": len(self.journal.unresolved()),
                "approved_systems": [f"{s.sid}/{s.client}" for s in self.policy.systems]}

    def t_list_sessions(self) -> dict:
        out = self._execute("sessions.list", needs_target=False)
        for conn in out.get("data", {}).get("connections", []):
            for ses in conn.get("sessions", []):
                try:
                    self.policy.check_system(ses.get("system", ""), ses.get("client", ""), ses.get("title", ""))
                    ses["policy"] = "approved_sandbox"
                except PolicyViolation as exc:
                    ses["policy"] = f"refused: {exc.code}"
        return out

    def t_select_session(self, connection: int, session: int, expected_sid: str, expected_client: str) -> dict:
        listing = self._execute("sessions.list", needs_target=False)
        if listing["status"] != "ok":
            return listing
        expected_sid, expected_client = expected_sid.upper(), str(expected_client).zfill(3)
        for conn in listing["data"].get("connections", []):
            if conn["index"] != connection:
                continue
            if conn.get("disabled_by_server"):
                raise PolicyViolation("SCRIPTING_DISABLED", "Scripting is disabled by the server for this connection. "
                                      "Do not try to change it; ask the SAP administrator.", halt=True)
            for ses in conn.get("sessions", []):
                if ses["index"] != session:
                    continue
                sid, client = ses.get("system", "").upper(), str(ses.get("client", "")).zfill(3)
                if (sid, client) != (expected_sid, expected_client):
                    raise PolicyViolation("IDENTITY_MISMATCH",
                                          f"Expected {expected_sid}/{expected_client}, session shows {sid}/{client}.", halt=True)
                self.policy.check_system(sid, client, ses.get("title", ""))
                self.target = {"connection": connection, "session": session, "sid": sid, "client": client}
                self.audit.append("select_session", **self.target)
                return {"status": "ok", "target": self.target, "session": ses}
        raise PolicyViolation("SESSION_NOT_FOUND", f"No session {connection}/{session}.")

    def t_get_screen(self, window: str = "wnd[0]", detail: str = "summary", max_depth: int = 30) -> dict:
        out = self._execute("screen.tree", {"root": window, "max_depth": max_depth,
                                            "max_nodes": self.policy.max_tree_nodes})
        if out["status"] == "ok":
            nodes = screen.parse_tree_result(out["data"])
            data = {"source": out["data"].get("source"), "truncated": out["data"].get("truncated", False),
                    "summary": screen.summarize(nodes)}
            if detail == "tree":
                data["tree"] = nodes
            out["data"] = data
        return out

    def t_find_controls(self, query: str = "", types: list[str] | None = None, window: str = "wnd[0]") -> dict:
        out = self._execute("screen.tree", {"root": window, "max_depth": 40, "max_nodes": self.policy.max_tree_nodes})
        if out["status"] == "ok":
            out["data"] = {"matches": screen.find(screen.parse_tree_result(out["data"]), query, types)}
        return out

    def t_screenshot(self, name: str, window: str = "wnd[0]") -> dict:
        """Save SAP GUI's own capture of a window to <bridge>/screenshots/<name>.png."""
        out = self._execute("screen.hardcopy", {"name": name, "window": window})
        if out["status"] == "ok":
            out["data"]["path"] = str(self.bridge.root / "screenshots" / out["data"]["file"])
        return out

    def t_read_control(self, id: str) -> dict:
        return self._execute("control.read", {"id": id})

    def t_get_messages(self) -> dict:
        out = self._execute("session.state")
        if out["status"] == "ok":
            out["diagnosis"] = diagnostics.diagnose(out["state"])
        return out

    # ==================================================================
    # Phase 2: navigation and GUI interaction
    # ==================================================================
    def t_start_transaction(self, tcode: str) -> dict:
        run, pkg = self._write_context()
        tcode = self.policy.check_transaction(tcode, pkg.transactions if pkg else None)
        allow_leave = not (run and run["dirty"])
        return self._execute("session.start_transaction", {"tcode": tcode, "allow_leave": allow_leave})

    def t_set_text(self, id: str, value: str) -> dict:
        run, pkg = self._write_context()
        self._check_value(id, str(value), run, pkg)
        out = self._execute("control.set_text", {"id": id, "value": str(value)})
        self._mark_dirty(run, out)
        return out

    def t_set_checkbox(self, id: str, selected: bool) -> dict:
        run, pkg = self._write_context()
        out = self._execute("control.set_checkbox", {"id": id, "selected": bool(selected)})
        self._mark_dirty(run, out)
        return out

    def t_set_combo(self, id: str, key: str) -> dict:
        run, pkg = self._write_context()
        self._check_value(id, str(key), run, pkg)
        out = self._execute("control.set_combo", {"id": id, "key": str(key)})
        self._mark_dirty(run, out)
        return out

    def t_select(self, id: str) -> dict:
        run, pkg = self._write_context()
        out = self._execute("control.select", {"id": id},
                            guard=self.policy.guard(self._save_allowed(run, pkg), bool(pkg and pkg.allow_transport_create)))
        if out.get("data", {}).get("guard_class") == "save":
            self._note_save(run, out)
        return out

    def t_press(self, id: str) -> dict:
        run, pkg = self._write_context()
        if id.rstrip("/").endswith("tbar[0]/btn[11]") and not self._save_allowed(run, pkg):
            raise PolicyViolation("SAVE_NOT_ALLOWED", "Saving needs an active approved run with saves remaining.")
        out = self._execute("control.press", {"id": id},
                            guard=self.policy.guard(self._save_allowed(run, pkg), bool(pkg and pkg.allow_transport_create)))
        if out.get("data", {}).get("guard_class") == "save" or id.endswith("tbar[0]/btn[11]"):
            self._note_save(run, out)
        return out

    def t_send_key(self, key: str, window: str = "wnd[0]") -> dict:
        run, pkg = self._write_context()
        key = key.lower()
        if key not in NAMED_KEYS:
            raise PolicyViolation("UNKNOWN_KEY", f"Supported keys: {sorted(NAMED_KEYS)}")
        if key == "save" and not self._save_allowed(run, pkg):
            raise PolicyViolation("SAVE_NOT_ALLOWED", "Saving needs an active approved run with saves remaining.")
        if key == "execute":
            current = (self._execute("session.state")["state"].get("info", {}).get("transaction") or "").upper()
            allowed = {t.upper() for t in self.policy.execute_allowed_transactions} | set(pkg.transactions if pkg else [])
            if current not in allowed:
                raise PolicyViolation("EXECUTE_NOT_ALLOWED", f"F8/execute is not approved in {current}.")
        out = self._execute("session.send_vkey", {"vkey": NAMED_KEYS[key], "window": window},
                            guard=self.policy.guard(key == "save" and self._save_allowed(run, pkg)))
        if key == "save":
            self._note_save(run, out)
        return out

    def t_fill_form(self, steps: list[dict]) -> dict:
        """Several screen actions in one round trip; each step passes the same
        checks as the single-action tools. A save may only be the last step."""
        run, pkg = self._write_context()
        if not steps or len(steps) > 40:
            raise PolicyViolation("BAD_BATCH", "steps must contain 1..40 actions")
        out_steps, saving = [], False
        for i, st in enumerate(steps):
            action, cid = st.get("action"), st.get("id", "")
            last = i == len(steps) - 1
            if action == "set_text":
                self._check_value(cid, str(st.get("value", "")), run, pkg)
                out_steps.append({"op": "control.set_text", "args": {"id": cid, "value": str(st.get("value", ""))}})
            elif action == "set_checkbox":
                out_steps.append({"op": "control.set_checkbox", "args": {"id": cid, "selected": bool(st.get("selected"))}})
            elif action == "set_combo":
                self._check_value(cid, str(st.get("key", "")), run, pkg)
                out_steps.append({"op": "control.set_combo", "args": {"id": cid, "key": str(st.get("key", ""))}})
            elif action == "select":
                out_steps.append({"op": "control.select", "args": {"id": cid}})
            elif action == "focus":
                out_steps.append({"op": "control.focus", "args": {"id": cid}})
            elif action == "press":
                if cid.rstrip("/").endswith("tbar[0]/btn[11]"):
                    if not (last and self._save_allowed(run, pkg)):
                        raise PolicyViolation("SAVE_NOT_ALLOWED", "Save only as the last step of an approved run with saves left.")
                    saving = True
                out_steps.append({"op": "control.press", "args": {"id": cid}})
            elif action == "read_screen":
                out_steps.append({"op": "screen.tree", "args": {"root": st.get("window", "wnd[0]"), "max_depth": 30,
                                                                "max_nodes": self.policy.max_tree_nodes}})
            elif action == "read_grid":
                out_steps.append({"op": "grid.read", "args": {"id": cid, "columns": st.get("columns"),
                                                              "first_row": st.get("first_row", 0),
                                                              "row_count": st.get("row_count", 50)}})
            elif action == "screenshot":
                out_steps.append({"op": "screen.hardcopy", "args": {"name": str(st.get("name", "")), "window": st.get("window", "wnd[0]")}})
            elif action == "read_control":
                out_steps.append({"op": "control.read", "args": {"id": cid}})
            elif action == "key":
                key = str(st.get("key", "")).lower()
                if key not in BATCH_KEYS:
                    raise PolicyViolation("UNKNOWN_KEY", f"Keys allowed in a batch: {sorted(BATCH_KEYS)}")
                if key == "save":
                    if not (last and self._save_allowed(run, pkg)):
                        raise PolicyViolation("SAVE_NOT_ALLOWED", "Save only as the last step of an approved run with saves left.")
                    saving = True
                out_steps.append({"op": "session.send_vkey", "args": {"vkey": NAMED_KEYS[key], "window": st.get("window", "wnd[0]")}})
            else:
                raise PolicyViolation("UNKNOWN_ACTION", f"Step {i}: action must be set_text, set_checkbox, set_combo, select, press, key, read_screen, read_grid, read_control or screenshot")
        allow_save = self._save_allowed(run, pkg) and (saving or out_steps[-1]["op"] in ("control.press", "control.select"))
        out = self._execute("batch", {"steps": out_steps},
                            guard=self.policy.guard(allow_save, bool(pkg and pkg.allow_transport_create)))
        if any(s.get("op") in ("control.set_text", "control.set_checkbox", "control.set_combo", "control.select")
               for s in out_steps):
            self._mark_dirty(run, out)
        done = out.get("data", {}).get("steps", [])
        for step in done:  # return screen reads in the same compact form as sap_get_screen
            if step.get("op") == "screen.tree" and step.get("status") == "ok":
                step["data"] = {"summary": screen.summarize(screen.parse_tree_result(step.get("data") or {}))}
        if saving or any((s.get("data") or {}).get("guard_class") == "save" for s in done):
            if out.get("status") == "ok":
                self._note_save(run, out)
        return out

    def _sub(self, table: dict, action: str, args: dict, value_field: str | None = None) -> dict:
        if action not in table:
            raise PolicyViolation("UNKNOWN_ACTION", f"Supported actions: {sorted(table)}")
        op = table[action]
        run, pkg = (self._write_context() if op in MUTATING_OPS else (None, None))
        if value_field and args.get(value_field) is not None:
            self._check_value(args["id"], str(args[value_field]), run, pkg)
        guard = self.policy.guard(self._save_allowed(run, pkg)) if op in MUTATING_OPS else None
        out = self._execute(op, {k: v for k, v in args.items() if v is not None}, guard=guard)
        if value_field:
            self._mark_dirty(run, out)
        if out.get("data", {}).get("guard_class") == "save":
            self._note_save(run, out)
        return out

    def t_grid(self, action: str, id: str, row: int | None = None, column: str | None = None,
               rows: list[int] | None = None, value: str | None = None, button: str | None = None,
               first_row: int | None = None, row_count: int | None = None, columns: list[str] | None = None) -> dict:
        return self._sub(GRID_ACTIONS, action, {"id": id, "row": row, "column": column, "rows": rows, "value": value,
                                                "button": button, "first_row": first_row, "row_count": row_count,
                                                "columns": columns},
                         value_field="value" if action == "modify_cell" else None)

    def t_toolbar(self, action: str, id: str, button: str | None = None, item_text: str | None = None) -> dict:
        return self._sub(TOOLBAR_ACTIONS, action, {"id": id, "button": button, "item_text": item_text})

    def t_tree(self, action: str, id: str, node_key: str | None = None, max_nodes: int | None = None) -> dict:
        return self._sub(TREE_ACTIONS, action, {"id": id, "node_key": node_key, "max_nodes": max_nodes})

    def t_table(self, action: str, id: str, row: int | None = None, column: int | None = None,
                value: str | None = None, position: int | None = None, selected: bool | None = None) -> dict:
        return self._sub(TABLE_ACTIONS, action, {"id": id, "row": row, "column": column, "value": value,
                                                 "position": position, "selected": selected},
                         value_field="value" if action == "set_cell" else None)

    # ==================================================================
    # Phase 3: approved customizing and transports
    # ==================================================================
    def t_list_packages(self) -> dict:
        out = []
        for pid, pkg in find_packages(self.policy.packages_dir).items():
            if isinstance(pkg, str):
                out.append({"id": pid, "error": pkg})
                continue
            rec = self.approvals.get(pkg.id)
            state = "not_approved"
            if rec:
                state = "approved" if rec["sha256"] == pkg.sha256 else "changed_since_approval"
            if pkg.is_expired():
                state = "expired"
            out.append({"id": pkg.id, "title": pkg.title, "system": f"{pkg.sid}/{pkg.client}",
                        "approval": state, "path": str(pkg.path)})
        return {"status": "ok", "packages": out}

    def t_get_package(self, package_id: str) -> dict:
        pkg = find_packages(self.policy.packages_dir).get(package_id)
        if not isinstance(pkg, Package):
            raise PolicyViolation("PACKAGE_NOT_FOUND", f"No valid package {package_id}.")
        return {"status": "ok", "package": pkg.summary(), "approval": self.approvals.get(package_id)}

    def t_propose_package(self, filename: str, toml_text: str) -> dict:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}\.toml", filename):
            raise PolicyViolation("BAD_FILENAME", "filename must be a plain name ending in .toml")
        target = self.policy.packages_dir / "proposed" / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            raise PolicyViolation("EXISTS", f"{target} exists; choose a new filename.")
        target.write_text(toml_text, encoding="utf-8")
        try:
            pkg = Package.load(target)
        except Exception as exc:
            target.unlink()
            return {"status": "invalid", "error": str(exc)}
        self.audit.append("package_proposed", package_id=pkg.id, sha256=pkg.sha256, path=str(target))
        return {"status": "ok", "package": pkg.summary(),
                "next_step": f"Ask the user to review the file and run: sapagent approve {target}"}

    def t_begin_run(self, package_id: str) -> dict:
        self.policy.require_mode("change")
        if not self.target:
            raise PolicyViolation("NO_SESSION", "Select the sandbox session first.")
        if self._run():
            raise PolicyViolation("RUN_ACTIVE", f"Run {self._run()['run_id']} is still open; end it first.")
        pkg = find_packages(self.policy.packages_dir).get(package_id)
        if not isinstance(pkg, Package):
            raise PolicyViolation("PACKAGE_NOT_FOUND", f"No valid package {package_id}.")
        approval = self.approvals.require(pkg)
        if (pkg.sid, pkg.client) != (self.target["sid"], self.target["client"]):
            raise PolicyViolation("PACKAGE_SYSTEM_MISMATCH",
                                  f"Package is for {pkg.sid}/{pkg.client}, session is {self.target['sid']}/{self.target['client']}.")
        self.policy.check_system(pkg.sid, pkg.client)
        for tcode in pkg.transactions:
            self.policy.check_transaction(tcode, None)
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:6]
        self.journal.create_run(run_id, pkg.id, pkg.sha256, pkg.sid, pkg.client)
        self.audit.append("run_started", run_id=run_id, package_id=pkg.id, sha256=pkg.sha256,
                          approved_by=approval["approved_by"], approved_at=approval["approved_at"],
                          transport_request=pkg.transport_request)
        state = self._execute("session.state")
        self.journal.add_checkpoint(run_id, "start", "run started", state.get("state", {}))
        return {"status": "ok", "run_id": run_id, "package": pkg.summary(), "state": state.get("state")}

    def t_assign_transport(self) -> dict:
        run, pkg = self._write_context()
        if not run or run["status"] != "active":
            raise PolicyViolation("NO_RUN", "Transport assignment needs an active run.")
        if not pkg.transport_request:
            raise PolicyViolation("NO_TRANSPORT_IN_PACKAGE",
                                  "The package names no transport request. Stop and ask the user which request to use.", halt=True)
        # The prompt is normally wnd[1], but some view maintenances (e.g. GJ63, which keeps its
        # company-code popup open) raise it as wnd[2]. Use the topmost popup that holds it.
        wnd, fields = None, []
        probe = self._execute("session.state")
        popups = [w.get("id") for w in (probe.get("state") or {}).get("windows", [])
                  if w.get("id") in ("wnd[1]", "wnd[2]", "wnd[3]")]
        for w in sorted(popups, reverse=True):
            tree = self._execute("screen.tree", {"root": w, "max_depth": 20, "max_nodes": 500})
            if tree["status"] != "ok":
                continue
            nodes = screen.flatten(screen.parse_tree_result(tree["data"]))
            # The real dialog (KO008) also shows read-only KO008-* fields (object text, request
            # type, description); only the input-ready request field counts.
            found = [n for n in nodes if n["type"] in ("GuiCTextField", "GuiTextField")
                     and TRANSPORT_FIELD.search(n["id"]) and n.get("changeable")]
            if found:
                wnd, fields = w, found
                break
        if wnd is None:
            raise PolicyViolation("NO_TRANSPORT_POPUP", "No transport dialog is open (wnd[1..3]).")
        if len(fields) != 1:
            raise PolicyViolation("TRANSPORT_FIELD_AMBIGUOUS", f"Expected one request field in {wnd}, found {len(fields)}.", halt=True)
        set_out = self._execute("control.set_text", {"id": fields[0]["id"], "value": pkg.transport_request})
        if set_out["status"] != "ok":
            return set_out
        out = self._execute("control.press", {"id": f"{wnd}/tbar[0]/btn[0]"},
                            guard=self.policy.guard(allow_save=True))
        self.audit.append("transport_assigned", run_id=run["run_id"], package_id=pkg.id,
                          request=pkg.transport_request, status=out["status"],
                          statusbar=out.get("state", {}).get("statusbar"))
        out["transport_request"] = pkg.transport_request
        out["note"] = "Request assigned only. The agent never releases or imports transports."
        return out

    def t_checkpoint(self, label: str, note: str = "", completed_changes: list[str] | None = None) -> dict:
        run = self._run()
        if not run:
            raise PolicyViolation("NO_RUN", "Checkpoints belong to an active run.")
        state = self._execute("session.state")
        st = {**state.get("state", {}), "completed_changes": completed_changes or []}
        cp = self.journal.add_checkpoint(run["run_id"], label, note, st)
        self.audit.append("checkpoint", run_id=run["run_id"], label=label, note=note,
                          completed_changes=completed_changes or [])
        return {"status": "ok", "checkpoint_id": cp, "state": state.get("state")}

    def t_end_run(self, outcome: str = "completed", summary: str = "") -> dict:
        run = self._run()
        if not run:
            raise PolicyViolation("NO_RUN", "No active run.")
        if run["status"] == "halted" and outcome == "completed":
            raise PolicyViolation("RUN_HALTED", "A halted run cannot be completed; end it as 'abandoned' or ask a human to clear the halt.")
        if outcome not in ("completed", "abandoned"):
            raise PolicyViolation("BAD_OUTCOME", "outcome must be completed or abandoned")
        self.journal.update_run(run["run_id"], status=outcome, ended_at=utcnow(), summary=summary)
        self.audit.append("run_ended", run_id=run["run_id"], package_id=run["package_id"], outcome=outcome,
                          summary=summary, unsaved_changes=bool(run["dirty"]))
        return {"status": "ok", "run_id": run["run_id"], "outcome": outcome,
                "warning": "Unsaved edits were left on screen." if run["dirty"] else None}

    # ==================================================================
    # Phase 4: troubleshooting, recovery, validation
    # ==================================================================
    def t_diagnose(self) -> dict:
        out = self._execute("session.state")
        run = self._run()
        out["diagnosis"] = diagnostics.diagnose(out.get("state", {}))
        out["run"] = run
        return out

    def t_recover(self) -> dict:
        reconciled = []
        for cmd in self.journal.unresolved():
            q = self._execute("ledger.status", {"command_id": cmd["command_id"]}, needs_target=False)
            agent_state = q.get("data", {}).get("state")
            if agent_state == "done":
                self.journal.finish_command(cmd["command_id"], "ok_late", q["data"].get("result"))
            elif agent_state == "never_seen":
                self.bridge.withdraw(cmd["command_id"], claim_grace=0)
                self.journal.finish_command(cmd["command_id"], "not_executed", None)
            elif agent_state == "started":
                self.journal.finish_command(cmd["command_id"], "interrupted", None)
                self._halt(self._run(), f"Command {cmd['op']} was interrupted mid-execution; SAP state must be checked by a human.")
            reconciled.append({"command_id": cmd["command_id"], "op": cmd["op"], "agent_state": agent_state})
            self.audit.append("recovered", command_id=cmd["command_id"], op=cmd["op"], agent_state=agent_state)
        state = self._execute("session.state") if self.target else {"state": None}
        run = self._run()
        result = {"status": "ok", "reconciled": reconciled, "state": state.get("state"), "run": run}
        if state.get("state"):
            result["diagnosis"] = diagnostics.diagnose(state["state"])
        if run:
            cps = self.journal.checkpoints(run["run_id"])
            result["last_checkpoint"] = cps[-1] if cps else None
            pkg = self._package(run)
            done = set(cps[-1]["state"].get("completed_changes", [])) if cps else set()
            result["remaining_changes"] = [c.key for c in pkg.changes if c.key not in done]
        return result

    def t_verify_fields(self, expectations: list[dict], label: str = "verification", window: str = "wnd[0]") -> dict:
        """expectations: [{"id": "...", "expected": "..."} | {"field": "V_T052-ZTERM", "expected": "..."}]"""
        out = self._execute("screen.tree", {"root": window, "max_depth": 40, "max_nodes": self.policy.max_tree_nodes})
        if out["status"] != "ok":
            return out
        from .policy import field_name
        nodes = [n for n in screen.flatten(screen.parse_tree_result(out["data"]))
                 if n["type"] in screen.FIELD_TYPES or n["type"] == "GuiLabel" and exp_ids_only(expectations, n)]
        checks = []
        for exp in expectations:
            matches = [n for n in nodes if (exp.get("id") and n["id"] == exp["id"]) or
                       (exp.get("field") and field_name(n["id"]).upper() == exp["field"].upper())]
            if not matches:
                checks.append({**exp, "actual": None, "passed": False, "reason": "control not found"})
                continue
            n = matches[0]
            actual = n.get("selected") if isinstance(exp.get("expected"), bool) else (n.get("text") or "").strip()
            checks.append({**exp, "id": n["id"], "actual": actual, "passed": actual == exp.get("expected")})
        passed = all(c["passed"] for c in checks)
        run = self._run()
        self.journal.add_verification(run["run_id"] if run else None, label, passed, {"checks": checks})
        self.audit.append("verification", run_id=run["run_id"] if run else None, label=label, passed=passed, checks=checks)
        return {"status": "ok", "passed": passed, "checks": checks}

    def t_run_status(self, run_id: str | None = None) -> dict:
        run = self.journal.run(run_id) if run_id else self._run()
        if not run:
            return {"status": "ok", "run": None, "recent_runs": self.journal.runs()[:10]}
        return {"status": "ok", "run": run, "checkpoints": self.journal.checkpoints(run["run_id"]),
                "verifications": self.journal.verifications(run["run_id"])}

    # ==================================================================
    # Phase 5: documentation and playbooks
    # ==================================================================
    def t_generate_documentation(self, run_id: str) -> dict:
        run = self.journal.run(run_id)
        if not run:
            raise PolicyViolation("RUN_NOT_FOUND", run_id)
        pkg = find_packages(self.policy.packages_dir).get(run["package_id"])
        md = docs_gen.build(run, pkg if isinstance(pkg, Package) else None, self.audit.entries(run_id),
                            self.journal.checkpoints(run_id), self.journal.verifications(run_id))
        path = self.policy.state_dir / "docs" / f"{run_id}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(md, encoding="utf-8")
        return {"status": "ok", "path": str(path), "markdown": md}

    def t_list_playbooks(self) -> dict:
        return {"status": "ok", "playbooks": playbooks.list_all(self.policy.playbooks_dir)}

    def t_get_playbook(self, name: str) -> dict:
        return {"status": "ok", "playbook": playbooks.get(self.policy.playbooks_dir, name)}

    def t_save_playbook_draft(self, name: str, playbook: dict | None = None, from_run: str | None = None) -> dict:
        if from_run:
            run = self.journal.run(from_run)
            if not run:
                raise PolicyViolation("RUN_NOT_FOUND", from_run)
            pkg = find_packages(self.policy.packages_dir).get(run["package_id"])
            playbook = playbooks.from_run(name, run, pkg if isinstance(pkg, Package) else None, self.audit.entries(from_run))
        if not playbook:
            raise PolicyViolation("NO_CONTENT", "Give playbook content or from_run.")
        path = playbooks.save_draft(self.policy.playbooks_dir, name, playbook)
        return {"status": "ok", "path": str(path), "playbook": playbook,
                "note": "Saved as a draft. A human promotes drafts into playbooks/."}
