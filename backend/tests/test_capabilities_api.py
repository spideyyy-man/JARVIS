import pytest
from pathlib import Path
from fastapi.testclient import TestClient

from jarvis.api import create_app


@pytest.fixture
def client(jarvis):
    token = jarvis.settings.api_token()
    with TestClient(create_app(jarvis)) as test_client:
        test_client.auth_headers = {"Authorization": f"Bearer {token}"}
        yield test_client


def test_capability_discovery_and_install_plan_approval(client, home):
    h = client.auth_headers
    inventory = client.get("/api/capabilities", headers=h)
    assert inventory.status_code == 200
    assert any(item["kind"] == "jarvis_tool" and item["status"] == "available" for item in inventory.json())

    body = {
        "name": "Example MCP", "package": "example-mcp", "version": "1.2.3",
        "source": "https://pypi.org/simple", "integrity_sha256": "a" * 64, "reason": "Need a verified integration",
        "permissions": ["filesystem:read"], "dependencies": [], "risk": "medium",
    }
    pending = client.post("/api/capabilities/requests", json=body, headers=h)
    assert pending.status_code == 200
    request = pending.json()
    assert request["status"] == "pending"
    assert client.get("/api/capabilities/requests", headers=h).json()[0]["id"] == request["id"]

    approved = client.post(f"/api/capabilities/requests/{request['id']}/decide",
                           json={"approve": True, "note": "Reviewed source and permissions"}, headers=h)
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved_for_install"
    assert approved.json()["integrity_sha256"] == "a" * 64
    pending2 = client.post("/api/capabilities/requests", json={**body, "name": "Second"}, headers=h).json()
    assert client.post(f"/api/capabilities/requests/{pending2['id']}/install", headers=h).status_code == 409
    assert client.post(f"/api/capabilities/requests/{request['id']}/decide",
                       json={"approve": True}, headers=h).status_code == 409
    assert client.post("/api/capabilities/requests", json={**body, "version": "latest"}, headers=h).status_code == 400


def test_capability_uninstall_api_requires_explicit_confirmation(client, jarvis):
    from pathlib import Path

    h = client.auth_headers
    body = {
        "name": "API uninstall test", "package": "api-uninstall-test", "version": "1.0.0",
        "source": "https://pypi.org/simple", "integrity_sha256": "c" * 64, "reason": "Test managed uninstall",
        "permissions": [], "dependencies": [], "risk": "low",
    }
    request = client.post("/api/capabilities/requests", json=body, headers=h).json()
    root = Path(jarvis.settings.data_dir) / "capabilities"
    root.mkdir(parents=True, exist_ok=True)
    install_dir = root / request["id"]
    install_dir.mkdir()
    (install_dir / "module.py").write_text("VALUE=1", encoding="utf-8")
    jarvis.db.execute(
        "UPDATE capability_requests SET status='installed', install_path=? WHERE id=?",
        (str(install_dir), request["id"]),
    )

    denied = client.post(f"/api/capabilities/requests/{request['id']}/uninstall",
                         json={"confirm": False}, headers=h)
    assert denied.status_code == 409
    assert install_dir.exists()

    removed = client.post(f"/api/capabilities/requests/{request['id']}/uninstall",
                          json={"confirm": True}, headers=h)
    assert removed.status_code == 200
    assert removed.json()["status"] == "uninstalled"
    assert not install_dir.exists()


def test_runtime_api_requires_installed_package_and_owner_action(client, jarvis, tmp_path):
    h = client.auth_headers
    pending = client.post("/api/capabilities/requests", json={
        "name": "Runtime API", "package": "runtime-api", "version": "1.0.0",
        "source": "https://pypi.org/simple", "integrity_sha256": "d" * 64,
        "reason": "test", "permissions": [], "dependencies": [], "risk": "low",
    }, headers=h).json()

    assert client.get("/api/capabilities/runtimes", headers=h).status_code == 200
    denied = client.post(
        f"/api/capabilities/requests/{pending['id']}/runtime/start",
        json={"module": "example.server"}, headers=h,
    )
    assert denied.status_code == 409

    install_dir = Path(jarvis.settings.data_dir) / "capabilities" / pending["id"]
    package_dir = install_dir / "site-packages"
    package_dir.mkdir(parents=True)
    jarvis.db.execute(
        "UPDATE capability_requests SET status='installed', install_path=? WHERE id=?",
        (str(install_dir), pending["id"]),
    )

    from types import SimpleNamespace

    class FakeProcess:
        def __init__(self, package_dir, module, policy):
            self.package_dir = package_dir
            self.module = module
            self.process = SimpleNamespace(returncode=None)
            self._windows_runtime = None

        async def start(self):
            return [{"name": "ping", "description": "probe", "inputSchema": {
                "type": "object", "properties": {}, "required": [], "additionalProperties": False}}]

        async def stop(self):
            self.process.returncode = 0

    jarvis.capability_runtime_manager.process_factory = FakeProcess
    started = client.post(
        f"/api/capabilities/requests/{pending['id']}/runtime/start",
        json={"module": "example.server"}, headers=h,
    )
    assert started.status_code == 200
    assert started.json()["status"] == "running"
    assert started.json()["tools"][0]["name"] == "ping"

    blocked_uninstall = client.post(
        f"/api/capabilities/requests/{pending['id']}/uninstall",
        json={"confirm": True}, headers=h,
    )
    assert blocked_uninstall.status_code == 409

    stopped = client.post(
        f"/api/capabilities/requests/{pending['id']}/runtime/stop", headers=h,
    )
    assert stopped.status_code == 200
    assert stopped.json()["status"] == "stopped"
