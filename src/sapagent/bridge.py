"""File-based transport over the RDP redirected folder.

Layout of the shared folder (local path on your computer, seen as \\\\tsclient\\<name> on Windows):
  inbox/<command_id>.cmd.json       written by the MCP server, consumed (moved) by the agent
  outbox/<command_id>.result.json   written by the agent, consumed by the MCP server
  outbox/agent.heartbeat.json       rewritten by the agent every few seconds
All writes go to a temporary name first and are renamed into place.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from .signing import SignatureError, seal, unseal


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def atomic_write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


class FileBridge:
    def __init__(self, root: Path, key: bytes, poll_interval: float = 0.1):
        self.root = Path(root).expanduser()
        self.key = key
        self.poll_interval = poll_interval
        self.inbox = self.root / "inbox"
        self.outbox = self.root / "outbox"
        self.received = self.root / "outbox" / "received"
        for d in (self.inbox, self.outbox, self.received):
            d.mkdir(parents=True, exist_ok=True)
        self.seq_file = self.root / ".mac-seq"
        self.mailbox = self.inbox / "next.cmd.json"
        self._paths: dict[str, Path] = {}

    # -- commands -------------------------------------------------------
    def _next_seq(self) -> int:
        try:
            seq = int(self.seq_file.read_text().strip()) + 1
        except (FileNotFoundError, ValueError):
            seq = 1
        self.seq_file.write_text(str(seq))
        return seq

    def send(self, command: dict) -> Path:
        """Commands get consecutive names (c00000001.cmd.json, ...): the agent
        checks for the next name (~0.5 s over RDP) instead of listing the
        folder (3-6 s). The command_id travels inside the signed payload."""
        path = self.inbox / f"c{self._next_seq():08d}.cmd.json"
        envelope = seal(command, self.key)
        atomic_write_json(path, envelope)
        # Fast path (agent >= 0.3.0): one file name that always exists and is
        # overwritten per command. RDP shows changed content of a known file
        # much sooner than a new file name. The command id inside the signed
        # payload prevents running anything twice.
        atomic_write_json(self.mailbox, envelope)
        self._paths[command["command_id"]] = path
        return path

    def _cmd_path(self, command_id: str) -> Path | None:
        if command_id in self._paths:
            return self._paths[command_id]
        for path in self.inbox.glob("c*.cmd.json"):  # e.g. after a server restart
            try:
                if unseal(json.loads(path.read_text(encoding="utf-8")), self.key).get("command_id") == command_id:
                    return path
            except (json.JSONDecodeError, OSError, SignatureError):
                continue
        return None

    def withdraw(self, command_id: str, claim_grace: float = 2.0) -> bool:
        """Remove a command from the inbox. Returns True if the agent had claimed it.

        Over RDP redirection the agent never deletes on the share; it claims a
        command by creating outbox/<id>.claim. File visibility can lag, so a
        missing claim does not prove the command never ran: callers treat
        changing commands as 'unknown' regardless and reconcile via the ledger.
        """
        path = self._cmd_path(command_id)
        if path is not None:
            path.unlink(missing_ok=True)
        self._clear_mailbox(command_id)
        claim = self.outbox / f"{command_id}.claim"
        deadline = time.monotonic() + claim_grace
        while time.monotonic() < deadline:
            if claim.exists():
                return True
            time.sleep(self.poll_interval)
        return claim.exists()

    def _clear_mailbox(self, command_id: str) -> None:
        try:
            current = unseal(json.loads(self.mailbox.read_text(encoding="utf-8")), self.key)
        except (FileNotFoundError, json.JSONDecodeError, OSError, SignatureError):
            return
        if current.get("command_id") == command_id:
            atomic_write_json(self.mailbox, {"v": 1, "empty": True})

    def _cleanup(self, command_id: str) -> None:
        cmd_path = self._paths.pop(command_id, None) or self._cmd_path(command_id)
        for path in (cmd_path, self.outbox / f"{command_id}.claim"):
            if path is not None:
                path.unlink(missing_ok=True)

    def wait_result(self, command_id: str, timeout: float) -> dict | None:
        path = self.outbox / f"{command_id}.result.json"
        deadline = time.monotonic() + timeout
        while True:
            if path.exists():
                try:
                    envelope = json.loads(path.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError):
                    envelope = None  # still being written over RDP; retry
                if envelope is not None:
                    result = unseal(envelope, self.key)
                    if result.get("command_id") != command_id:
                        raise SignatureError("result command_id mismatch")
                    os.replace(path, self.received / path.name)
                    self._cleanup(command_id)
                    return result
            if time.monotonic() >= deadline:
                return None
            time.sleep(self.poll_interval)

    # -- agent liveness -------------------------------------------------
    def heartbeat(self) -> dict | None:
        """The agent writes a new agent.heartbeat.<stamp>.json each time (it
        never replaces files on the share); keep the newest, delete the rest."""
        files = sorted(self.outbox.glob("agent.heartbeat.*.json"))
        for i in range(len(files) - 1, -1, -1):  # newest readable one; the newest may still be being written
            try:
                hb = unseal(json.loads(files[i].read_text(encoding="utf-8")), self.key)
            except (json.JSONDecodeError, OSError, SignatureError):
                continue
            for old in files[:i]:
                try:
                    old.unlink()
                except OSError:
                    pass
            return hb
        return None
