# Review of the existing VBS proof of concept

Files reviewed:

- `SapGui-Poc.vbs`: the corrected version, copied to `windows/poc/`.
- `SAP-Session-Identity.vbs`
- `Base-Config-Cards.vbs`: a set of guided configuration activity cards.
- `SapGui-Poc.vbs` from Downloads. It is the **older** version.

## Findings

1. **The Downloads copy is the pre-fix version.** It indexes collections with Variant integers (`engine.Children(i)`, `CInt` in `ParseIndex`). That is exactly what caused "Bad index type for collection access" on line 25. The Documents/Codex version uses `CLng` throughout and should be the one you use. The new agent always passes Int32 (VT_I4) through `ElementAt`.
2. **Good practices carried over into the agent:**
   - attaching with `GetObject("SAPGUI")` and `GetScriptingEngine`
   - checking `DisabledByServer`
   - the busy check, the bounded wait after navigation and the "dialog appeared" check
   - re-checking the target before acting
   - the Easy Access precondition before `/n`
   - stopping with a message rather than continuing
3. **The identity check now runs on every command,** not just once at the start. `Base-Config-Cards.vbs` compared the SID/client you typed with the live session once. The agent re-checks them on every command, and the server additionally checks them against an allowlist.
4. **The VBS console model is not suited to a resident agent.** VBScript has no JSON or HMAC support and needs StdIn confirmations. Microsoft is also phasing VBScript out of Windows (it is now a Feature on Demand). That is why the resident agent is Windows PowerShell 5.1, which ships with Windows and needs nothing installed. The VBS scripts stay as the first manual diagnostic step.
5. **Exactly one connection and one session was too strict for an agent.** The PoC refused to run with more than one. The new design lists all sessions and binds explicitly to `(connection, session, SID, client)`, so the agent never has to guess.
6. **The activity cards become packages.** The activity cards in `Base-Config-Cards.vbs` are the natural seed for packages and playbooks. `packages/examples/payment-terms-z030.toml` is the payment-terms card expressed as an approvable package. Its decisions come from the card text ("reuse an equivalent existing term if Z030 has another purpose" becomes a stop condition, because that is a business decision).
7. **Not yet verified anywhere:** server-side scripting permission, and whether navigation works under your read-only scripting settings. The PoC's `su3` step tests navigation. Run it before Phase 2.
