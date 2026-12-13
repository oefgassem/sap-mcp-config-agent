# SAP MCP Configuration Agent

An MCP server that lets an AI agent (Claude Code, Codex or any MCP client) configure an SAP S/4HANA **sandbox** through the SAP GUI session you already logged on to. It works only inside a configuration package you have approved, and keeps a full audit trail, recovery and documentation.

![Architecture](docs/architecture-wide.png)

## How it works

- **MCP server (your computer):** a Python server with no third-party dependencies (`src/sapagent`). It exposes 35 `sap_*` tools and owns the policy, the approved packages, the journal, the hash-chained audit log, generated documentation and playbooks.
- **Bridge agent (Windows):** a resident PowerShell agent (`windows/SapBridgeAgent.ps1`) that drives SAP GUI through the official SAP GUI Scripting API, in the same desktop session as the human.
- **Channel:** HMAC-signed JSON command and result files in an RDP-redirected folder (`~/SapBridge` ⇄ `\\tsclient\SapBridge`). No network port is opened, and no SAP credentials are stored anywhere.

A typical change looks like this:

1. You describe the configuration. The agent reads the SAP screens and proposes a **package**: system, transactions, transport request, exact field values, stop conditions and verification values.
2. **You** review it and approve its SHA-256 hash with `sapagent approve` in your own terminal. The agent has no approval tool.
3. The agent runs the package: it navigates, reads every screen before acting, fills only the declared values, saves, assigns the transport, verifies the result by reopening the entry, and writes a Markdown configuration record.
4. Anything unexpected halts the run for a human: production signs, undeclared values, existing keys, cross-client or data-loss dialogs, authorization errors, dumps, or unclear outcomes.

Transports are only ever assigned. They are never released or imported.

## Tested setup

I built and tested it with the MCP server and Claude Code running on a Mac, connected over RDP (Microsoft Windows App) to a Windows desktop with SAP GUI for Windows logged on to an S/4HANA sandbox. The server is plain Python with no platform-specific code, so it should also run on Linux or Windows, but those have not been tested.

## Guardrails

| Guardrail | Where it is enforced |
|---|---|
| Only allow-listed sandbox SID/client pairs; production SIDs refused | Server and Windows agent, on every command |
| Mode ceiling: `read` → `navigate` → `change` | Server |
| Transport, user/role, client-admin and code-execution transactions blocked | Server and Windows agent |
| Delete, release, import and post buttons refused by their live label | Windows agent |
| Save only inside an approved run, with a save budget | Server and Windows agent (signed guard) |
| Typed values must be declared in the approved package | Server |
| Signed commands with replay, duplicate and expiry protection | Both |
| Append-only audit log with a hash chain (old value, new value, screen) | Server |

See [docs/SECURITY.md](docs/SECURITY.md) for the full model and its honest limits.

## Getting started

Read [docs/INSTALL.md](docs/INSTALL.md), then [AGENTS.md](AGENTS.md) (the rules the AI agent must follow), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (protocol and reliability) and [docs/SECURITY.md](docs/SECURITY.md).

```bash
cp config/policy.example.toml config/policy.toml   # set your sandbox SID/client
PYTHONPATH=src python3 -m sapagent --config config/policy.toml init-key
claude mcp add sap --env PYTHONPATH="$PWD/src" -- python3 -m sapagent --config "$PWD/config/policy.toml" serve
```

## Try it without SAP

The repository includes a mock SAP and a Python twin of the Windows agent, so the whole server path runs on a laptop:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -t .      # 42 tests
PYTHONPATH=src python3 scripts/demo_mock_run.py                 # an end-to-end mock run
```

The PowerShell agent has its own Pester tests (`windows/tests`) with fake COM objects and a signing test vector shared with Python.

## Layout

```
AGENTS.md / CLAUDE.md    execution rules for the AI agent
config/                  policy: sandbox allowlist, modes, safety lists
packages/examples/       approvable configuration packages
playbooks/               intent-level scenario playbooks
src/sapagent/            MCP server, enforcement, journal, audit, docs, mock SAP
windows/                 PowerShell bridge agent, launcher, Pester tests, VBS proof of concept
tests/                   unit, mock end-to-end and stdio MCP tests
```

## Status

A personal project, built and used on an S/4HANA sandbox for real customizing work: organizational units, master data, ledgers, periods and verification of the results. It is not an SAP product and is not intended for production systems.
