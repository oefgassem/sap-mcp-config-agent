# Security model

## What is enforced where

| Control | Server (your computer) | Agent (Windows) |
|---|---|---|
| Only approved sandbox SID/client; production SIDs refused | ✓ select and every result | ✓ `-AllowedSystems`, and SID/client re-checked on every command |
| Mode ceiling (`read` / `navigate` / `change`) | ✓ | – |
| Transport, user/role, client-administration and code-execution transactions | ✓ (extendable list) | ✓ fixed hard list |
| Command field (`okcd`) cannot be typed into | ✓ | ✓ |
| Delete / release / import / post buttons and menu entries | ✓ patterns sent as guard | ✓ checked against the live label; release/import hard-coded |
| Save only inside an active, approved run with save budget left | ✓ | ✓ (`allow_save` flag in the signed guard) |
| Values typed during a run must be declared in the package | ✓ | – |
| Transport request field is set only to the package's request | ✓ | – |
| Leaving a transaction with unsaved run changes (`/n`) | ✓ | ✓ |
| Halt on cross-client, data-loss, authorization, dump and abort messages | ✓ | – |
| Signed commands; replay, duplicate and expiry protection | ✓ | ✓ |

## Approval

- A package's SHA-256 is approved with `sapagent approve` in an interactive terminal. You confirm by typing the first 8 hex characters. The MCP server offers no approval tool.
- If the file changes after approval, the approval is void (`PACKAGE_CHANGED`), including during a run.
- A halt is cleared only with `sapagent clear-halt`, interactively.

## Honest limits

- On one user account, an AI agent with unrestricted shell access could read the bridge key or run the CLI. The protections here stop mistakes and misreadings. They do not stop an agent that deliberately sets out to defeat them. Run the agent in a restricted (workspace-write) sandbox, keep `~/.sapagent` outside the workspace, and treat AGENTS.md as binding. For stronger separation, run the MCP server as a different operating-system user.
- The value-scope check matches on technical field names. Grid and table cells are checked against the package's overall list of allowed values, not per column.
- SAP itself remains the authority. Authorizations, scripting parameters and change logs (table logging, SCU3, transport logs) still apply. This tool's audit log adds to them and does not replace them.
- Field names and message numbers in the mock and the diagnostics are illustrative. Check them in your release before relying on numbers.
