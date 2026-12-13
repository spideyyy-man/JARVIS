from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from jarvis.capability_runtime_manager import CapabilityRuntimeManager


class FakeProcess:
    def __init__(self, package_dir, module, policy):
        self.package_dir = Path(package_dir)
        self.module = module
        self.policy = policy
        self.process = SimpleNamespace(returncode=None)
        self._windows_runtime = None
        self.started = False

    async def start(self):
        self.started = True
        return [{"name": "ping", "description": "health probe", "inputSchema": {
            "type": "object", "properties": {}, "required": [], "additionalProperties": False}}]

    async def stop(self):
        self.process.returncode = 0


def installed_request(jarvis, tmp_path):
    request_id = "cir_runtime_test"
    package_dir = Path(jarvis.settings.data_dir) / "capabilities" / request_id / "site-packages"
    package_dir.mkdir(parents=True)
    jarvis.db.insert("capability_requests", {
        "id": request_id, "name": "Runtime test", "package": "runtime-test", "version": "1.0.0",
        "source": "https://pypi.org/simple", "reason": "test", "permissions": [], "dependencies": [],
        "risk": "low", "status": "installed", "created": 1.0, "decided": 1.0,
        "decision_note": "approved", "integrity_sha256": "a" * 64,
        "install_path": str(package_dir.parent), "install_log": "", "installed_at": 1.0,
    })
    return request_id, package_dir


def test_runtime_inventory_is_stopped_by_default_and_never_autostarts(jarvis, tmp_path):
    request_id, _ = installed_request(jarvis, tmp_path)
    manager = CapabilityRuntimeManager(jarvis)
    created = []
    manager.process_factory = lambda *args: created.append(args)
    inventory = manager.list()
    item = next(row for row in inventory if row["id"] == request_id)
    assert item["install_status"] == "installed"
    assert item["status"] == "stopped"
    assert item["process_alive"] is False
    assert created == []


def test_owner_can_manually_start_and_stop_runtime(jarvis, tmp_path):
    request_id, package_dir = installed_request(jarvis, tmp_path)
    manager = CapabilityRuntimeManager(jarvis)
    processes = []

    def factory(*args):
        process = FakeProcess(*args)
        processes.append(process)
        return process

    manager.process_factory = factory

    async def exercise():
        started = await manager.start(request_id, "example.server")
        assert started["status"] == "running"
        assert started["module"] == "example.server"
        assert started["process_alive"] is True
        assert started["tools"][0]["name"] == "ping"
        assert processes[0].package_dir == package_dir
        stopped = await manager.stop(request_id)
        assert stopped["status"] == "stopped"
        assert stopped["process_alive"] is False

    asyncio.run(exercise())


@pytest.mark.parametrize("module", ["", "../escape", "pkg..server", "pkg;import os", "pkg.server()"])
def test_runtime_rejects_invalid_entry_modules(jarvis, tmp_path, module):
    request_id, _ = installed_request(jarvis, tmp_path)
    manager = CapabilityRuntimeManager(jarvis)
    with pytest.raises(ValueError, match="dotted Python module"):
        asyncio.run(manager.start(request_id, module))


def test_runtime_refuses_symlinked_install_path(jarvis, tmp_path):
    request_id, _ = installed_request(jarvis, tmp_path)
    root = Path(jarvis.settings.data_dir) / "capabilities"
    real = root / request_id
    link = root / "linked-runtime"
    link.symlink_to(real, target_is_directory=True)
    jarvis.db.execute("UPDATE capability_requests SET install_path=? WHERE id=?", (str(link), request_id))
    manager = CapabilityRuntimeManager(jarvis)
    with pytest.raises(ValueError, match="missing or unsafe"):
        asyncio.run(manager.start(request_id, "example.server"))


def test_runtime_manager_marks_prior_processes_stopped_after_restart(jarvis, tmp_path):
    request_id, _ = installed_request(jarvis, tmp_path)
    jarvis.db.execute(
        "INSERT INTO capability_runtimes(request_id,module,status,tools,last_error,started,stopped,updated) "
        "VALUES(?,?,'running','[]','',1,NULL,1)", (request_id, "example.server"))
    manager = CapabilityRuntimeManager(jarvis)
    item = next(row for row in manager.list() if row["id"] == request_id)
    assert item["status"] == "stopped"
    assert item["process_alive"] is False
    assert "restarted" in item["last_error"]


def test_runtime_health_marks_unexpected_process_exit_as_failed(jarvis, tmp_path):
    request_id, _ = installed_request(jarvis, tmp_path)
    manager = CapabilityRuntimeManager(jarvis)
    dead = FakeProcess(Path(jarvis.settings.data_dir), "example.server", None)
    dead.process.returncode = 9
    manager._processes[request_id] = dead
    jarvis.db.execute(
        "INSERT INTO capability_runtimes(request_id,module,status,tools,last_error,started,stopped,updated) "
        "VALUES(?,?,'running','[]','',1,NULL,1)", (request_id, "example.server"))
    item = next(row for row in manager.list() if row["id"] == request_id)
    assert item["status"] == "failed"
    assert item["process_alive"] is False
    assert "exited unexpectedly" in item["last_error"]
