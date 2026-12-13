"""Configuration packages: the unit of human approval.

A package is a TOML file stating which system, transactions, transport
request and literal values a run may use. A human approves the exact file
(SHA-256) with the CLI; the MCP server has no approval tool.
"""
from __future__ import annotations

import getpass
import hashlib
import json
import os
import tomllib
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

from .policy import TRANSPORT_REQUEST, PolicyViolation, field_name


@dataclass
class Change:
    object: str
    key: str
    description: str = ""
    fields: dict[str, str] = field(default_factory=dict)
    verify: dict = field(default_factory=dict)


@dataclass
class Package:
    id: str
    title: str
    sid: str
    client: str
    transactions: list[str]
    transport_request: str | None
    path: Path
    sha256: str
    description: str = ""
    expires: str | None = None
    max_saves: int = 1
    max_commands: int = 400
    allow_transport_create: bool = False
    extra_values: list[str] = field(default_factory=list)
    changes: list[Change] = field(default_factory=list)
    decisions: list[dict] = field(default_factory=list)
    stop_conditions: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> "Package":
        raw = Path(path).read_bytes()
        data = tomllib.loads(raw.decode("utf-8"))
        pkg = data.get("package", {})
        transport = data.get("transport", {})
        changes = [Change(c.get("object", ""), str(c.get("key", "")), c.get("description", ""),
                          {k.upper(): str(v) for k, v in c.get("fields", {}).items()}, c.get("verify", {}))
                   for c in data.get("changes", [])]
        obj = cls(
            id=pkg["id"], title=pkg.get("title", pkg["id"]), description=pkg.get("description", ""),
            sid=str(pkg["sid"]).upper(), client=str(pkg["client"]).zfill(3),
            transactions=[t.upper() for t in pkg.get("transactions", [])],
            transport_request=transport.get("request"),
            allow_transport_create=bool(transport.get("allow_create", False)),
            expires=str(pkg["expires"]) if "expires" in pkg else None,
            max_saves=int(pkg.get("max_saves", 1)), max_commands=int(pkg.get("max_commands", 400)),
            extra_values=[str(v) for v in data.get("values", {}).get("allowed", [])],
            changes=changes, decisions=data.get("decisions", []),
            stop_conditions=data.get("stop_conditions", {}).get("conditions", []),
            path=Path(path), sha256=hashlib.sha256(raw).hexdigest(),
        )
        obj.validate()
        return obj

    def validate(self) -> None:
        if not self.transactions:
            raise ValueError("package.transactions must not be empty")
        if self.transport_request and not TRANSPORT_REQUEST.match(self.transport_request):
            raise ValueError(f"transport.request '{self.transport_request}' is not a request number")
        if self.max_saves < 0 or self.max_saves > 50:
            raise ValueError("max_saves must be 0..50")

    def is_expired(self, today: date | None = None) -> bool:
        return bool(self.expires) and (today or date.today()) > date.fromisoformat(self.expires)

    @property
    def allowed_values(self) -> set[str]:
        vals = set(self.extra_values)
        for c in self.changes:
            vals.add(c.key)
            vals.update(c.fields.values())
        return vals

    def check_value(self, control_id: str, value: str) -> None:
        """Every literal typed during a change run must be declared in the package."""
        name = field_name(control_id).upper()
        planned = {f: v for c in self.changes for f, v in c.fields.items()}
        if name in planned:
            if value != planned[name] and value not in self.extra_values:
                raise PolicyViolation("VALUE_NOT_APPROVED",
                                      f"{name} is planned as '{planned[name]}', not '{value}'. Stop and ask.", halt=True)
            return
        if value not in self.allowed_values:
            raise PolicyViolation("VALUE_NOT_APPROVED",
                                  f"Value '{value}' for {name} is not declared in package {self.id}. "
                                  "Stop: this is outside the approved scope or an undecided business value.", halt=True)

    def summary(self) -> dict:
        return {
            "id": self.id, "title": self.title, "description": self.description,
            "system": f"{self.sid}/{self.client}", "transactions": self.transactions,
            "transport_request": self.transport_request, "max_saves": self.max_saves,
            "expires": self.expires, "sha256": self.sha256, "path": str(self.path),
            "changes": [c.__dict__ for c in self.changes], "decisions": self.decisions,
            "stop_conditions": self.stop_conditions,
        }


class ApprovalStore:
    """Approvals live in the state directory, outside the agent workspace."""

    def __init__(self, state_dir: Path):
        self.path = Path(state_dir) / "approvals.json"

    def _load(self) -> dict:
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def approve(self, pkg: Package, note: str = "") -> dict:
        data = self._load()
        rec = {"sha256": pkg.sha256, "approved_by": getpass.getuser(),
               "approved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "path": str(pkg.path), "note": note}
        data[pkg.id] = rec
        self._save(data)
        return rec

    def revoke(self, package_id: str) -> bool:
        data = self._load()
        found = data.pop(package_id, None) is not None
        self._save(data)
        return found

    def get(self, package_id: str) -> dict | None:
        return self._load().get(package_id)

    def require(self, pkg: Package) -> dict:
        rec = self.get(pkg.id)
        if not rec:
            raise PolicyViolation("PACKAGE_NOT_APPROVED",
                                  f"Package {pkg.id} has no human approval. Ask the user to run "
                                  f"'sapagent approve {pkg.path}'.")
        if rec["sha256"] != pkg.sha256:
            raise PolicyViolation("PACKAGE_CHANGED",
                                  f"Package {pkg.id} changed after approval (approved {rec['sha256'][:12]}, "
                                  f"now {pkg.sha256[:12]}). It must be re-approved.")
        if pkg.is_expired():
            raise PolicyViolation("PACKAGE_EXPIRED", f"Package {pkg.id} expired on {pkg.expires}.")
        return rec


def find_packages(packages_dir: Path) -> dict[str, Package | str]:
    found: dict[str, Package | str] = {}
    for path in sorted(Path(packages_dir).rglob("*.toml")):
        try:
            pkg = Package.load(path)
            found[pkg.id] = pkg
        except Exception as exc:  # report broken files rather than hiding them
            found[f"invalid:{path.name}"] = f"{type(exc).__name__}: {exc}"
    return found
