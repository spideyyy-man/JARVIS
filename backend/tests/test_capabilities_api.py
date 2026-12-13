import pytest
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
