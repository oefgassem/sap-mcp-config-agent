# Installation

You need:

- **Your computer:** Python 3.11 or later. No third-party packages are needed.
- **Windows:** the Windows desktop reached through RDP (for example Microsoft "Windows App" on a Mac, or Remote Desktop Connection). Windows PowerShell 5.1, SAP GUI for Windows with scripting available, and an SAP logon that you complete yourself.

Do every step that touches SAP or Windows security yourself, with the permissions you already have. If any step is blocked by policy (folder redirection, script execution, SAP scripting), stop and ask your administrator. Do not change the setting yourself.

## 1. Your computer: server and key

```bash
cd sap-mcp-config-agent
cp config/policy.example.toml config/policy.toml      # then edit [[systems]] to your sandbox SID/client
mkdir -p ~/SapBridge/inbox ~/SapBridge/outbox
python3 -m sapagent --config config/policy.toml init-key
python3 -m sapagent --config config/policy.toml show-key   # copy this value for step 3
```

Run commands with `PYTHONPATH=src`, or install the project with `pip install -e .` to get a `sapagent` command.

Keep `state_dir` (default `~/.sapagent`) **outside** the Codex workspace. Codex's workspace-write sandbox then cannot alter approvals, the journal or the audit log.

## 2. RDP folder redirection

In Windows App, edit the PC, open **Folders**, enable **Redirect folders**, and add `~/SapBridge` with the name `SapBridge`. Reconnect. Inside Windows, the folder appears as `\\tsclient\SapBridge`. If folder redirection is disabled by policy, ask for an approved alternative. The bridge only needs two folders that both sides can read and write.

## 3. Windows: agent

1. Copy the `windows` folder into a folder you own, for example `%USERPROFILE%\SapBridge`.
2. Save the key from step 1 as `%LOCALAPPDATA%\SapBridge\bridge.key` (one line of hex). Do not put it in the shared folder.
3. Log on to SAP GUI yourself. Run the read-only diagnostic from the PoC once:

   ```bat
   cscript //nologo windows\poc\SapGui-Poc.vbs check
   ```

   This is the corrected version with `CLng` indexes. The copy in your Downloads folder is older and still fails with "Bad index type".
4. Start the agent in the same interactive session, as the same non-admin user that runs SAP GUI:

   ```bat
   windows\Start-SapBridgeAgent.cmd -AllowedSystems S4D/100
   ```

   `-AllowedSystems` is a second allowlist that the Windows side enforces on its own. SAP GUI may ask whether a script may attach. Review and answer that dialog yourself, and do not turn the warning off. If PowerShell refuses to run the script, ask your administrator for the approved method (for example, a signed script). Do not bypass the execution policy.

The agent writes a heartbeat to `\\tsclient\SapBridge\outbox` every 3 seconds and logs to `%LOCALAPPDATA%\SapBridge\state\agent.log`. Stop it with Ctrl+C.

## 4. MCP client

### Claude Code

```bash
claude mcp add sap --scope user \
  --env PYTHONPATH=/ABSOLUTE/PATH/sap-mcp-config-agent/src \
  -- python3 -m sapagent --config /ABSOLUTE/PATH/sap-mcp-config-agent/config/policy.toml serve
```

Start Claude Code in the project folder so it reads `CLAUDE.md` (which loads `AGENTS.md`), then ask it to call `sap_agent_status`.

### Codex

Add the server to `~/.codex/config.toml`:

```toml
[mcp_servers.sap]
command = "python3"
args = ["-m", "sapagent", "--config", "/ABSOLUTE/PATH/sap-mcp-config-agent/config/policy.toml", "serve"]
env = { PYTHONPATH = "/ABSOLUTE/PATH/sap-mcp-config-agent/src" }
tool_timeout_sec = 120
```

Start Codex in the project folder so that it reads `AGENTS.md`. Then ask it to call `sap_agent_status`.

## 5. Phases

| Phase | Setting / action |
|---|---|
| 1 Read-only | `max_mode = "read"` |
| 2 Navigation | `max_mode = "navigate"` |
| 3 Changes | `max_mode = "change"`. Write or receive a package, check it, then run `sapagent approve packages/…toml` in your own terminal |
| 4 Troubleshooting | `sap_diagnose`, `sap_recover`, `sap_verify_fields` (available in every mode) |
| 5 Documentation | `sap_generate_documentation`, playbook drafts in `playbooks/drafts/` |

Approving needs an interactive terminal, and you must type the first 8 characters of the package's SHA-256. If a run halts, check SAP yourself, then run `sapagent clear-halt <run_id> --note "..."`.

## 6. Offline testing without Windows

```bash
python3 -m unittest discover -s tests -t .              # 42 tests against the mock SAP agent
python3 -m sapagent --config config/policy.toml mock-agent   # serve the bridge folder with the mock, for trying the MCP client end to end
```

On Windows, with Pester 5: `Invoke-Pester -Path windows\tests`.
