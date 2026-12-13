"""Command line for humans: key setup, approvals, halts, audit, serving MCP."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .audit import AuditLog
from .journal import Journal
from .packages import ApprovalStore, Package
from .policy import Policy
from .signing import generate_key

DEFAULT_CONFIG = os.environ.get("SAPAGENT_CONFIG", str(Path(__file__).resolve().parents[2] / "config" / "policy.toml"))


def _interactive_confirm(prompt: str, expected: str, force_tty: bool = True) -> bool:
    if force_tty and not sys.stdin.isatty():
        print("Refusing: approvals need an interactive terminal operated by a human.", file=sys.stderr)
        return False
    answer = input(prompt).strip()
    return answer == expected


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="sapagent", description="SAP Autonomous Configuration Agent (MCP server side)")
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run the MCP server on stdio (used by the MCP client, e.g. Claude Code or Codex)")
    sub.add_parser("init-key", help="create the bridge signing key")
    sub.add_parser("show-key", help="print the bridge key to copy into Windows")
    a = sub.add_parser("approve", help="approve a package file (interactive)")
    a.add_argument("package")
    a.add_argument("--note", default="")
    r = sub.add_parser("revoke", help="revoke a package approval")
    r.add_argument("package_id")
    h = sub.add_parser("clear-halt", help="resume a halted run after human review (interactive)")
    h.add_argument("run_id")
    h.add_argument("--note", required=True)
    sub.add_parser("verify-audit", help="check the audit hash chain")
    sub.add_parser("runs", help="list runs")
    sub.add_parser("mock-agent", help="run the mock Windows agent against the bridge folder (offline testing)")
    args = ap.parse_args(argv)

    policy = Policy.load(Path(args.config))

    if args.cmd == "serve":
        from .mcp_stdio import McpServer
        from .service import SapAgentService
        McpServer(SapAgentService(policy)).serve()
        return 0
    if args.cmd == "init-key":
        if policy.key_file.exists():
            print(f"Key already exists: {policy.key_file}")
            return 1
        generate_key(policy.key_file)
        print(f"Created {policy.key_file} (mode 600). Copy it to Windows with 'sapagent show-key'.")
        return 0
    if args.cmd == "show-key":
        print(policy.key_file.read_text().strip())
        return 0
    if args.cmd == "approve":
        pkg = Package.load(Path(args.package))
        print(json.dumps(pkg.summary(), indent=2, ensure_ascii=False))
        print(f"\nApproving package {pkg.id} for {pkg.sid}/{pkg.client}. SHA-256 {pkg.sha256}")
        if not _interactive_confirm(f"Type the first 8 characters of the SHA-256 to approve: ", pkg.sha256[:8]):
            print("Not approved.")
            return 1
        rec = ApprovalStore(policy.state_dir).approve(pkg, args.note)
        AuditLog(policy.state_dir / "audit" / "audit.jsonl").append("package_approved", package_id=pkg.id, **rec)
        print("Approved.")
        return 0
    if args.cmd == "revoke":
        ok = ApprovalStore(policy.state_dir).revoke(args.package_id)
        AuditLog(policy.state_dir / "audit" / "audit.jsonl").append("package_revoked", package_id=args.package_id)
        print("Revoked." if ok else "No approval found.")
        return 0 if ok else 1
    if args.cmd == "clear-halt":
        j = Journal(policy.state_dir / "journal.sqlite")
        run = j.run(args.run_id)
        if not run or run["status"] != "halted":
            print("Run is not halted.")
            return 1
        print(f"Halt reason: {run['halted_reason']}")
        if not _interactive_confirm("Have you checked SAP yourself? Type RESUME: ", "RESUME"):
            return 1
        j.update_run(args.run_id, status="active", halted_reason=None)
        AuditLog(policy.state_dir / "audit" / "audit.jsonl").append("halt_cleared", run_id=args.run_id, note=args.note)
        print("Run resumed.")
        return 0
    if args.cmd == "verify-audit":
        ok, msg = AuditLog(policy.state_dir / "audit" / "audit.jsonl").verify()
        print(msg)
        return 0 if ok else 2
    if args.cmd == "runs":
        for run in Journal(policy.state_dir / "journal.sqlite").runs():
            print(f"{run['run_id']}  {run['status']:<10} {run['package_id']}  saves={run['saves']}")
        return 0
    if args.cmd == "mock-agent":
        from .mock.agent import MockAgent
        from .mock.sap import MockSap
        from .signing import load_key
        agent = MockAgent(policy.bridge_dir, load_key(policy.key_file), MockSap(), policy.state_dir / "mock-agent")
        print(f"Mock agent serving {policy.bridge_dir}. Ctrl+C to stop.")
        agent.run_forever()
        return 0
    return 1
