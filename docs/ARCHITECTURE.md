# Architecture and protocol

```
 Your computer                                     Windows (RDP desktop, same user as SAP GUI)
┌─────────────┐  stdio   ┌──────────────────────┐   ~/SapBridge  ⇄  \\tsclient\SapBridge   ┌───────────────────────┐
│ Codex       │ ───MCP──▶│ sapagent serve       │ ── inbox/<id>.cmd.json ───────────────▶ │ SapBridgeAgent.ps1    │
│ + AGENTS.md │ ◀────────│  policy · packages   │ ◀─ outbox/<id>.result.json ──────────── │  ledger · guards      │
└─────────────┘          │  journal · audit     │ ◀─ outbox/agent.heartbeat.json ──────── │  SAP GUI Scripting COM│
                         └──────────────────────┘     (HMAC-SHA256 signed envelopes)       └──────────┬────────────┘
                          ~/.sapagent: approvals, journal.sqlite, audit.jsonl, docs                  ▼
                                                                                        authenticated SAP GUI session
```

## Responsibilities

| Layer | Owns |
|---|---|
| `mcp_stdio.py`, `tools.py` | MCP JSON-RPC (initialize, tools/list, tools/call), argument validation, 32 tools |
| `service.py` | Mode checks, sandbox allowlist, package scope, save budget, transport handling, halts, retry budget, recovery, verification |
| `policy.py` | Configuration, blocked transactions, deny/save/halt patterns, allowed keys |
| `packages.py` | Package model, value scope, SHA-256 approvals (approval is CLI only) |
| `journal.py` | SQLite: commands (sent/ok/unknown/interrupted), runs, checkpoints, failures, verifications |
| `audit.py` | Append-only JSONL with a hash chain: previous and new values, message, screen |
| `screen.py`, `diagnostics.py` | Object tree normalization, summaries, search, and the message knowledge base |
| `docs_gen.py`, `playbooks.py` | Phase 5 Markdown records and intent-level playbooks |
| `SapBridgeAgent.ps1` | COM access, re-checking the target, guards on live labels, hard denies, ledger, heartbeat |
| `mock/` | A Python twin of the agent plus a simulated SAP (OBB8, SE16 ALV, Easy Access tree) |

## Command envelope

**File discipline over RDP.** Deleting or renaming a file on `\\tsclient` takes seconds to become visible, and PowerShell's own delete cmdlets stop to ask for confirmation there. So the Windows agent only ever *creates* files on the share: it claims a command by writing `outbox/<id>.claim`, re-checks that the command is still in the inbox, runs it, and writes `outbox/<id>.result.json` in place. Heartbeats are new files named `agent.heartbeat.<UTC stamp>.json`.

**Speed over RDP.** Measured on the target desktop: listing the shared inbox takes 3–6 s, checking one file name about 0.5 s, and a file created on your computer becomes visible on Windows after 7–8 s. So the MCP server numbers commands (`inbox/c00000001.cmd.json`, …, counter in `.mac-seq`). The agent checks for the next number in a tight loop and lists the folder only every 15 s as a safety net. Expect about 10 s per round trip. `sap_fill_form` sends up to 40 screen actions in one round trip; each step is checked and audited exactly like a single action, and a save may only be the last step. The MCP server side does all cleanup locally. Ids already in the agent's ledger, or already seen since it started, are never run again.

Each file is `{"v":1,"payload":"<base64 JSON>","hmac":"<hex HMAC-SHA256(key, payload bytes)>"}`. Signing the base64-decoded bytes means neither side has to canonicalize JSON.

The command payload:

```json
{
  "protocol": 1,
  "command_id": "9f0c…",            // uuid4 hex, unique per attempt
  "op": "control.set_text",
  "args": {"id": "wnd[0]/usr/ctxtV_T052-ZTERM", "value": "Z030"},
  "target": {"connection": 0, "session": 0, "sid": "S4D", "client": "100"},
  "guard": {"deny": ["delet", "releas", …], "save": ["\\bsave\\b", …], "allow_save": false},
  "timeout_ms": 30000,
  "issued_at": "…", "expires_at": "…"
}
```

The result payload:

```json
{
  "protocol": 1, "command_id": "9f0c…", "status": "ok | error | blocked | rejected",
  "data": {"previous": "", "new": "Z030"},
  "error": {"code": "CONTROL_NOT_FOUND", "message": "…"},
  "state": {"info": {"system": "S4D", "client": "100", "transaction": "OBB8", "program": "…", "screen": "0200"},
            "busy": false,
            "statusbar": {"text": "…", "type": "S|W|E|I|A", "id": "SV", "number": "018", "params": []},
            "windows": [{"id": "wnd[0]", "title": "…"}, {"id": "wnd[1]", "title": "…", "texts": ["…"]}]},
  "duplicate": true                  // only when a known command_id was replayed
}
```

Operations: `agent.ping`, `ledger.status`, `sessions.list`, `session.state`, `screen.tree`, `control.read|set_text|set_checkbox|set_combo|select|press`, `session.send_vkey|start_transaction`, `grid.info|read|set_current_cell|select_rows|double_click|press_toolbar|modify_cell`, `tree.info|expand|select|double_click`, `table.read|scroll|set_cell|select_row`.

## Reliability

- **Unique ids and no duplicate execution.** The agent writes `started` to its ledger before it touches SAP, and `done` with the result afterwards. If a known id arrives again, the agent returns the cached result (`duplicate: true`) or, if the command was interrupted, refuses it.
- **Timeouts.** The agent waits for `session.Busy` up to `timeout_ms` and never acts further when SAP stays busy. The server waits `timeout + grace`, then withdraws the command from the inbox. A read-only command with no claim is `not_executed`. A command that changes SAP is always `unknown` until `sap_recover` asks the agent's ledger, because RDP file visibility can lag.
- **Bounded retries.** Read-only commands are retried with new ids (`read_retries`). Commands that change something are never retried automatically. Inside a run, each step (op + control) has a failure budget (`max_retries_per_step`), and the run halts when it is used up.
- **Expiry.** Commands carry `expires_at`. If the agent finds a stale command (for example, after it was stopped), it rejects it rather than running it late.
- **Recovery.** `sap_recover` asks the agent's ledger about every `sent` or `unknown` command: `done` gives the late result, `never_seen` withdraws the command, `started` means it was interrupted mid-command, so the run halts for a human. It then reports the screen, the last checkpoint and the package changes still pending.

## Screen discovery

`screen.tree` calls `GuiSession.GetObjectTree(id, props)` where SAP GUI provides it (newer 7.70/8.00 patch levels). Otherwise it falls back to recursively enumerating `Children` of container objects, bounded by depth and node count. It also reads `LeftLabel`, `Required`, `Selected`, `Key` and `SubType` (GridView/Tree/Toolbar). Password fields are always masked. The server converts both formats into the same node shape.

GetObjectTree's JSON layout varies across SAP GUI patch levels, so the normalizer accepts `{"children":[{"properties":{…},"children":[…]}]}` as well as flat node dictionaries. Check it on your release with `sap_get_screen detail=tree`.
