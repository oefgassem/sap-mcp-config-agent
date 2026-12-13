"""Interpretation of SAP status messages and popups for troubleshooting.

Rules match on message class/number where reliable, otherwise on text in
English or German. Message numbers differ between releases: confirm in SE91
before relying on them, and extend RULES for your landscape.
"""
from __future__ import annotations

import re

# action: success | fix_input | decide | retry_later | stop | navigate | info
RULES = [
    {"match": {"text": r"data (was|were|has been) saved|daten wurden gesichert"},
     "category": "saved", "action": "success", "hint": "Save confirmed. Reopen the entry and verify values."},
    {"match": {"id": "00", "number": "055"}, "category": "required_fields", "action": "fix_input",
     "hint": "A required field is empty. Read the screen, find changeable empty fields; only fill values declared in the package."},
    {"match": {"text": r"fill (in|out) all required|required entry|muss.*eingeben|mussfeld"},
     "category": "required_fields", "action": "fix_input",
     "hint": "A required field is empty. Only fill it if the package declares the value; otherwise stop and ask."},
    {"match": {"text": r"(entry|eintrag) .*already exists|bereits vorhanden|same key"},
     "category": "duplicate_key", "action": "decide",
     "hint": "The key already exists. Display the existing entry and compare. Reusing or changing it is a business decision: stop unless the package decides it."},
    {"match": {"text": r"not authori[sz]ed|no authori[sz]ation|keine berechtigung"},
     "category": "authorization", "action": "stop",
     "hint": "Missing authorization. Never try another route around it. Report the transaction and message to the user."},
    {"match": {"text": r"locked by|gesperrt durch|is currently locked|wird.*bearbeitet"},
     "category": "lock", "action": "retry_later",
     "hint": "Object locked by another user/session. Wait, then retry within the retry budget; do not kill sessions."},
    {"match": {"text": r"request .*(released|not modifiable|cannot be used)|auftrag.*freigegeben|nicht änderbar"},
     "category": "transport", "action": "stop",
     "hint": "The transport request cannot take the change. A human must pick or create a request and update the package."},
    {"match": {"text": r"cross-client|client-independent|mandantenübergreifend|mandantenunabhängig"},
     "category": "cross_client", "action": "stop",
     "hint": "This change affects all clients. Stop and get explicit approval for cross-client customizing."},
    {"match": {"text": r"does not exist|is not defined|ist nicht vorhanden|nicht definiert|not valid|ungültig|invalid"},
     "category": "invalid_value", "action": "fix_input",
     "hint": "A value is not valid for this field. Use F4 value help to inspect allowed values; choosing a different value needs package approval."},
    {"match": {"text": r"no changes|keine änderungen|nothing (was )?changed"},
     "category": "no_change", "action": "info", "hint": "SAP saw no change. Check that the field values were really entered."},
    {"match": {"text": r"runtime error|laufzeitfehler|short dump"},
     "category": "dump", "action": "stop", "hint": "ABAP runtime error. Stop; a human should review ST22."},
    {"match": {"text": r"function code cannot be selected|funktionscode kann nicht"},
     "category": "function_unavailable", "action": "navigate",
     "hint": "That function is not available on this screen. Re-read the screen and use the visible controls."},
    {"match": {"text": r"data will be lost|daten gehen verloren"},
     "category": "data_loss", "action": "stop", "hint": "Leaving would discard unsaved data. Stop and ask the user."},
]

TYPE_NAMES = {"S": "success", "W": "warning", "E": "error", "A": "abort", "I": "information", "": "none"}


def diagnose(state: dict) -> dict:
    sbar = state.get("statusbar", {}) or {}
    popups = [w for w in state.get("windows", []) or [] if w.get("id", "wnd[0]") != "wnd[0]"]
    from .screen import state_texts  # flattens nested agent arrays into strings
    texts = state_texts({"statusbar": sbar, "windows": popups})
    findings = []
    for rule in RULES:
        m = rule["match"]
        hit = False
        if "id" in m and sbar.get("id", "").strip().upper() == m["id"] and str(sbar.get("number", "")).zfill(3) == m["number"]:
            hit = True
        if "text" in m and any(t and re.search(m["text"], t, re.I) for t in texts):
            hit = True
        if hit and rule["category"] not in {f["category"] for f in findings}:
            findings.append({k: rule[k] for k in ("category", "action", "hint")})
    mtype = (sbar.get("type") or "").upper()
    if not findings and mtype in ("E", "A"):
        findings.append({"category": "unclassified_error", "action": "stop" if mtype == "A" else "fix_input",
                         "hint": "Unclassified error. Read the long text (F1 on the status bar) or the screen; stop if the cause is unclear."})
    if popups and not findings:
        findings.append({"category": "popup", "action": "decide",
                         "hint": "A dialog is open. Read it fully before pressing anything; never confirm deletions or data loss."})
    order = ["stop", "decide", "fix_input", "retry_later", "navigate", "info", "success"]
    overall = min((f["action"] for f in findings), key=order.index, default="info")
    return {
        "message": {**sbar, "type_name": TYPE_NAMES.get(mtype, mtype)},
        "popups": popups, "findings": findings, "recommended_action": overall,
        "must_stop": overall in ("stop", "decide"),
    }
