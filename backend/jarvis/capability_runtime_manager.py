"""Owner-controlled lifecycle for isolated, installed MCP capabilities.

Runtimes are never started at application boot and are never registered with the
main tool executor. The owner must explicitly start each process from the API/UI.
"""
from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from typing import Callable

from .capability_runtime import IsolatedMCPProcess, RuntimePolicy


class CapabilityRuntimeManager:
    def __init__(self, app, process_factory: Callable = IsolatedMCPProcess):
        self.app = app
        self.process_factory = process_factory
        self._processes: dict[str, IsolatedMCPProcess] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        app.db.execute("""CREATE TABLE IF NOT EXISTS capability_runtimes (
            request_id TEXT PRIMARY KEY, module TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'stopped', tools TEXT NOT NULL DEFAULT '[]',
            last_error TEXT NOT NULL DEFAULT '', started REAL, stopped REAL,
            updated REAL NOT NULL)""")
        # A previous process cannot survive a clean host restart safely. Never auto-start.
        app.db.execute(
            "UPDATE capability_runtimes SET status='stopped', tools='[]', stopped=?, "
            "last_error=CASE WHEN status='running' THEN 'JARVIS restarted; owner must start it again.' ELSE last_error END, updated=? "
            "WHERE status IN ('starting','running','stopping')",
            (time.time(), time.time()),
        )

    def _lock(self, request_id: str) -> asyncio.Lock:
        return self._locks.setdefault(request_id, asyncio.Lock())

    def _request(self, request_id: str) -> dict:
        row = self.app.db.one("SELECT * FROM capability_requests WHERE id=?", (request_id,))
        if not row:
            raise KeyError(request_id)
        if row["status"] != "installed":
            raise ValueError("Only installed capabilities can be started")
        root = (Path(self.app.settings.data_dir) / "capabilities").resolve()
        recorded = Path(row["install_path"])
        if not row["install_path"] or recorded.is_symlink():
            raise ValueError("The managed install path is missing or unsafe")
        resolved = recorded.resolve(strict=True)
        expected = root / request_id
        if resolved != expected or resolved.parent != root or not resolved.is_dir():
            raise ValueError("The managed install path failed integrity checks")
        package_dir = resolved / "site-packages"
        if package_dir.is_symlink() or not package_dir.is_dir() or package_dir.resolve().parent != resolved:
            raise ValueError("The installed package directory is missing or unsafe")
        return {**row, "package_dir": package_dir}

    def _is_alive(self, request_id: str) -> bool:
        process = self._processes.get(request_id)
        if process is None:
            return False
        if process._windows_runtime is not None:
            return bool(process._windows_runtime.is_running)
        return bool(process.process and process.process.returncode is None)

    def list(self) -> list[dict]:
        installed = self.app.db.query(
            "SELECT id, name, package, version, status, install_path FROM capability_requests "
            "WHERE status IN ('installed','uninstalled') ORDER BY created DESC LIMIT 100")
        output = []
        for item in installed:
            runtime = self.app.db.one("SELECT * FROM capability_runtimes WHERE request_id=?", (item["id"],))
            if runtime:
                import json
                try:
                    tools = json.loads(runtime["tools"])
                except (TypeError, ValueError):
                    tools = []
                alive = self._is_alive(item["id"])
                if runtime["status"] == "running" and not alive:
                    runtime["status"] = "failed"
                    runtime["last_error"] = "Runtime process exited unexpectedly; owner must review and restart it."
                    self.app.db.execute(
                        "UPDATE capability_runtimes SET status='failed',tools='[]',last_error=?,updated=? WHERE request_id=? AND status='running'",
                        (runtime["last_error"], time.time(), item["id"]))
                    tools = []
                output.append({**item, **runtime, "install_status": item["status"], "tools": tools,
                               "process_alive": alive})
            else:
                output.append({**item, "install_status": item["status"], "module": "", "status": "stopped", "tools": [],
                               "last_error": "", "started": None, "stopped": None, "process_alive": False})
        return output

    async def start(self, request_id: str, module: str) -> dict:
        if not isinstance(module, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*){0,15}", module):
            raise ValueError("Enter a valid dotted Python module name (for example: package.server)")
        async with self._lock(request_id):
            row = self._request(request_id)
            existing = self._processes.get(request_id)
            if existing is not None:
                if self._is_alive(request_id):
                    raise ValueError("Capability runtime is already running; stop it before changing its entry module")
                await existing.stop()
                self._processes.pop(request_id, None)
            now = time.time()
            self.app.db.execute(
                "INSERT INTO capability_runtimes(request_id,module,status,tools,last_error,started,stopped,updated) "
                "VALUES(?,?,'starting','[]','',NULL,NULL,?) ON CONFLICT(request_id) DO UPDATE SET "
                "module=excluded.module,status='starting',tools='[]',last_error='',updated=excluded.updated",
                (request_id, module, now))
            process = self.process_factory(row["package_dir"], module, RuntimePolicy())
            self._processes[request_id] = process
            try:
                tools = await process.start()
                self.app.db.execute(
                    "UPDATE capability_runtimes SET status='running',tools=?,last_error='',started=?,updated=? WHERE request_id=?",
                    (__import__("json").dumps(tools), now, time.time(), request_id))
                self.app.audit.record(actor="user", tool="capability.runtime.start", level="confirm",
                                      decision="owner-started", args={"request_id": request_id, "module": module},
                                      outcome="running", detail="Isolated MCP runtime started manually; not registered in the main tool executor.")
            except Exception as exc:
                try:
                    await process.stop()
                finally:
                    self._processes.pop(request_id, None)
                    self.app.db.execute(
                        "UPDATE capability_runtimes SET status='failed',tools='[]',last_error=?,updated=? WHERE request_id=?",
                        (str(exc)[:1000], time.time(), request_id))
                raise
            return next(item for item in self.list() if item["id"] == request_id)

    async def stop(self, request_id: str) -> dict:
        async with self._lock(request_id):
            row = self.app.db.one("SELECT * FROM capability_runtimes WHERE request_id=?", (request_id,))
            if not row:
                raise KeyError(request_id)
            process = self._processes.pop(request_id, None)
            self.app.db.execute(
                "UPDATE capability_runtimes SET status='stopping',updated=? WHERE request_id=?",
                (time.time(), request_id))
            try:
                if process:
                    await process.stop()
            except Exception as exc:
                now = time.time()
                self.app.db.execute(
                    "UPDATE capability_runtimes SET status='failed',tools='[]',last_error=?,stopped=?,updated=? WHERE request_id=?",
                    (f"Runtime stop failed: {str(exc)[:800]}", now, now, request_id))
                raise
            now = time.time()
            self.app.db.execute(
                "UPDATE capability_runtimes SET status='stopped',tools='[]',last_error='',stopped=?,updated=? WHERE request_id=?",
                (now, now, request_id))
            self.app.audit.record(actor="user", tool="capability.runtime.stop", level="confirm",
                                  decision="owner-stopped", args={"request_id": request_id},
                                  outcome="stopped", detail="Isolated MCP process tree stopped.")
            return next((item for item in self.list() if item["id"] == request_id), {"request_id": request_id, "status": "stopped"})

    async def stop_all(self) -> None:
        for request_id in list(self._processes):
            try:
                await self.stop(request_id)
            except Exception:
                # Continue shutdown; the OS adapter also owns kill-on-close cleanup.
                self._processes.pop(request_id, None)
