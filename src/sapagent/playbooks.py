"""Reusable execution playbooks: intent-level steps, not recorded scripts.

Steps name controls by label or technical field name; the agent resolves
them on the live screen with sap_find_controls each time.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{1,60}$")


def list_all(root: Path) -> list[dict]:
    out = []
    for path in sorted(Path(root).glob("*.json")):
        try:
            pb = json.loads(path.read_text(encoding="utf-8"))
            out.append({"name": path.stem, "title": pb.get("title"), "transactions": pb.get("transactions", []),
                        "status": "approved"})
        except json.JSONDecodeError as exc:
            out.append({"name": path.stem, "error": str(exc)})
    for path in sorted((Path(root) / "drafts").glob("*.json")):
        out.append({"name": f"drafts/{path.stem}", "status": "draft"})
    return out


def get(root: Path, name: str) -> dict:
    sub, _, stem = name.rpartition("/")
    if sub not in ("", "drafts") or not NAME.match(stem):
        raise ValueError("invalid playbook name")
    return json.loads((Path(root) / sub / f"{stem}.json").read_text(encoding="utf-8"))


def save_draft(root: Path, name: str, playbook: dict) -> Path:
    if not NAME.match(name):
        raise ValueError("playbook name: lowercase letters, digits, - and _")
    path = Path(root) / "drafts" / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(playbook, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def from_run(name: str, run: dict, pkg, entries: list[dict]) -> dict:
    """Derive a parameterised draft from a successful run's audit trail."""
    values = {}
    if pkg:
        for c in pkg.changes:
            values.update(c.fields)
    reverse = {v: f"{{{k}}}" for k, v in values.items() if v}
    steps = []
    for e in entries:
        if e["event"] != "action" or e["status"] != "ok":
            continue
        op, target = e["op"], e.get("target")
        if op == "session.start_transaction":
            steps.append({"intent": "open_transaction", "tcode": target})
        elif op == "control.set_text":
            steps.append({"intent": "enter_field", "field": re.sub(r"^.*/(c?txt)", "", str(target)),
                          "value": reverse.get(str(e.get("new")), str(e.get("new")))})
        elif op == "control.set_checkbox":
            steps.append({"intent": "set_checkbox", "control": target, "selected": e.get("new")})
        elif op in ("control.press", "control.select", "session.send_vkey"):
            steps.append({"intent": "activate", "control": target,
                          "screen": f"{e.get('program')} {e.get('screen')}"})
    for e in entries:
        if e["event"] == "transport_assigned":
            steps.append({"intent": "assign_transport", "request": "{transport_request}"})
    return {"title": f"Draft from run {run['run_id']}", "derived_from": run["run_id"],
            "transactions": pkg.transactions if pkg else [], "parameters": sorted(values),
            "steps": steps, "status": "draft",
            "review_notes": "Check each step; replace control ids with labels where screens vary between releases."}
