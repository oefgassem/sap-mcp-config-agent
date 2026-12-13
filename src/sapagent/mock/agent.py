"""Python twin of windows/SapBridgeAgent.ps1 driving MockSap.

It implements the same protocol (signed envelopes, ledger-based duplicate
protection, expiry, target re-validation, guard checks, hard denies), so the
macOS server is tested end to end without Windows.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from ..bridge import utcnow
from ..signing import SignatureError, seal, unseal
from .sap import MockError, MockSap

AGENT_VERSION = "mock-0.1.0"
HARD_DENY_TCODES = {"STMS", "STMS_IMPORT", "SE01", "SE09", "SE10", "SCC4", "SU01", "PFCG", "RZ10", "RZ11",
                    "SE38", "SA38", "SE37", "SE80", "SM59"}
HARD_DENY_TEXT = re.compile(r"releas|freigeb|\bimport", re.I)
EASY = {"SESSION_MANAGER", "S000", "SMEN"}
BATCH_OPS = {"control.focus", "control.set_text", "control.set_checkbox", "control.set_combo", "control.select",
             "control.press", "session.send_vkey", "screen.tree", "grid.read", "control.read", "screen.hardcopy"}


class MockAgent:
    def __init__(self, bridge_root: Path, key: bytes, sap: MockSap, state_dir: Path,
                 allowed_systems: list[str] | None = None, poll: float = 0.02):
        self.root = Path(bridge_root)
        self.inbox, self.outbox = self.root / "inbox", self.root / "outbox"
        self.key, self.sap, self.poll = key, sap, poll
        self.state_dir = Path(state_dir)
        self.processing = self.state_dir / "processing"
        for d in (self.inbox, self.outbox, self.processing):
            d.mkdir(parents=True, exist_ok=True)
        self.ledger_path = self.state_dir / "ledger.jsonl"
        self.allowed_systems = allowed_systems
        self._stop = threading.Event()
        self.seen: set[str] = set(self.ledger())
        self.seen_files: set[str] = set()
        self.thread: threading.Thread | None = None
        self.paused = False

    # ------------------------------------------------------------- ledger
    def ledger(self) -> dict:
        out = {}
        if self.ledger_path.exists():
            for line in self.ledger_path.read_text().splitlines():
                e = json.loads(line)
                out[e["command_id"]] = e
        return out

    def _ledger_write(self, entry: dict) -> None:
        with self.ledger_path.open("a") as fh:
            fh.write(json.dumps(entry) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    # ------------------------------------------------------------- loop
    def start(self):
        self.thread = threading.Thread(target=self.run_forever, daemon=True)
        self.thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self.thread:
            self.thread.join(timeout=2)

    def run_forever(self):
        last_hb = 0.0
        while not self._stop.is_set():
            if time.monotonic() - last_hb > 1:
                self.heartbeat()
                last_hb = time.monotonic()
            if not self.paused:
                self.process_once()
            time.sleep(self.poll)

    def heartbeat(self):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
        path = self.outbox / f"agent.heartbeat.{stamp}.json"
        path.write_text(json.dumps(seal({"time": utcnow(), "agent_version": AGENT_VERSION, "host": "mock",
                                         "pid": os.getpid()}, self.key)), encoding="utf-8")

    def process_once(self) -> int:
        """Same claim protocol as SapBridgeAgent.ps1: never delete on the share;
        read, verify, claim with outbox/<id>.claim, re-check the file is still
        there, run. Known file names and known command ids are never run again."""
        n = 0
        mailbox = self.inbox / "next.cmd.json"
        paths = [mailbox] if mailbox.exists() else []
        paths += [p for p in sorted(self.inbox.glob("*.cmd.json")) if p != mailbox]
        for path in paths:
            if path.name in self.seen_files:
                continue
            try:
                text = path.read_text()
            except FileNotFoundError:
                continue
            if path == mailbox:
                if '"empty"' in text and '"payload"' not in text:
                    continue
            else:
                self.seen_files.add(path.name)
            try:
                cmd = unseal(json.loads(text), self.key)
            except (SignatureError, json.JSONDecodeError) as exc:
                self.emit({"command_id": path.name.split(".")[0], "status": "rejected",
                           "error": {"code": "BAD_SIGNATURE", "message": str(exc)}})
                continue
            cid = cmd.get("command_id", "")
            if cid in self.seen:
                continue
            self.seen.add(cid)
            (self.outbox / f"{cid}.claim").write_text(utcnow())
            try:
                still = path.read_text() == text if path == mailbox else path.exists()
            except FileNotFoundError:
                still = False
            if not still:
                continue  # withdrawn between read and claim
            self.emit(self.execute(cmd))
            n += 1
        return n

    def emit(self, result: dict):
        result.setdefault("protocol", 1)
        result.setdefault("agent_version", AGENT_VERSION)
        # Written in place (no replace/rename on the share); the reader retries partial JSON.
        (self.outbox / f"{result['command_id']}.result.json").write_text(json.dumps(seal(result, self.key)), encoding="utf-8")

    # ------------------------------------------------------------- execute
    def execute(self, cmd: dict) -> dict:
        cid, op = cmd["command_id"], cmd["op"]
        started = utcnow()
        prior = self.ledger().get(cid)
        if prior:
            if prior.get("state") == "done":
                return {**prior["result"], "duplicate": True}
            return {"command_id": cid, "status": "rejected",
                    "error": {"code": "DUPLICATE_INTERRUPTED", "message": "Command started before and never finished; not re-executed."}}
        if datetime.fromisoformat(cmd["expires_at"]) < datetime.now(timezone.utc):
            return {"command_id": cid, "status": "rejected", "error": {"code": "EXPIRED", "message": "Command expired"}}
        if op != "ledger.status":
            self._ledger_write({"command_id": cid, "state": "started", "op": op, "time": started})
        if op in self.sap.op_delays:
            time.sleep(self.sap.op_delays[op])
        if op in self.sap.crash_on:
            self.sap.crash_on.discard(op)
            raise SystemExit("simulated agent crash")  # ledger says 'started', no result
        ses = None
        try:
            target = cmd.get("target")
            if target:
                ses = self.sap.session(target["connection"], target["session"])
                if ses.sid != target["sid"] or ses.client != target["client"]:
                    raise MockError("TARGET_CHANGED", f"Session is {ses.sid}/{ses.client}, expected {target['sid']}/{target['client']}")
                if self.allowed_systems is not None and f"{ses.sid}/{ses.client}" not in self.allowed_systems:
                    raise MockError("AGENT_ALLOWLIST", "System not in the agent's local allowlist")
                if ses.busy:
                    raise MockError("SESSION_BUSY", "Session busy")
            data = self.dispatch(op, cmd.get("args", {}), cmd.get("guard") or {}, ses)
            status = "blocked" if isinstance(data, dict) and data.get("blocked") else "ok"
            result = {"command_id": cid, "status": status, "data": data}
            if isinstance(data, dict) and data.get("failed"):
                result.update(status="error", error=data["error"])
        except MockError as exc:
            result = {"command_id": cid, "status": "error", "error": {"code": exc.code, "message": str(exc)}}
        result.update(started_at=started, finished_at=utcnow())
        if ses is not None:
            result["state"] = self.state(ses)
        if op != "ledger.status":
            self._ledger_write({"command_id": cid, "state": "done", "result": result, "time": utcnow()})
        return result

    @staticmethod
    def state(ses) -> dict:
        info = ses.info()
        return {"info": info, "busy": ses.busy, "statusbar": dict(ses.statusbar), "windows": ses.windows()}

    @staticmethod
    def guard_check(props: dict, guard: dict) -> dict | None:
        label = f"{props.get('Text', '')} {props.get('Tooltip', '')}".strip()
        if HARD_DENY_TEXT.search(label):
            return {"blocked": True, "reason": f"agent hard deny: '{label}'"}
        for pat in guard.get("deny", []):
            if re.search(pat, label, re.I):
                return {"blocked": True, "reason": f"'{label}' matches deny /{pat}/"}
        for pat in guard.get("save", []):
            if re.search(pat, label, re.I):
                if not guard.get("allow_save"):
                    return {"blocked": True, "reason": f"'{label}' is a save action outside an approved run"}
                return {"guard_class": "save", "label": label}
        return {"label": label}

    def dispatch(self, op: str, a: dict, guard: dict, ses):
        if op == "agent.ping":
            return {"agent_version": AGENT_VERSION, "time": utcnow()}
        if op == "ledger.status":
            e = self.ledger().get(a["command_id"])
            if not e:
                return {"state": "never_seen"}
            return {"state": e["state"], "result": e.get("result")}
        if op == "sessions.list":
            conns = []
            for ci, c in enumerate(self.sap.connections):
                sess = []
                for si, s in enumerate(c["sessions"]):
                    sess.append({"index": si, "busy": s.busy, "title": s.title(), **s.info()})
                conns.append({"index": ci, "description": c["description"],
                              "disabled_by_server": c["disabled_by_server"], "sessions": sess})
            return {"connections": conns}
        if op == "session.state":
            return {}
        if op == "batch":
            steps, items = [], a.get("steps", [])
            for i, st in enumerate(items):
                if st["op"] not in BATCH_OPS:
                    raise MockError("BATCH_OP_NOT_ALLOWED", st["op"])
                g = guard if i == len(items) - 1 else {**guard, "allow_save": False}  # save only as last step
                try:
                    d = self.dispatch(st["op"], st["args"], g, ses)
                except MockError as exc:
                    err = {"code": exc.code, "message": f"step {i}: {exc}"}
                    steps.append({"op": st["op"], "status": "error", "error": err})
                    return {"steps": steps, "failed": True, "error": err}
                if d.get("blocked"):
                    steps.append({"op": st["op"], "status": "blocked", "data": d})
                    return {"steps": steps, "blocked": True, "reason": f"step {i}: {d['reason']}"}
                steps.append({"op": st["op"], "status": "ok", "data": d})
            return {"steps": steps}
        if op == "screen.tree":
            return {"source": "GetObjectTree", "tree_json": ses.object_tree(a.get("root", "wnd[0]")), "truncated": False}
        if op == "screen.hardcopy":
            import re as _re
            if not _re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", a.get("name", "")):
                raise MockError("BAD_NAME", "bad screenshot name")
            d = self.root / "screenshots"
            d.mkdir(exist_ok=True)
            (d / f"{a['name']}.png").write_bytes(b"\x89PNG mock")
            return {"file": f"{a['name']}.png", "bytes": 9}
        if op == "control.read":
            p = ses.find(a["id"])
            return {"id": a["id"], "type": p["Type"], "text": p["Text"], "tooltip": p["Tooltip"],
                    "changeable": p["Changeable"], "selected": p.get("Selected"), "left_label": p.get("left_label")}
        if op == "control.set_text":
            if a["id"].endswith("okcd"):
                raise MockError("OKCODE_BLOCKED", "Use session.start_transaction")
            prev = ses.set_text(a["id"], a["value"])
            return {"previous": prev, "new": a["value"]}
        if op == "control.set_checkbox":
            prev = ses.set_checkbox(a["id"], a["selected"])
            return {"previous": prev, "new": a["selected"]}
        if op == "control.set_combo":
            prev = ses.set_combo(a["id"], a["key"])
            return {"previous": prev, "new": a["key"]}
        if op == "control.focus":
            ses.find(a["id"])
            return {"id": a["id"], "focused": True}
        if op in ("control.press", "control.select"):
            props = ses.find(a["id"])
            g = self.guard_check(props, guard)
            if g.get("blocked"):
                return g
            (ses.press if op == "control.press" else ses.select)(a["id"])
            return g
        if op == "session.send_vkey":
            if a["vkey"] == 11 and not guard.get("allow_save"):
                return {"blocked": True, "reason": "save key outside an approved run"}
            ses.vkey(a["vkey"], a.get("window", "wnd[0]"))
            return {"vkey": a["vkey"], "guard_class": "save" if a["vkey"] == 11 else None}
        if op == "session.start_transaction":
            tcode = a["tcode"].upper()
            if tcode in HARD_DENY_TCODES:
                raise MockError("AGENT_HARD_DENY", f"{tcode} is never opened by the agent")
            if ses.popup:
                raise MockError("MODAL_OPEN", "Close the dialog first")
            if ses.transaction not in EASY and not a.get("allow_leave"):
                raise MockError("WOULD_LEAVE_UNSAVED", "Leaving the transaction could discard unsaved changes")
            prev = ses.transaction
            ses.start_transaction(tcode)
            if ses.transaction != tcode and ses.statusbar["type"] == "E":
                return {"previous": prev, "new": ses.transaction, "confirmed": False}
            return {"previous": prev, "new": ses.transaction, "confirmed": ses.transaction == tcode}
        # grid -------------------------------------------------------------
        if op.startswith("grid."):
            p = ses.find(a["id"])
            if p.get("SubType") != "GridView":
                raise MockError("WRONG_TYPE", "Not a GridView")
            rows = ses.grid_rows()
            if op == "grid.info":
                return {"row_count": len(rows), "column_count": 3, "columns": ses.GRID_COLUMNS,
                        "column_titles": ["Payt Terms", "Explanation", "Days"], "current_cell": ses.grid_current,
                        "selected_rows": ses.grid_selected,
                        "toolbar": [{"id": "&MB_FILTER", "text": "Filter"}, {"id": "&DELETE", "text": "Delete Row"}]}
            if op == "grid.read":
                first, count = a.get("first_row", 0), a.get("row_count", 50)
                cols = a.get("columns") or ses.GRID_COLUMNS
                return {"rows": [{c: r.get(c, "") for c in cols} for r in rows[first:first + count]],
                        "first_row": first, "total_rows": len(rows)}
            if op == "grid.set_current_cell":
                ses.grid_current = [a["row"], a["column"]]
                return {"current_cell": ses.grid_current}
            if op == "grid.select_rows":
                ses.grid_selected = a["rows"]
                return {"selected_rows": a["rows"]}
            if op == "grid.press_toolbar":
                g = self.guard_check({"Text": a["button"].replace("&", "")}, guard)
                return g if g.get("blocked") else {"pressed": a["button"]}
            if op == "grid.double_click":
                return {"row": a["row"], "column": a["column"]}
            if op == "grid.modify_cell":
                raise MockError("READ_ONLY_GRID", "Grid is display-only")
        if op.startswith("tree."):
            nodes = ses.tree_nodes()
            if op == "tree.info":
                return {"tree_type": "Simple", "nodes": [{"key": k, **v, "expanded": k in ses.tree_expanded} for k, v in nodes.items()]}
            if a.get("node_key") not in nodes:
                raise MockError("NODE_NOT_FOUND", a.get("node_key"))
            if op == "tree.expand":
                ses.tree_expanded.add(a["node_key"])
                return {"expanded": a["node_key"]}
            if op == "tree.select":
                return {"selected": a["node_key"]}
            if op == "tree.double_click":
                text = nodes[a["node_key"]]["text"]
                g = self.guard_check({"Text": text}, guard)
                if g.get("blocked"):
                    return g
                tcode = text.split(" ")[0]
                if not nodes[a["node_key"]]["folder"]:
                    ses.start_transaction(tcode)
                return {"opened": text}
        if op.startswith("table."):
            p = ses.find(a["id"])
            if p["Type"] != "GuiTableControl":
                raise MockError("WRONG_TYPE", "Not a table control")
            rows = sorted(ses.terms.items())
            if op == "table.read":
                visible = rows[ses.table_scroll:ses.table_scroll + 10]
                return {"columns": [{"index": 0, "name": "V_T052-ZTERM", "title": "Payt Terms"},
                                    {"index": 1, "name": "V_T052-TEXT1", "title": "Explanation"}],
                        "row_count": len(rows), "visible_row_count": 10, "scroll_position": ses.table_scroll,
                        "rows": [[k, v["TEXT1"]] for k, v in visible]}
            if op == "table.scroll":
                prev = ses.table_scroll
                ses.table_scroll = max(0, min(a["position"], len(rows) - 1))
                return {"previous": prev, "new": ses.table_scroll}
            if op == "table.select_row":
                return {"row": a["row"], "selected": a.get("selected", True)}
            if op == "table.set_cell":
                raise MockError("NOT_CHANGEABLE", "Overview cells are display-only; use New Entries")
        raise MockError("UNKNOWN_OP", op)
