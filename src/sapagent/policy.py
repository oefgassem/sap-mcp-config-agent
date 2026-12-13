"""Server-side sandbox enforcement and configuration loading."""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

MODES = ("read", "navigate", "change")

# Transactions the server never opens, whatever the package says. The Windows
# agent carries its own copy of the transport/security subset.
DEFAULT_BLOCKED_TRANSACTIONS = [
    # transport release / import / organizer
    "STMS", "STMS_IMPORT", "STMS_QA", "SE01", "SE03", "SE09", "SE10", "SE06", "SCC1",
    # client / system administration
    "SCC4", "SCC5", "SCCL", "SCC9", "RZ10", "RZ11", "RZ04", "SM59", "SM69", "SM49", "SICF", "STRUST",
    # users and authorizations
    "SU01", "SU10", "SU02", "SU03", "SU24", "SU25", "PFCG", "SUIM_CHANGE",
    # arbitrary program / code execution and development
    "SE38", "SA38", "SE37", "SE24", "SE80", "SE11_CHANGE", "SE93", "SM36", "SM37_CHANGE", "SE14",
    # direct table maintenance outside customizing views
    "SE16N_EDIT", "SM31",
]

DEFAULT_DENY_PATTERNS = [
    r"delet", r"l[öo]sch", r"\bremove\b", r"entfern",
    r"releas", r"freigeb", r"\bimport", r"\breset\b", r"zurücksetz",
    r"initiali[sz]", r"reorgani", r"archiv", r"\bpost\b", r"\bbuchen\b",
    r"mass change", r"massenpflege",
]
DEFAULT_SAVE_PATTERNS = [r"\bsave\b", r"sichern", r"speichern", r"activat", r"aktivier"]
DEFAULT_TRANSPORT_CREATE_PATTERNS = [r"create request", r"new request", r"auftrag anlegen", r"neuer auftrag"]
DEFAULT_HALT_PATTERNS = [
    r"cross-client", r"client-independent", r"mandantenübergreifend", r"mandantenunabhängig",
    r"data will be lost", r"daten gehen verloren", r"unsaved data",
    r"not authori[sz]ed", r"no authori[sz]ation", r"keine berechtigung",
    r"runtime error", r"laufzeitfehler", r"short dump",
    r"scripting.*(disabled|read.only)",
    r"really delete", r"wirklich löschen",
]
TRANSPORT_FIELD = re.compile(r"TRKORR|KO008|STRKORR", re.I)
TRANSPORT_REQUEST = re.compile(r"^[A-Z0-9]{3}K9\d{5}$")
TCODE = re.compile(r"^(/[A-Z0-9]{1,10}/)?[A-Z0-9_]{2,20}$")
EASY_ACCESS = {"SESSION_MANAGER", "S000", "SMEN"}

NAMED_KEYS = {
    "enter": 0, "help": 1, "choose": 2, "back": 3, "value_help": 4, "execute": 8,
    "save": 11, "cancel": 12, "exit": 15, "find": 71,
    "first_page": 80, "page_up": 81, "page_down": 82, "last_page": 83,
}


class PolicyViolation(Exception):
    """Raised when a request is outside the approved sandbox scope."""

    def __init__(self, code: str, message: str, halt: bool = False):
        super().__init__(message)
        self.code = code
        self.halt = halt


@dataclass
class SystemEntry:
    sid: str
    client: str
    role: str = "sandbox"
    description: str = ""


