"""HMAC-SHA256 envelopes for bridge files.

The payload JSON is base64-encoded inside the envelope so both sides sign and
verify the exact same bytes (no JSON canonicalisation needed in PowerShell).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path


class SignatureError(Exception):
    pass


def generate_key(path: Path) -> bytes:
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(key.hex() + "\n")
    return key


def load_key(path: Path) -> bytes:
    text = Path(path).expanduser().read_text().strip()
    key = bytes.fromhex(text)
    if len(key) < 32:
        raise SignatureError("bridge key must be at least 32 bytes")
    return key


def seal(payload: dict, key: bytes) -> dict:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return {
        "v": 1,
        "payload": base64.b64encode(raw).decode("ascii"),
        "hmac": hmac.new(key, raw, hashlib.sha256).hexdigest(),
    }


def unseal(envelope: dict, key: bytes) -> dict:
    try:
        raw = base64.b64decode(envelope["payload"], validate=True)
        mac = str(envelope["hmac"]).lower()
    except Exception as exc:  # malformed envelope
        raise SignatureError(f"malformed envelope: {exc}") from exc
    expected = hmac.new(key, raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, mac):
        raise SignatureError("HMAC verification failed")
    return json.loads(raw.decode("utf-8"))
