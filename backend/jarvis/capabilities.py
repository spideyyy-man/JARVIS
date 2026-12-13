"""Capability inventory and approval-gated installation planning.

Discovery is read-only: configuration files are parsed as data, never executed.
This module deliberately does not install packages or start unknown MCP servers.
"""
from __future__ import annotations

import email.parser
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.parse import urlsplit
from typing import Any

from .db import new_id

_SECRET = re.compile(r"(token|secret|password|api[_-]?key|authorization|credential)", re.I)
_ENV_REF = re.compile(r"^\$\{([A-Z0-9_]+)\}$")


def _safe(value: Any, key: str = "") -> Any:
    if _SECRET.search(key):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(k): _safe(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [_safe(v) for v in value]
    if isinstance(value, str):
        match = _ENV_REF.match(value.strip())
        if match:
            return "${" + match.group(1) + "}"
        # Avoid leaking inline bearer tokens and common API-key shapes.
        value = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+=*", r"\1[REDACTED]", value)
        value = re.sub(r"\b(sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{20,})\b", "[REDACTED]", value)
    return value


class CapabilityManager:
    """Persistent registry for discovered tools and user-approved install plans."""

    def __init__(self, app):
        self.app = app
        app.db.execute("""CREATE TABLE IF NOT EXISTS capabilities (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, source TEXT NOT NULL,
            command TEXT DEFAULT '', args TEXT DEFAULT '[]', env TEXT DEFAULT '{}',
            status TEXT NOT NULL, metadata TEXT DEFAULT '{}', discovered REAL NOT NULL,
            UNIQUE(kind, source, name))""")
        app.db.execute("""CREATE TABLE IF NOT EXISTS capability_requests (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, package TEXT NOT NULL, version TEXT NOT NULL,
            source TEXT NOT NULL, reason TEXT NOT NULL, permissions TEXT DEFAULT '[]',
            dependencies TEXT DEFAULT '[]', risk TEXT NOT NULL, status TEXT NOT NULL,
            created REAL NOT NULL, decided REAL, decision_note TEXT DEFAULT '', integrity_sha256 TEXT DEFAULT '', install_path TEXT DEFAULT '', install_log TEXT DEFAULT '', installed_at REAL)""")
        existing = {row["name"] for row in app.db.query("PRAGMA table_info(capability_requests)")}
        for column, ddl in (("integrity_sha256", "TEXT DEFAULT ''"), ("install_path", "TEXT DEFAULT ''"),
                            ("install_log", "TEXT DEFAULT ''"), ("installed_at", "REAL")):
            if column not in existing:
                app.db.execute(f"ALTER TABLE capability_requests ADD COLUMN {column} {ddl}")

    def _upsert(self, item: dict) -> None:
        old = self.app.db.one(
            "SELECT id FROM capabilities WHERE kind=? AND source=? AND name=?",
            (item["kind"], item["source"], item["name"]))
        if old:
            self.app.db.update("capabilities", old["id"], **{k: v for k, v in item.items() if k != "id"})
        else:
            self.app.db.insert("capabilities", {"id": new_id("cap_"), **item})

    def discover(self) -> list[dict]:
        now = time.time()
        # The current in-process registry is authoritative for capabilities already loaded.
        for tool in self.app.tools.all():
            self._upsert({
                "name": tool.name, "kind": "jarvis_tool", "source": "JARVIS built-in registry",
                "command": "", "args": [], "env": {}, "status": "available",
                "metadata": {"description": tool.description, "permission_level": tool.level.value,
                             "trust_eligible": bool(tool.trust_eligible)},
                "discovered": now,
            })

        # Read known MCP configuration locations. Do not invoke commands or interpolate env values.
        candidates = {
            Path.home() / ".claude.json",
            Path.home() / ".cursor" / "mcp.json",
            Path.home() / ".config" / "claude" / "mcp.json",
            Path(os.environ.get("APPDATA", str(Path.home() / "AppData/Roaming"))) / "Claude" / "claude_desktop_config.json",
        }
        for config in sorted(candidates, key=str):
            try:
                if not config.is_file() or config.stat().st_size > 1_000_000:
                    continue
                raw = json.loads(config.read_text(encoding="utf-8"))
                servers = raw.get("mcpServers", raw.get("servers", {})) if isinstance(raw, dict) else {}
                if not isinstance(servers, dict):
                    continue
                for name, spec in servers.items():
                    if not isinstance(spec, dict):
                        continue
                    command = str(spec.get("command", ""))[:500]
                    args = spec.get("args", [])
                    env = spec.get("env", {})
                    self._upsert({
                        "name": str(name)[:160], "kind": "mcp_server", "source": str(config),
                        "command": command, "args": _safe(args if isinstance(args, list) else []),
                        "env": _safe(env if isinstance(env, dict) else {}),
                        "status": "configured",
                        "metadata": _safe({"transport": spec.get("transport", "stdio"),
                                     "url": spec.get("url", ""), "config_path": str(config)}),
                        "discovered": now,
                    })
            except (OSError, ValueError, TypeError):
                continue
        return self.list()

    def list(self) -> list[dict]:
        return self.app.db.query("SELECT * FROM capabilities ORDER BY kind, name")

    def requests(self) -> list[dict]:
        return self.app.db.query("SELECT * FROM capability_requests ORDER BY created DESC LIMIT 100")

    def request_install(self, *, name: str, package: str, version: str, source: str,
                        reason: str, permissions: list[str], dependencies: list[str],
                        risk: str, integrity_sha256: str) -> dict:
        # Require exact package/version/source provenance. Wildcards and floating tags are rejected.
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", package):
            raise ValueError("Invalid Python distribution name")
        if not re.fullmatch(r"[0-9][A-Za-z0-9.+_-]{0,63}", version):
            raise ValueError("Use an exact, pinned version (not latest, a range, or a wildcard)")
        parsed_source = urlsplit(source)
        if (parsed_source.scheme != "https" or parsed_source.hostname != "pypi.org"
                or parsed_source.path.rstrip("/") != "/simple" or parsed_source.username
                or parsed_source.password or parsed_source.query or parsed_source.fragment):
            raise ValueError("The first installer supports only https://pypi.org/simple")
        if not re.fullmatch(r"[a-fA-F0-9]{64}", integrity_sha256):
            raise ValueError("A verified SHA-256 wheel digest is required")
        if dependencies:
            raise ValueError("This installer currently accepts self-contained packages only; dependencies need separate reviewed plans")
        if risk not in {"low", "medium", "high"}:
            raise ValueError("risk must be low, medium, or high")
        if len(permissions) > 30:
            raise ValueError("Too many permissions")
        row = {
            "id": new_id("cir_"), "name": name[:160], "package": package, "version": version,
            "source": source[:500], "reason": reason[:1000], "permissions": permissions,
            "dependencies": [], "risk": risk, "status": "pending",
            "created": time.time(), "decided": None, "decision_note": "",
            "integrity_sha256": integrity_sha256.lower(), "install_path": "",
            "install_log": "", "installed_at": None,
        }
        self.app.db.insert("capability_requests", row)
        self.app.audit.record(actor="user", tool="capability.install_request", level="confirm",
                              decision="queued-for-approval", args={"name": name, "package": package,
                              "version": version, "source": source, "integrity_sha256": integrity_sha256.lower(),
                              "permissions": permissions, "risk": risk}, outcome="pending",
                              detail="Pinned Python wheel plan created; no package or command was executed.")
        self.app.bus.emit("capability.requested", request=row)
        return row

    def decide(self, request_id: str, approve: bool, note: str = "") -> dict:
        row = self.app.db.one("SELECT * FROM capability_requests WHERE id=?", (request_id,))
        if not row:
            raise KeyError(request_id)
        if row["status"] != "pending":
            raise ValueError(f"Request already {row['status']}")
        status = "approved_for_install" if approve else "rejected"
        changed = self.app.db.execute(
            "UPDATE capability_requests SET status=?, decided=?, decision_note=? WHERE id=? AND status='pending'",
            (status, time.time(), note[:500], request_id)).rowcount
        if not changed:
            raise ValueError("Request was already decided")
        self.app.audit.record(actor="user", tool="capability.install_request", level="confirm",
                              decision="approved" if approve else "denied",
                              args={"request_id": request_id}, outcome=status,
                              detail="Approval authorizes the reviewed plan only; execution is not performed by this endpoint.")
        return self.app.db.one("SELECT * FROM capability_requests WHERE id=?", (request_id,))
