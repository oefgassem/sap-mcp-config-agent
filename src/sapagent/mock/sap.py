"""A small simulated SAP GUI session.

Screens: SAP Easy Access, OBB8 payment terms (table control overview, detail
screen, transport dialog), SE16 ALV grid display of T052. Field names and
message numbers are illustrative; they mimic the shapes the real scripting
API returns, not a particular SAP release.
"""
from __future__ import annotations

import copy
import json


def node(id, type, text="", name="", tooltip="", changeable=False, children=None, **extra):
    n = {"Id": f"/app/con[0]/ses[0]/{id}", "Type": type, "Name": name or id.split("/")[-1],
         "Text": text, "Tooltip": tooltip, "Changeable": changeable}
    n.update(extra)
    return {"properties": n, "children": children or []}


class MockError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class MockSession:
    def __init__(self, sid="S4D", client="100", user="CONSULT01"):
        self.sid, self.client, self.user = sid, client, user
        self.busy = False
        self.screen = "easy"
        self.form: dict = {}
        self.popup: str | None = None
        self.statusbar = {"text": "", "type": "", "id": "", "number": "", "params": []}
        self.terms = {"Z001": {"TEXT1": "Payable immediately", "ZTAG1": "0"},
                      "Z014": {"TEXT1": "Net 14 days", "ZTAG1": "14"}}
        self.requests = {"S4DK900123": "modifiable", "S4DK900001": "released"}
        self.saved_log: list[dict] = []
        self.table_scroll = 0
        self.grid_current = None
        self.grid_selected: list[int] = []
        self.tree_expanded: set[str] = set()

    # ----------------------------------------------------------- info
    @property
    def transaction(self):
        return {"easy": "SESSION_MANAGER", "obb8_list": "OBB8", "obb8_detail": "OBB8", "se16": "SE16"}[self.screen]

    def info(self):
        prog = {"easy": ("SAPLSMTR_NAVIGATION", "0100"), "obb8_list": ("SAPL0F52", "0100"),
                "obb8_detail": ("SAPL0F52", "0200"), "se16": ("SAPLSE16N", "0100")}[self.screen]
        return {"system": self.sid, "client": self.client, "user": self.user, "language": "EN",
                "transaction": self.transaction, "program": prog[0], "screen": prog[1]}

    def title(self):
        return {"easy": "SAP Easy Access", "obb8_list": 'Change View "Terms of Payment": Overview',
                "obb8_detail": 'New Entries: Details of Added Entries', "se16": "Data Browser: Table T052"}[self.screen]

    def msg(self, type_, id_, number, text):
        self.statusbar = {"text": text, "type": type_, "id": id_, "number": number, "params": []}

    # ----------------------------------------------------------- tree
    def toolbar(self):
        btns = [node("wnd[0]/tbar[0]/okcd", "GuiOkCodeField", changeable=True),
                node("wnd[0]/tbar[0]/btn[0]", "GuiButton", tooltip="Enter"),
                node("wnd[0]/tbar[0]/btn[11]", "GuiButton", tooltip="Save (Ctrl+S)"),
                node("wnd[0]/tbar[0]/btn[3]", "GuiButton", tooltip="Back (F3)"),
                node("wnd[0]/tbar[0]/btn[12]", "GuiButton", tooltip="Cancel (F12)")]
        app = []
        if self.screen == "obb8_list":
            app = [node("wnd[0]/tbar[1]/btn[5]", "GuiButton", text="New Entries", tooltip="New Entries (F5)"),
                   node("wnd[0]/tbar[1]/btn[14]", "GuiButton", tooltip="Delete (Shift+F2)"),
                   node("wnd[0]/tbar[1]/btn[2]", "GuiButton", tooltip="Details (F2)")]
        return [node("wnd[0]/tbar[0]", "GuiToolbar", children=btns), node("wnd[0]/tbar[1]", "GuiToolbar", children=app)]

    def usr(self):
        f = self.form
        if self.screen == "easy":
            keys = ["F00001", "F00002", "F00003"]
            return [node("wnd[0]/usr/cntlIMAGE_CONTAINER/shellcont/shell/shellcont[0]/shell", "GuiShell",
                         SubType="Tree", name="shell")]
        if self.screen == "obb8_list":
            rows = []
            items = sorted(self.terms.items())[self.table_scroll:]
            for r, (k, v) in enumerate(items[:10]):
                rows += [node(f"wnd[0]/usr/tblSAPL0F52TCTRL_V_T052/txtV_T052-ZTERM[0,{r}]", "GuiTextField", text=k),
                         node(f"wnd[0]/usr/tblSAPL0F52TCTRL_V_T052/txtV_T052-TEXT1[1,{r}]", "GuiTextField", text=v["TEXT1"])]
            return [node("wnd[0]/usr/tblSAPL0F52TCTRL_V_T052", "GuiTableControl", name="SAPL0F52TCTRL_V_T052", children=rows)]
        if self.screen == "obb8_detail":
            def lbl(fid, text):
                return {"left_label": text}
            return [
                node("wnd[0]/usr/lblV_T052-ZTERM", "GuiLabel", text="Payt Terms"),
                node("wnd[0]/usr/ctxtV_T052-ZTERM", "GuiCTextField", text=f.get("ZTERM", ""), changeable=True,
                     **lbl("ZTERM", "Payt Terms"), Required=True),
                node("wnd[0]/usr/txtV_T052-TEXT1", "GuiTextField", text=f.get("TEXT1", ""), changeable=True,
                     **lbl("TEXT1", "Own explanation")),
                node("wnd[0]/usr/chkV_T052-KOARD", "GuiCheckBox", text="Customer", changeable=True,
                     Selected=f.get("KOARD", False)),
                node("wnd[0]/usr/chkV_T052-KOARK", "GuiCheckBox", text="Supplier", changeable=True,
                     Selected=f.get("KOARK", False)),
                node("wnd[0]/usr/radV_T052-ZDART_B", "GuiRadioButton", text="Document date", changeable=True,
                     Selected=f.get("ZDART", "") == "B"),
                node("wnd[0]/usr/radV_T052-ZDART_C", "GuiRadioButton", text="Posting date", changeable=True,
                     Selected=f.get("ZDART", "") == "C"),
                node("wnd[0]/usr/txtV_T052-ZTAG1", "GuiTextField", text=f.get("ZTAG1", ""), changeable=True,
                     **lbl("ZTAG1", "No. of days")),
                node("wnd[0]/usr/txtV_T052-ZPRZ1", "GuiTextField", text=f.get("ZPRZ1", ""), changeable=True,
                     **lbl("ZPRZ1", "Percentage")),
                node("wnd[0]/usr/cmbV_T052-ZSCHF", "GuiComboBox", text=f.get("ZSCHF", ""), changeable=True,
                     Key=f.get("ZSCHF", ""), **lbl("ZSCHF", "Payment block")),
            ]
        if self.screen == "se16":
            return [node("wnd[0]/usr/cntlGRID1/shellcont/shell", "GuiShell", SubType="GridView", name="shell")]
        return []

    def window_nodes(self):
        out = [node("wnd[0]", "GuiMainWindow", text=self.title(), children=[
            node("wnd[0]/mbar", "GuiMenubar", children=[node("wnd[0]/mbar/menu[0]", "GuiMenu", text="Table View", children=[
                node("wnd[0]/mbar/menu[0]/menu[5]", "GuiMenu", text="Delete")])]),
            *self.toolbar(), node("wnd[0]/usr", "GuiUserArea", children=self.usr()),
            node("wnd[0]/sbar", "GuiStatusbar", text=self.statusbar["text"])])]
        if self.popup == "transport":
            out.append(node("wnd[1]", "GuiModalWindow", text="Prompt for Customizing Request", children=[
                node("wnd[1]/usr", "GuiUserArea", children=[
                    node("wnd[1]/usr/lblKO008-TRKORR", "GuiLabel", text="Request"),
                    node("wnd[1]/usr/txtKO008-OBJ_TEXT", "GuiTextField", text="View Maintenance: Data", changeable=False),
                    node("wnd[1]/usr/txtKO008-OBJ_NAME", "GuiTextField", text="V_T001", changeable=False),
                    node("wnd[1]/usr/ctxtKO008-TRKORR", "GuiCTextField", text=self.form.get("_TRKORR", ""), changeable=True),
                    node("wnd[1]/usr/txtKO008-TRFUNCTN_L", "GuiTextField", text="Customizing Request", changeable=False),
                    node("wnd[1]/usr/txtKO008-AS4TEXT", "GuiTextField", text="Other project", changeable=False),
                    node("wnd[1]/usr/lblTEXT", "GuiLabel", text="Customizing request")]),
                node("wnd[1]/tbar[0]", "GuiToolbar", children=[
                    node("wnd[1]/tbar[0]/btn[0]", "GuiButton", tooltip="Continue (Enter)"),
                    node("wnd[1]/tbar[0]/btn[8]", "GuiButton", text="Create Request", tooltip="Create Request (F8)"),
                    node("wnd[1]/tbar[0]/btn[12]", "GuiButton", tooltip="Cancel (F12)")])]))
        if self.popup == "data_loss":
            out.append(node("wnd[1]", "GuiModalWindow", text="Exit Editing", children=[
                node("wnd[1]/usr/txtSPOP-TEXTLINE1", "GuiTextField", text="Data will be lost."),
                node("wnd[1]/usr/btnSPOP-OPTION1", "GuiButton", text="Yes"),
                node("wnd[1]/usr/btnSPOP-OPTION2", "GuiButton", text="No")]))
        return out

    def windows(self):
        res = []
        for w in self.window_nodes():
            p = w["properties"]
            texts = []
            if p["Id"].endswith("wnd[0]") is False:
                stack = list(w["children"])
                while stack:
                    c = stack.pop(0)
                    if c["properties"]["Type"] in ("GuiLabel", "GuiTextField") and c["properties"]["Text"]:
                        texts.append(c["properties"]["Text"])
                    stack.extend(c["children"])
            res.append({"id": p["Id"].split("/ses[0]/")[1], "type": p["Type"], "title": p["Text"], "texts": texts})
        return res

    def all_nodes(self):
        flat, stack = {}, self.window_nodes()
        while stack:
            n = stack.pop()
            flat[n["properties"]["Id"].split("/ses[0]/")[1]] = n["properties"]
            stack.extend(n["children"])
        return flat

    def find(self, control_id):
        control_id = control_id.split("/ses[0]/")[-1]
        if self.popup and control_id.startswith("wnd[0]"):
            raise MockError("MODAL_OPEN", "A modal dialog blocks the main window")
        flat = self.all_nodes()
        if control_id not in flat:
            raise MockError("CONTROL_NOT_FOUND", f"The control could not be found by id. ({control_id})")
        return flat[control_id]

    def object_tree(self, root):
        roots = self.window_nodes()
        for w in roots:
            if w["properties"]["Id"].endswith(root):
                return json.dumps({"children": [copy.deepcopy(w)]})
        raise MockError("CONTROL_NOT_FOUND", f"{root} not found")

    # ----------------------------------------------------------- actions
    def _field(self, control_id):
        return control_id.split("/")[-1].split("-")[-1]

    def set_text(self, control_id, value):
        props = self.find(control_id)
        if not props["Changeable"]:
            raise MockError("NOT_CHANGEABLE", "Field is not changeable")
        prev = props["Text"]
        key = "_TRKORR" if "TRKORR" in control_id else self._field(control_id)
        self.form[key] = value
        return prev

    def set_checkbox(self, control_id, selected):
        props = self.find(control_id)
        prev = bool(props.get("Selected"))
        self.form[self._field(control_id)] = bool(selected)
        return prev

    def set_combo(self, control_id, key):
        props = self.find(control_id)
        prev = props.get("Key", "")
        self.form[self._field(control_id)] = key
        return prev

    def select(self, control_id):
        props = self.find(control_id)
        if props["Type"] == "GuiRadioButton":
            self.form["ZDART"] = control_id[-1]
        elif props["Type"] == "GuiMenu":
            self.msg("W", "SV", "123", "Delete entries? Use the delete function only when approved")

    def press(self, control_id):
        self.find(control_id)
        tail = control_id.split("/ses[0]/")[-1]
        if tail == "wnd[0]/tbar[1]/btn[5]":
            self.screen, self.form = "obb8_detail", {}
            self.msg("", "", "", "")
        elif tail == "wnd[0]/tbar[0]/btn[11]":
            self.vkey(11, "wnd[0]")
        elif tail == "wnd[0]/tbar[0]/btn[3]":
            self.vkey(3, "wnd[0]")
        elif tail == "wnd[1]/tbar[0]/btn[0]":
            self.transport_continue()
        elif tail == "wnd[1]/tbar[0]/btn[12]":
            self.popup = None
            self.msg("W", "SV", "021", "Changes were not saved")
        elif tail.startswith("wnd[1]/usr/btnSPOP-OPTION2"):
            self.popup = None

    def transport_continue(self):
        req = self.form.get("_TRKORR", "")
        state = self.requests.get(req)
        if state != "modifiable":
            self.msg("E", "TK", "112", f"Request {req or '(none)'} cannot be used (released or does not exist)")
            return
        key = self.form["ZTERM"]
        self.terms[key] = {"TEXT1": self.form.get("TEXT1", ""), "ZTAG1": self.form.get("ZTAG1", "")}
        self.saved_log.append({"key": key, "request": req, "values": dict(self.form)})
        self.popup = None
        self.form.pop("_TRKORR", None)
        self.form["_saved"] = True
        self.msg("S", "SV", "018", "Data was saved")

    def vkey(self, vkey, window):
        if self.popup and window == "wnd[0]":
            raise MockError("MODAL_OPEN", "A modal window is open")
        if vkey == 0 and self.popup == "transport":
            return self.transport_continue()
        if vkey == 11 and self.screen == "obb8_detail":
            if not self.form.get("ZTERM"):
                return self.msg("E", "00", "055", "Fill in all required entry fields")
            if self.form["ZTERM"] in self.terms and not self.form.get("_saved"):
                return self.msg("E", "SV", "009", "An entry already exists with the same key")
            self.popup = "transport"
            return None
        if vkey == 3:
            if self.screen == "obb8_detail" and not self.form.get("_saved") and any(
                    v for k, v in self.form.items() if not k.startswith("_")):
                self.popup = "data_loss"
                return None
            self.screen = "obb8_list" if self.screen == "obb8_detail" else "easy"
            self.msg("", "", "", "")
            return None
        if vkey == 12 and self.popup:
            self.popup = None
            return None
        if vkey == 82 and self.screen == "obb8_list":
            self.table_scroll = min(self.table_scroll + 10, max(len(self.terms) - 1, 0))

    def start_transaction(self, tcode):
        screens = {"OBB8": "obb8_list", "SE16": "se16", "SESSION_MANAGER": "easy"}
        if tcode not in screens:
            self.msg("E", "00", "343", f"Transaction {tcode} does not exist")
            return
        self.screen, self.form, self.popup = screens[tcode], {}, None
        self.msg("", "", "", "")

    # ----------------------------------------------------------- grid / tree / table
    GRID_COLUMNS = ["ZTERM", "TEXT1", "ZTAG1"]

    def grid_rows(self):
        return [{"ZTERM": k, **v} for k, v in sorted(self.terms.items())]

    def tree_nodes(self):
        return {"F00001": {"text": "Favorites", "parent": None, "folder": True},
                "F00002": {"text": "OBB8 - Maintain Terms of Payment", "parent": "F00001", "folder": False},
                "F00003": {"text": "SE16 - Data Browser", "parent": "F00001", "folder": False}}


class MockSap:
    def __init__(self):
        self.connections = [
            {"description": "S4D sandbox", "disabled_by_server": False, "sessions": [MockSession()]},
        ]
        self.op_delays: dict[str, float] = {}
        self.crash_on: set[str] = set()

    def add_production(self):
        self.connections.append({"description": "PRD production", "disabled_by_server": False,
                                 "sessions": [MockSession(sid="PRD", client="100")]})

    def session(self, c, s) -> MockSession:
        try:
            return self.connections[c]["sessions"][s]
        except IndexError:
            raise MockError("SESSION_NOT_FOUND", f"No session {c}/{s}")
