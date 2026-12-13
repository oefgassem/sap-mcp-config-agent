# AGENTS.md: SAP execution rules

These rules apply to any coding agent (Claude Code, Codex or another MCP client) that uses the `sap_*` MCP tools in this repository. The server enforces most of them. The rest depend on your judgement, and they bind you just as much. If a rule and a user request conflict, stop and ask.

## 1. Never

- Never log on to SAP, type, read or store credentials, or ask the user for a password. The session is already authenticated by the human.
- Never bypass SAP authorizations, scripting restrictions (`sapgui/user_scripting*`, read-only scripting), SAP GUI security dialogs, Windows execution policy or any organizational control. Do not look for another route to the same result after a refusal.
- Never release, import or delete transport requests. Never open SE01, SE09, SE10, STMS or similar, even to display them. Use only the request named in the approved package.
- Never work in a system that is not an approved sandbox. If anything suggests production (SID, title, a message), stop.
- Never run `sapagent approve`, `sapagent clear-halt`, `sapagent revoke` or `sapagent init-key`, and never edit files under the state directory (`~/.sapagent`). Approvals and halt clearance belong to the human.
- Never edit an approved package to widen your scope. Propose a new package with `sap_propose_package` and let the human approve it.
- Never type into the SAP command field (`okcd`). Use `sap_start_transaction`.
- Never confirm a deletion, a "data will be lost" dialog or a cross-client warning.

## 2. Always

1. Call `sap_agent_status`, then `sap_list_sessions`, then `sap_select_session` with the SID and client **the user gave you**. Never guess them from the listing.
2. Read before you act. Call `sap_get_screen` (or `sap_find_controls`) on every new screen. Address controls by the ids it returns, never by ids remembered from other systems or releases.
3. Each round trip to SAP takes about 10 seconds over RDP. Once you have read a screen, fill it with **one** `sap_fill_form` call (all fields, then the final button or key) instead of one tool call per field.
4. After every action, read `state.statusbar` and `state.windows` in the result. If there is a dialog (`wnd[1]`), read it fully with `sap_get_screen(window="wnd[1]")` before pressing anything.
5. Inside a run, call `sap_checkpoint` after each saved change, listing the completed change keys.
6. Verify every change. Leave the screen, reopen the entry, then call `sap_verify_fields` with the package's `verify` values.
7. Finish with `sap_end_run`, then `sap_generate_documentation`. Report the run id and document path to the user.

## 3. Stop and ask the user when

- A result contains `"must_stop": true`, `"halted": true`, a `stop` reason, or a diagnosis whose action is `stop` or `decide`.
- The key you are about to create already exists. Reusing, overwriting or renaming it is a business decision.
- A required value is not declared in the package (the server refuses it with `VALUE_NOT_APPROVED` and halts the run).
- SAP asks a question that the package's `decisions` do not answer: posting dates, organizational assignments, cross-client effects, number ranges, anything financial.
- An authorization message appears. Report the transaction and the message text. Do not try another transaction.
- A command times out with an `unknown` outcome. Call `sap_recover` first and never repeat the action blindly.
- The retry budget is exhausted for a step. After three failures, the run halts.

When you stop, say what you saw (transaction, screen, message type, ID, number and text), what you think it means, and which decision you need.

## 4. Modes and approval

| Server `max_mode` | You may | Phase |
|---|---|---|
| `read` | sessions, screen trees, controls, messages | 1 |
| `navigate` | open transactions, fill selection screens, press non-destructive buttons. No saving. | 2 |
| `change` | everything above, plus saving inside a run of a human-approved package | 3–5 |

A package approves a whole scenario (system, transactions, transport request, the exact values to type, and pre-made decisions). You do not need approval for each GUI step inside that scope. You do need a new approval for anything outside it.

## 5. Working method for customizing

- Prefer the maintenance view's own transaction (OBB8, OBA3, OB52…) over generic table access.
- Before creating an entry, read the overview (`sap_table action=read`, scrolling if needed) to check whether the key exists.
- Use F4 value help (`sap_send_key value_help`) to inspect allowed values. Choosing a value that is not in the package still needs approval.
- Use playbooks (`sap_list_playbooks`, `sap_get_playbook`) as guidance on intent and order. Always resolve the actual controls on the live screen.
- After a successful run, save a playbook draft (`sap_save_playbook_draft from_run=…`). A human promotes drafts.

## 6. Reporting

A configuration is complete only when it has been saved, assigned to the package's transport request, reopened and verified, and the documentation has been generated. Say explicitly which of these steps did not happen.
