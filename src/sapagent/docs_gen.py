"""Markdown configuration documentation generated from the audit trail."""
from __future__ import annotations

ACTION_LABELS = {
    "control.set_text": "Field entry", "control.set_checkbox": "Checkbox", "control.set_combo": "Dropdown",
    "control.select": "Selection", "control.press": "Button", "session.send_vkey": "Key",
    "session.start_transaction": "Transaction", "grid.modify_cell": "Grid cell", "table.set_cell": "Table cell",
}


def _md(value) -> str:
    if value is None:
        return "—"
    return str(value).replace("|", "\\|").replace("\n", " ") or "(empty)"


def build(run: dict, pkg, entries: list[dict], checkpoints: list[dict], verifications: list[dict]) -> str:
    lines = [f"# Configuration record: {pkg.title if pkg else run['package_id']}", ""]
    lines += [
        "| Item | Value |", "|---|---|",
        f"| Run | `{run['run_id']}` |",
        f"| Package | `{run['package_id']}` (sha256 `{run['package_sha'][:16]}…`) |",
        f"| System / client | {run['sid']} / {run['client']} |",
        f"| Started / ended | {run['started_at']} / {run.get('ended_at') or 'open'} |",
        f"| Outcome | {run['status']} |",
        f"| Saves | {run['saves']} |",
        f"| Transport request | {pkg.transport_request if pkg and pkg.transport_request else '—'} (not released by the agent) |",
    ]
    started = next((e for e in entries if e["event"] == "run_started"), None)
    if started:
        lines.append(f"| Approved by / at | {started.get('approved_by')} / {started.get('approved_at')} |")
    if run.get("halted_reason"):
        lines.append(f"| Halt reason | {_md(run['halted_reason'])} |")
    if pkg:
        lines += ["", "## Approved scope", "", pkg.description or "", "",
                  f"Transactions: {', '.join(pkg.transactions)}", ""]
        for c in pkg.changes:
            lines.append(f"- **{c.object} {c.key}**: {c.description}")
            for f, v in c.fields.items():
                lines.append(f"  - `{f}` = `{v}`")
        if pkg.decisions:
            lines += ["", "### Business decisions recorded in the package", ""]
            lines += [f"- {d.get('question', '')} → **{d.get('answer', '')}**" for d in pkg.decisions]
    changes = [e for e in entries if e["event"] == "action" and e.get("op") in ACTION_LABELS]
    lines += ["", "## Changes performed", "",
              "| # | Time (UTC) | Tcode | Screen | Action | Control | Previous | New | Result | Message |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for i, e in enumerate(changes, 1):
        sb = e.get("statusbar") or {}
        msg = f"{sb.get('type', '')} {sb.get('id', '')}{sb.get('number', '')} {sb.get('text', '')}".strip()
        lines.append(f"| {i} | {e['ts'][11:19]} | {_md(e.get('transaction'))} | {_md(e.get('program'))} {_md(e.get('screen'))} "
                     f"| {ACTION_LABELS[e['op']]} | `{_md(e.get('target'))}` | {_md(e.get('previous'))} | {_md(e.get('new'))} "
                     f"| {e['status']} | {_md(msg) if msg else '—'} |")
    transports = [e for e in entries if e["event"] == "transport_assigned"]
    if transports:
        lines += ["", "## Transport", ""]
        lines += [f"- Request `{t['request']}` assigned ({t['status']}). Release and import stay manual." for t in transports]
    lines += ["", "## Checkpoints", ""]
    for cp in checkpoints:
        lines.append(f"- {cp['created_at'][:19]} **{cp['label']}** {cp.get('note') or ''}")
    lines += ["", "## Validation", ""]
    if not verifications:
        lines.append("No validation was recorded. The configuration is not verified.")
    for v in verifications:
        lines.append(f"- **{v['label']}**: {'PASSED' if v['passed'] else 'FAILED'}")
        for c in v["details"]["checks"]:
            lines.append(f"  - `{c.get('field') or c.get('id')}` expected `{c.get('expected')}`, found `{c.get('actual')}`"
                         f" {'✓' if c['passed'] else '✗'}")
    stops = [e for e in entries if e["event"] in ("halt", "refused")]
    if stops:
        lines += ["", "## Stops and refused actions", ""]
        lines += [f"- {e['ts'][:19]} {e['event']}: {_md(e.get('reason') or e.get('message'))}" for e in stops]
    lines += ["", "---", "Generated from the hash-chained audit log; run `sapagent verify-audit` to check its integrity.", ""]
    return "\n".join(lines)
