"""Append-only, hash-chained JSONL audit log."""
from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

from .bridge import utcnow

GENESIS = "0" * 64


class AuditLog:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self._last_hash, self._seq = GENESIS, 0
        for entry in self.entries():
            self._last_hash, self._seq = entry["hash"], entry["seq"]

    def entries(self, run_id: str | None = None) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                e = json.loads(line)
                if run_id is None or e.get("run_id") == run_id:
                    out.append(e)
        return out

    def append(self, event: str, **data) -> dict:
        with self.lock:
            entry = {"seq": self._seq + 1, "ts": utcnow(), "event": event, **data, "prev_hash": self._last_hash}
            body = json.dumps(entry, sort_keys=True, ensure_ascii=False)
            entry["hash"] = hashlib.sha256(body.encode("utf-8")).hexdigest()
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self._last_hash, self._seq = entry["hash"], entry["seq"]
            return entry

    def verify(self) -> tuple[bool, str]:
        prev = GENESIS
        for e in self.entries():
            claimed = e.pop("hash")
            if e["prev_hash"] != prev:
                return False, f"chain broken at seq {e['seq']}"
            body = json.dumps(e, sort_keys=True, ensure_ascii=False)
            if hashlib.sha256(body.encode("utf-8")).hexdigest() != claimed:
                return False, f"entry {e['seq']} was modified"
            prev = claimed
        return True, "audit chain intact"