@dataclass
class Policy:
    bridge_dir: Path
    state_dir: Path
    key_file: Path
    packages_dir: Path
    playbooks_dir: Path
    max_mode: str = "navigate"
    command_timeout_s: float = 30.0
    result_grace_s: float = 10.0
    read_retries: int = 2
    max_retries_per_step: int = 3
    max_tree_nodes: int = 2500
    systems: list[SystemEntry] = field(default_factory=list)
    production_sids: list[str] = field(default_factory=list)
    blocked_transactions: list[str] = field(default_factory=lambda: list(DEFAULT_BLOCKED_TRANSACTIONS))
    navigate_allowlist: list[str] = field(default_factory=list)
    execute_allowed_transactions: list[str] = field(default_factory=lambda: ["SE16", "SE16H", "SE16N", "SE11", "SM30", "SPRO"])
    deny_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_DENY_PATTERNS))
    save_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_SAVE_PATTERNS))
    transport_create_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_TRANSPORT_CREATE_PATTERNS))
    halt_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_HALT_PATTERNS))
    production_title_pattern: str = r"\b(PRD|PROD|Production|Produktiv)\b"

    # ------------------------------------------------------------------
    @classmethod
    def load(cls, path: Path) -> "Policy":
        path = Path(path).expanduser().resolve()
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        base = path.parent

        def p(value: str, default: str) -> Path:
            raw = Path(str(value or default)).expanduser()
            return raw if raw.is_absolute() else (base / raw).resolve()

        srv = data.get("server", {})
        safety = data.get("safety", {})
        pol = cls(
            bridge_dir=p(srv.get("bridge_dir"), "~/SapBridge"),
            state_dir=p(srv.get("state_dir"), "~/.sapagent"),
            key_file=p(srv.get("key_file"), "~/.sapagent/bridge.key"),
            packages_dir=p(srv.get("packages_dir"), "../packages"),
            playbooks_dir=p(srv.get("playbooks_dir"), "../playbooks"),
        )
        for name in ("max_mode", "command_timeout_s", "result_grace_s", "read_retries",
                     "max_retries_per_step", "max_tree_nodes"):
            if name in srv:
                setattr(pol, name, srv[name])
        if pol.max_mode not in MODES:
            raise ValueError(f"max_mode must be one of {MODES}")
        pol.systems = [SystemEntry(str(s["sid"]).upper(), str(s["client"]).zfill(3),
                                   s.get("role", "sandbox"), s.get("description", ""))
                       for s in data.get("systems", [])]
        for name in ("production_sids", "navigate_allowlist", "execute_allowed_transactions",
                     "production_title_pattern"):
            if name in safety:
                setattr(pol, name, safety[name])
        # Lists that extend the built-in defaults (config can add, never remove).
        for name in ("blocked_transactions", "deny_patterns", "save_patterns",
                     "transport_create_patterns", "halt_patterns"):
            extra = safety.get(f"extra_{name}", [])
            setattr(pol, name, getattr(pol, name) + list(extra))
        pol.production_sids = [s.upper() for s in pol.production_sids]
        pol.blocked_transactions = [t.upper() for t in pol.blocked_transactions]
        return pol

    # ------------------------------------------------------------------
    def mode_allows(self, wanted: str) -> bool:
        return MODES.index(wanted) <= MODES.index(self.max_mode)

    def require_mode(self, wanted: str) -> None:
        if not self.mode_allows(wanted):
            raise PolicyViolation("MODE_DISABLED",
                                  f"Operation needs '{wanted}' mode but server max_mode is '{self.max_mode}'.")

    def check_system(self, sid: str, client: str, title: str = "") -> SystemEntry:
        sid, client = (sid or "").upper(), str(client or "").zfill(3)
        if sid in self.production_sids:
            raise PolicyViolation("PRODUCTION_SYSTEM", f"{sid} is listed as a production system. Stop.", halt=True)
        if title and self.production_title_pattern and re.search(self.production_title_pattern, title, re.I):
            raise PolicyViolation("PRODUCTION_SUSPECTED",
                                  f"Window title '{title}' looks like a production system. Stop.", halt=True)
        for entry in self.systems:
            if entry.sid == sid and entry.client == client:
                if entry.role != "sandbox":
                    raise PolicyViolation("NOT_SANDBOX", f"{sid}/{client} has role '{entry.role}', not sandbox.", halt=True)
                return entry
        raise PolicyViolation("SYSTEM_NOT_APPROVED",
                              f"{sid}/{client} is not in the approved sandbox list. Stop.", halt=True)

    def check_transaction(self, tcode: str, package_transactions: list[str] | None) -> str:
        tcode = (tcode or "").strip().upper()
        if tcode.startswith("/N") or tcode.startswith("/O"):
            tcode = tcode[2:]
        if not TCODE.match(tcode):
            raise PolicyViolation("INVALID_TCODE", f"'{tcode}' is not a plain transaction code.")
        if tcode in self.blocked_transactions:
            raise PolicyViolation("BLOCKED_TRANSACTION",
                                  f"{tcode} is blocked by server policy (transport, security or code execution).")
        if package_transactions is not None:
            allowed = {t.upper() for t in package_transactions} | EASY_ACCESS
            if tcode not in allowed and tcode not in {t.upper() for t in self.navigate_allowlist}:
                raise PolicyViolation("OUT_OF_SCOPE_TRANSACTION",
                                      f"{tcode} is not in the approved package transactions {sorted(allowed - EASY_ACCESS)}.")
        elif self.navigate_allowlist and tcode not in {t.upper() for t in self.navigate_allowlist} | EASY_ACCESS:
            raise PolicyViolation("NOT_IN_NAVIGATE_ALLOWLIST", f"{tcode} is not in safety.navigate_allowlist.")
        return tcode

    def halt_reason(self, texts: list[str]) -> str | None:
        for text in texts:
            for pat in self.halt_patterns:
                if text and re.search(pat, text, re.I):
                    return f"'{text}' matched stop pattern /{pat}/"
        return None

    def guard(self, allow_save: bool, allow_transport_create: bool = False) -> dict:
        deny = list(self.deny_patterns)
        if not allow_transport_create:
            deny += self.transport_create_patterns
        return {"deny": deny, "save": list(self.save_patterns), "allow_save": allow_save}


def field_name(control_id: str) -> str:
    """'wnd[0]/usr/ctxtV_T052-ZTERM' -> 'V_T052-ZTERM'; table cells lose their [col,row] suffix."""
    last = control_id.rstrip("/").split("/")[-1]
    last = re.sub(r"\[\d+(,\d+)?\]$", "", last)
    return re.sub(r"^(txt|ctxt|chk|rad|cmb|pwd|lbl|btn|tab|tbl|shell|cntl)", "", last)
