"""Normalisation and summarisation of SAP GUI object trees."""
from __future__ import annotations

import json
import re

FIELD_TYPES = {"GuiTextField", "GuiCTextField", "GuiPasswordField", "GuiComboBox",
               "GuiCheckBox", "GuiRadioButton", "GuiOkCodeField"}
SESSION_PREFIX = re.compile(r"^.*?/ses\[\d+\]/")


def _rel(control_id: str) -> str:
    return SESSION_PREFIX.sub("", control_id or "")


def normalize(node: dict) -> dict:
    """Accept either agent-enumerated nodes or GetObjectTree nodes."""
    props = node.get("properties", node)
    out = {
        "id": _rel(props.get("Id", props.get("id", ""))),
        "type": props.get("Type", props.get("type", "")),
        "name": props.get("Name", props.get("name", "")),
        "text": props.get("Text", props.get("text", "")),
        "tooltip": props.get("Tooltip", props.get("tooltip", "")),
        "changeable": _bool(props.get("Changeable", props.get("changeable"))),
    }
    for src, dst in (("SubType", "subtype"), ("subtype", "subtype"), ("left_label", "left_label"),
                     ("LeftLabel", "left_label"), ("selected", "selected"), ("Selected", "selected"),
                     ("key", "key"), ("Key", "key"), ("required", "required"), ("Required", "required")):
        if src in props and props[src] not in (None, ""):
            out[dst] = props[src]
    if out["type"] == "GuiPasswordField":
        out["text"] = "***"
    out["children"] = [normalize(c) for c in node.get("children", [])]
    return out


def _bool(value):
    if isinstance(value, str):
        return value.lower() in ("true", "1", "-1")
    return bool(value) if value is not None else None


def parse_tree_result(data: dict) -> list[dict]:
    raw = data.get("tree_json")
    if raw is not None:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
        roots = parsed.get("children", [parsed]) if isinstance(parsed, dict) else parsed
    else:
        roots = data.get("nodes", [])
    return [normalize(n) for n in roots]


def flatten(nodes: list[dict]) -> list[dict]:
    out = []
    stack = list(reversed(nodes))
    while stack:
        n = stack.pop()
        out.append(n)
        stack.extend(reversed(n.get("children", [])))
    return out


def summarize(nodes: list[dict]) -> dict:
    flat = flatten(nodes)
    s = {"fields": [], "buttons": [], "tabs": [], "tables": [], "shells": [], "labels": []}
    for n in flat:
        t = n["type"]
        if t in FIELD_TYPES and not n["id"].endswith("okcd"):
            entry = {k: n.get(k) for k in ("id", "type", "text", "changeable", "left_label", "tooltip",
                                            "selected", "key", "required") if n.get(k) not in (None, "")}
            s["fields"].append(entry)
        elif t == "GuiButton":
            s["buttons"].append({"id": n["id"], "text": n["text"], "tooltip": n["tooltip"]})
        elif t == "GuiTab":
            s["tabs"].append({"id": n["id"], "text": n["text"]})
        elif t == "GuiTableControl":
            s["tables"].append({"id": n["id"], "name": n["name"]})
        elif t == "GuiShell" or t.startswith("GuiShell"):
            s["shells"].append({"id": n["id"], "subtype": n.get("subtype", ""), "name": n["name"]})
        elif t == "GuiLabel" and n["text"]:
            s["labels"].append({"id": n["id"], "text": n["text"]})
    return {k: v for k, v in s.items() if v}


def find(nodes: list[dict], query: str = "", types: list[str] | None = None, limit: int = 25) -> list[dict]:
    q = (query or "").lower()
    hits = []
    for n in flatten(nodes):
        if types and n["type"] not in types:
            continue
        hay = " ".join(str(n.get(k) or "") for k in ("id", "name", "text", "tooltip", "left_label")).lower()
        if q in hay:
            score = 0 if q and q in (str(n.get("text", "")) + str(n.get("left_label", ""))).lower() else 1
            hits.append((score, {k: v for k, v in n.items() if k != "children"}))
    hits.sort(key=lambda h: h[0])
    return [h[1] for h in hits[:limit]]


def state_texts(state: dict) -> list[str]:
    """Every human-readable text in a post-action state, for halt-pattern checks."""
    def flat(value):  # the agent may send nested arrays or non-strings
        if isinstance(value, (list, tuple)):
            for v in value:
                yield from flat(v)
        elif isinstance(value, dict):
            for v in value.values():
                yield from flat(v)
        elif value not in (None, ""):
            yield str(value)
    texts = list(flat((state.get("statusbar") or {}).get("text", "")))
    for w in state.get("windows", []) or []:
        texts.extend(flat(w.get("title", "")))
        texts.extend(flat(w.get("texts", [])))
    return texts
