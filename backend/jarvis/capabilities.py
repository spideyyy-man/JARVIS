"""Capability inventory and approval-gated installation planning.

Discovery is read-only: configuration files are parsed as data, never executed.
Installation is restricted to owner-approved, hash-verified, dependency-free universal Python wheels.
This module never starts discovered MCP servers or activates installed packages.
"""
from __future__ import annotations

import email.parser
import hashlib
import hmac
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath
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
        result, redact_next = [], False
        for item in value:
            if redact_next:
                result.append("[REDACTED]")
                redact_next = False
            elif isinstance(item, str) and re.match(r"^--?(?:token|secret|password|api[-_]?key|authorization|credential)(?:=|$)", item, re.I):
                if "=" in item:
                    result.append(item.split("=", 1)[0] + "=[REDACTED]")
                else:
                    result.append(item)
                    redact_next = True
            else:
                result.append(_safe(item))
        return result
    if isinstance(value, str):
        match = _ENV_REF.match(value.strip())
        if match:
            return "${" + match.group(1) + "}"
        # Avoid leaking inline bearer tokens and common API-key shapes.
        value = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+=*", r"\1[REDACTED]", value)
        value = re.sub(r"\b(sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{20,})\b", "[REDACTED]", value)
        value = re.sub(r"(?i)([?&](?:token|key|secret|password|signature)=)[^&#\s]+", r"\1[REDACTED]", value)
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

        self.recover_interrupted_installs()

    def recover_interrupted_installs(self) -> int:
        """Fail closed after a crash; never infer that an interrupted install is usable."""
        rows = self.app.db.query("SELECT id FROM capability_requests WHERE status='installing'")
        if not rows:
            return 0
        root = (Path(self.app.settings.data_dir) / "capabilities").resolve()
        root.mkdir(parents=True, exist_ok=True)
        for row in rows:
            request_id = row["id"]
            target = root / request_id
            if target.exists() and not target.is_symlink():
                resolved = target.resolve()
                if resolved.parent == root:
                    shutil.rmtree(resolved, ignore_errors=True)
            for partial in root.glob(f".{request_id}-*"):
                if partial.is_dir() and not partial.is_symlink() and partial.resolve().parent == root:
                    shutil.rmtree(partial, ignore_errors=True)
            self.app.db.execute(
                "UPDATE capability_requests SET status='failed', install_log=? WHERE id=? AND status='installing'",
                ("Interrupted by JARVIS shutdown or crash; partial files cleaned. Re-approval is required.", request_id))
        return len(rows)

    def uninstall(self, request_id: str, *, confirm: bool) -> dict:
        """Remove only this request's JARVIS-managed install directory after explicit confirmation."""
        if confirm is not True:
            raise ValueError("Explicit confirmation is required to uninstall this capability")
        row = self.app.db.one("SELECT * FROM capability_requests WHERE id=?", (request_id,))
        if not row:
            raise KeyError(request_id)
        if row["status"] != "installed":
            raise ValueError("Only a completed managed installation can be uninstalled")
        runtime = self.app.db.one("SELECT status FROM capability_runtimes WHERE request_id=?", (request_id,))
        if runtime and runtime["status"] in {"starting", "running", "stopping"}:
            raise ValueError("Stop the isolated runtime before uninstalling this capability")
        root = (Path(self.app.settings.data_dir) / "capabilities").resolve()
        expected = root / request_id
        if not row["install_path"]:
            raise ValueError("Recorded install path is missing")
        original = Path(row["install_path"])
        if original.is_symlink():
            raise ValueError("Refusing to uninstall through a symbolic link")
        recorded = original.resolve(strict=True)
        if recorded != expected or recorded.parent != root:
            raise ValueError("Recorded install path is outside the managed capability store")
        if not recorded.is_dir():
            raise ValueError("Managed install directory is missing; reconcile its state before uninstalling")
        shutil.rmtree(recorded)
        self.app.db.execute(
            "UPDATE capability_requests SET status='uninstalled', install_path='', install_log=? WHERE id=? AND status='installed'",
            ("Uninstalled from JARVIS-managed storage after owner confirmation.", request_id))
        for capability_row in self.app.db.query(
                "SELECT id, metadata FROM capabilities WHERE kind='python_package' AND source='PyPI'"):
            metadata = capability_row.get("metadata") or {}
            if metadata.get("install_path") == str(expected):
                self.app.db.execute("DELETE FROM capabilities WHERE id=?", (capability_row["id"],))
        self.app.audit.record(actor="user", tool="capability.uninstall", level="confirm",
                              decision="uninstalled", args={"request_id": request_id},
                              outcome="uninstalled", detail="Removed only the JARVIS-managed package directory.")
        return self.app.db.one("SELECT * FROM capability_requests WHERE id=?", (request_id,))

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
                        "command": _safe(command), "args": _safe(args if isinstance(args, list) else []),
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
        if (source != "https://pypi.org/simple" or parsed_source.scheme != "https"
                or parsed_source.hostname != "pypi.org" or parsed_source.path != "/simple"
                or parsed_source.username or parsed_source.password or parsed_source.query
                or parsed_source.fragment):
            raise ValueError("The first installer supports only https://pypi.org/simple")
        if not re.fullmatch(r"[a-fA-F0-9]{64}", integrity_sha256):
            raise ValueError("A verified SHA-256 wheel digest is required")
        if dependencies:
            raise ValueError("This installer currently accepts self-contained packages only; dependencies need separate reviewed plans")
        if risk not in {"low", "medium", "high"}:
            raise ValueError("risk must be low, medium, or high")
        if len(permissions) > 30 or any(
                not isinstance(item, str) or not re.fullmatch(r"[A-Za-z0-9:._/-]{1,128}", item)
                for item in permissions):
            raise ValueError("Permissions must be short, explicit capability labels")
        if len(dependencies) > 50:
            raise ValueError("Too many dependencies")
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


    def install(self, request_id: str) -> dict:
        """Install one approved, hash-pinned, dependency-free wheel into JARVIS-owned storage."""
        row = self.app.db.one("SELECT * FROM capability_requests WHERE id=?", (request_id,))
        if not row:
            raise KeyError(request_id)
        if row["status"] != "approved_for_install":
            raise ValueError("Only an approved installation plan can be installed")
        if row["source"] != "https://pypi.org/simple":
            raise ValueError("Unsupported package source")
        if not re.fullmatch(r"[a-fA-F0-9]{64}", row["integrity_sha256"] or ""):
            raise ValueError("Missing approved SHA-256 digest")
        claimed = self.app.db.execute(
            "UPDATE capability_requests SET status='installing' WHERE id=? AND status='approved_for_install'",
            (request_id,)).rowcount
        if not claimed:
            raise ValueError("Installation request is already processing or has changed state")

        root = Path(self.app.settings.data_dir) / "capabilities"
        final_dir = root / request_id
        temp_dir: Path | None = None
        log = ""
        published = False
        try:
            root.mkdir(parents=True, exist_ok=True)
            if final_dir.exists():
                raise ValueError("An installation directory already exists for this request")
            temp_dir = Path(tempfile.mkdtemp(prefix=f".{request_id}-", dir=root))
            wheel_dir = temp_dir / "wheelhouse"
            target_dir = temp_dir / "site-packages"
            wheel_dir.mkdir()
            safe_env = {k: v for k, v in os.environ.items()
                        if k in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR"}}
            safe_env.update({"PYTHONNOUSERSITE": "1", "PIP_CONFIG_FILE": os.devnull})
            requirement = f"{row['package']}=={row['version']}"
            download_cmd = [
                sys.executable, "-m", "pip", "--isolated", "--disable-pip-version-check",
                "--no-input", "download", "--no-deps", "--only-binary=:all:",
                "--platform", "any", "--python-version", f"{sys.version_info.major}.{sys.version_info.minor}",
                "--implementation", "py", "--abi", "none",
                "--index-url", "https://pypi.org/simple", "--dest", str(wheel_dir), requirement,
            ]
            downloaded = subprocess.run(download_cmd, cwd=str(temp_dir), env=safe_env,
                                        capture_output=True, text=True, timeout=300, shell=False)
            log = (downloaded.stdout + "\n" + downloaded.stderr)[-4000:]
            if downloaded.returncode:
                raise RuntimeError("PyPI wheel download failed: " + log[-1200:])
            wheels = list(wheel_dir.glob("*.whl"))
            if len(wheels) != 1:
                raise RuntimeError("Expected exactly one compatible wheel; refusing ambiguous artifacts")
            wheel = wheels[0]
            if wheel.stat().st_size > 100 * 1024 * 1024:
                raise RuntimeError("Wheel exceeds the 100 MB safety limit")
            digest_obj = hashlib.sha256()
            with wheel.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest_obj.update(chunk)
            digest = digest_obj.hexdigest()
            if not hmac.compare_digest(digest, row["integrity_sha256"].lower()):
                raise RuntimeError("Downloaded wheel SHA-256 does not match the approved digest")

            # Inspect metadata before unpacking; this first adapter refuses all dependencies.
            with zipfile.ZipFile(wheel) as archive:
                entries = archive.infolist()
                if len(entries) > 10000 or sum(item.file_size for item in entries) > 250 * 1024 * 1024:
                    raise RuntimeError("Wheel contents exceed safety limits")
                for item in entries:
                    member = PurePosixPath(item.filename)
                    if member.is_absolute() or ".." in member.parts or "\\" in item.filename:
                        raise RuntimeError("Wheel contains an unsafe archive path")
                    if stat.S_ISLNK(item.external_attr >> 16):
                        raise RuntimeError("Wheel contains a symbolic link")
                    if item.filename.endswith(".pth") or member.name in {"sitecustomize.py", "usercustomize.py"}:
                        raise RuntimeError("Wheel contains Python startup hooks; refusing installation")
                metadata_files = [n for n in archive.namelist() if n.endswith(".dist-info/METADATA")]
                if len(metadata_files) != 1:
                    raise RuntimeError("Wheel metadata is missing or ambiguous")
                metadata = email.parser.Parser().parsestr(
                    archive.read(metadata_files[0]).decode("utf-8", "replace"))
                norm = lambda value: re.sub(r"[-_.]+", "-", value).lower()
                if norm(metadata.get("Name", "")) != norm(row["package"]) or metadata.get("Version") != row["version"]:
                    raise RuntimeError("Wheel name/version does not match the approved plan")
                if metadata.get_all("Requires-Dist"):
                    raise RuntimeError("Wheel declares dependencies; create separately reviewed plans first")

            target_dir.mkdir()
            requirements = temp_dir / "requirements.txt"
            requirements.write_text(
                f"{row['package']}=={row['version']} --hash=sha256:{digest}\n", encoding="utf-8")
            install_cmd = [
                sys.executable, "-m", "pip", "--isolated", "--disable-pip-version-check",
                "--no-input", "install", "--no-index", "--find-links", str(wheel_dir),
                "--no-deps", "--only-binary=:all:", "--require-hashes", "--no-compile",
                "--target", str(target_dir), "-r", str(requirements),
            ]
            installed = subprocess.run(install_cmd, cwd=str(temp_dir), env=safe_env,
                                       capture_output=True, text=True, timeout=300, shell=False)
            log += "\n" + (installed.stdout + "\n" + installed.stderr)[-4000:]
            if installed.returncode:
                raise RuntimeError("Offline wheel installation failed: " + log[-1200:])
            os.replace(target_dir, final_dir)
            published = True
            now = time.time()
            self.app.db.execute(
                "UPDATE capability_requests SET status='installed', install_path=?, install_log=?, installed_at=? WHERE id=? AND status='installing'",
                (str(final_dir), _safe(log[-4000:]), now, request_id))
            self._upsert({
                "name": row["name"], "kind": "python_package", "source": "PyPI",
                "command": "", "args": [], "env": {}, "status": "installed_disabled",
                "metadata": {"package": row["package"], "version": row["version"],
                             "sha256": digest, "install_path": str(final_dir),
                             "permissions": row["permissions"]},
                "discovered": now,
            })
            self.app.audit.record(actor="user", tool="capability.install", level="confirm",
                                  decision="installed", args={"request_id": request_id,
                                  "package": row["package"], "version": row["version"],
                                  "sha256": digest}, outcome="installed",
                                  detail="Wheel unpacked into JARVIS-owned storage; not globally installed or launched.")
            return self.app.db.one("SELECT * FROM capability_requests WHERE id=?", (request_id,))
        except Exception as exc:
            if published:
                shutil.rmtree(final_dir, ignore_errors=True)
            safe_error = _safe(str(exc))[:2000]
            self.app.db.execute(
                "UPDATE capability_requests SET status='failed', install_log=? WHERE id=? AND status='installing'",
                (safe_error, request_id))
            self.app.audit.record(actor="user", tool="capability.install", level="confirm",
                                  decision="failed", args={"request_id": request_id},
                                  outcome="failed", detail=safe_error)
            raise
        finally:
            if temp_dir is not None:
                shutil.rmtree(temp_dir, ignore_errors=True)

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
