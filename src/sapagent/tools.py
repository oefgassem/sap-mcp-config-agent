"""MCP tool definitions (name -> description, JSON schema)."""
from __future__ import annotations

S = {"type": "string"}
I = {"type": "integer"}
B = {"type": "boolean"}


def obj(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or [], "additionalProperties": False}


TOOLS: dict[str, tuple[str, dict]] = {
    # Phase 1 --------------------------------------------------------------
    "agent_status": ("Bridge and Windows agent health, server mode, selected session, active run, unresolved commands.", obj({})),
    "list_sessions": ("List SAP GUI connections/sessions in the RDP desktop with SID, client, transaction and the policy verdict.", obj({})),
    "select_session": ("Bind to one session after checking SID/client against what you expect and the sandbox allowlist. Required before any other SAP tool.",
                       obj({"connection": I, "session": I, "expected_sid": S, "expected_client": S},
                           ["connection", "session", "expected_sid", "expected_client"])),
    "get_screen": ("Read the current screen dynamically (GetObjectTree, falling back to COM enumeration). detail=summary lists fields/buttons/tabs/tables/shells; detail=tree returns the full tree. window: wnd[0] main, wnd[1] dialog.",
                   obj({"window": S, "detail": {"type": "string", "enum": ["summary", "tree"]}, "max_depth": I})),
    "find_controls": ("Search the live screen for controls by label, text, tooltip, name or id fragment.",
                      obj({"query": S, "types": {"type": "array", "items": S}, "window": S})),
    "read_control": ("Read one control's properties (text, changeable, selection, combo entries, labels).", obj({"id": S}, ["id"])),
    "get_messages": ("Status bar message (type, ID, number, text), open dialogs and an interpretation.", obj({})),
    # Phase 2 --------------------------------------------------------------
    "start_transaction": ("Open a transaction (/n<tcode>). Blocked transactions and, during a run, transactions outside the package are refused.",
                          obj({"tcode": S}, ["tcode"])),
    "set_text": ("Enter text in a field. During a run the value must be declared in the approved package. Returns the previous value.",
                 obj({"id": S, "value": S}, ["id", "value"])),
    "set_checkbox": ("Tick or untick a checkbox. Returns the previous state.", obj({"id": S, "selected": B}, ["id", "selected"])),
    "set_combo": ("Choose a dropdown entry by key.", obj({"id": S, "key": S}, ["id", "key"])),
    "select": ("Select a radio button, tab or menu entry. Destructive menu entries are refused.", obj({"id": S}, ["id"])),
    "press": ("Press a button. The agent reads the live label first; delete/release/import buttons are refused, save only inside an approved run.",
              obj({"id": S}, ["id"])),
    "send_key": ("Send a named key: enter, help, choose, back, value_help, execute, save, cancel, exit, find, first_page, page_up, page_down, last_page.",
                 obj({"key": S, "window": S}, ["key"])),
    "screenshot": ("Save SAP GUI's own capture of a window (read-only) to the bridge folder's screenshots/<name>.png on your computer. Use a short evidence id as name, e.g. CFG-001.",
                   obj({"name": {"type": "string"}, "window": {"type": "string"}}, ["name"])),
    "fill_form": ("Several actions in ONE round trip (each round trip costs ~25 s over RDP): steps = [{action: set_text|set_checkbox|set_combo|select|focus|press|key|read_screen|read_grid|read_control|screenshot, id, name, value|selected|key|window|columns|row_count}]. End with read_screen to get the resulting screen without another call. Each step is checked like the single tools; execution stops at the first error or blocked step; a save is allowed only as the last step of an approved run.",
                  obj({"steps": {"type": "array", "items": {"type": "object"}}}, ["steps"])),
    "grid": ("ALV grid (GuiGridView): info, read, set_current_cell, select_rows, double_click, press_toolbar, modify_cell.",
             obj({"action": S, "id": S, "row": I, "column": S, "rows": {"type": "array", "items": I}, "value": S,
                  "button": S, "first_row": I, "row_count": I, "columns": {"type": "array", "items": S}}, ["action", "id"])),
    "toolbar": ("Toolbar control (GuiShell SubType Toolbar, e.g. CJ20N Create): info lists buttons; press clicks a button id; press_context opens a button's menu and picks an item by its text. Button and item labels pass the same deny/save guard as other buttons.",
                obj({"action": S, "id": S, "button": S, "item_text": S}, ["action", "id"])),
    "tree": ("Tree control (GuiTree, e.g. SPRO IMG): info, expand, select, double_click by node_key.",
             obj({"action": S, "id": S, "node_key": S, "max_nodes": I}, ["action", "id"])),
    "table": ("Table control (GuiTableControl, e.g. SM30 views): read, scroll, set_cell, select_row.",
              obj({"action": S, "id": S, "row": I, "column": I, "value": S, "position": I, "selected": B}, ["action", "id"])),
    # Phase 3 --------------------------------------------------------------
    "list_packages": ("List configuration packages and their approval state.", obj({})),
    "get_package": ("Show a package's scope: system, transactions, transport, planned values, decisions, stop conditions.",
                    obj({"package_id": S}, ["package_id"])),
    "propose_package": ("Write a new package proposal (TOML) to packages/proposed/. It cannot be approved from here: the user approves it with the CLI.",
                        obj({"filename": S, "toml_text": S}, ["filename", "toml_text"])),
    "begin_run": ("Start a change run for a human-approved package on the selected session. Enables saving within the package's scope.",
                  obj({"package_id": S}, ["package_id"])),
    "assign_transport": ("When SAP shows the transport request dialog, enter the package's request and continue. Never creates, releases or imports requests.", obj({})),
    "checkpoint": ("Record progress (label, note, keys of completed changes) for recovery and documentation.",
                   obj({"label": S, "note": S, "completed_changes": {"type": "array", "items": S}}, ["label"])),
    "end_run": ("Close the active run as completed or abandoned.", obj({"outcome": S, "summary": S})),
    # Phase 4 --------------------------------------------------------------
    "diagnose": ("Interpret the current message and dialogs: category, hint and whether you must stop.", obj({})),
    "recover": ("After a timeout or restart: reconcile commands with unknown outcomes, report state, last checkpoint and remaining changes.", obj({})),
    "verify_fields": ("Compare values on the current screen with expectations [{field|id, expected}] and record the result.",
                      obj({"expectations": {"type": "array", "items": {"type": "object"}}, "label": S, "window": S}, ["expectations"])),
    "run_status": ("Run details, checkpoints and verifications.", obj({"run_id": S})),
    # Phase 5 --------------------------------------------------------------
    "generate_documentation": ("Generate Markdown configuration documentation for a run from the audit log.", obj({"run_id": S}, ["run_id"])),
    "list_playbooks": ("List reusable playbooks and drafts.", obj({})),
    "get_playbook": ("Read a playbook (intent-level steps for a scenario).", obj({"name": S}, ["name"])),
    "save_playbook_draft": ("Save a playbook draft, from content or derived from a finished run.",
                            obj({"name": S, "playbook": {"type": "object"}, "from_run": S}, ["name"])),
}
