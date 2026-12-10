from pathlib import Path

from fastapi.testclient import TestClient

from jarvis.api import create_app


def register(client, agent_id="claude-code", projects=None, capabilities=None):
    response = client.post("/api/external-agents/register", json={
        "id": agent_id, "name": agent_id.title(), "kind": "coding",
        "projects": projects or ["Forge AI"], "capabilities": capabilities or ["coding", "git"],
    }, headers=client.auth_headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_agent_registration_authentication_and_revocation(jarvis):
    token = jarvis.settings.api_token()
    with TestClient(create_app(jarvis)) as client:
        client.auth_headers = {"Authorization": f"Bearer {token}"}
        created = register(client)
        agent_token = created["token"]
        assert agent_token.startswith("jv_agent_")
        assert "token_hash" not in created["agent"]
        stored = jarvis.db.one("SELECT token_hash FROM external_agents WHERE id='claude-code'")
        assert stored["token_hash"] != agent_token

        assert client.post("/api/agent/v1/heartbeat").status_code == 401
        headers = {"Authorization": f"Bearer {agent_token}"}
        assert client.post("/api/agent/v1/heartbeat", headers=headers).json()["ok"] is True
        assert client.get("/api/external-agents", headers=client.auth_headers).json()[0]["id"] == "claude-code"
        assert client.post("/api/external-agents/claude-code/revoke", headers=client.auth_headers).json()["status"] == "revoked"
        assert client.post("/api/agent/v1/heartbeat", headers=headers).status_code == 401


def test_agent_context_is_project_scoped_and_task_queue_is_not_exposed(jarvis):
    token = jarvis.settings.api_token()
    with TestClient(create_app(jarvis)) as client:
        client.auth_headers = {"Authorization": f"Bearer {token}"}
        created = register(client, projects=["Forge AI"])
        headers = {"Authorization": f"Bearer {created['token']}"}

        denied = client.post("/api/agent/v1/context", json={
            "project": "EDIT2", "query": "video pipeline",
        }, headers=headers)
        assert denied.status_code == 403

        allowed = client.post("/api/agent/v1/context", json={
            "project": "Forge AI", "query": "agent memory",
        }, headers=headers)
        assert allowed.status_code == 200
        assert allowed.json()["project"] == "Forge AI"
        assert "agent_activity" in allowed.json()

        # 405 is also acceptable for a path that has no POST handler.
        assert client.post("/api/agent/v1/tasks/claim", headers=headers).status_code in {404, 405}
        assert client.post("/api/agent/v1/events", headers=headers, json={"event_type": "agent.started"}).status_code in {404, 405}
        assert client.post("/api/agent-tasks", headers=client.auth_headers, json={}).status_code in {404, 405}


def test_external_agent_memory_proposal_is_pending_until_owner_review(jarvis):
    token = jarvis.settings.api_token()
    with TestClient(create_app(jarvis)) as client:
        client.auth_headers = {"Authorization": f"Bearer {token}"}
        created = register(client)
        headers = {"Authorization": f"Bearer {created['token']}"}

        proposal = client.post("/api/agent/v1/memory/proposals", json={
            "content": "Forge AI's engineering loop verifies changes after edits",
            "kind": "decision", "scope": "project", "project": "Forge AI",
            "confidence": 0.95, "evidence": {"source": "verified workflow implementation"},
        }, headers=headers)
        assert proposal.status_code == 200, proposal.text
        item = proposal.json()
        assert item["status"] == "proposed"
        assert item["source_agent"] == "claude-code"

        assert not jarvis.shared_memory.search("Forge AI engineering loop", project="Forge AI")
        reviewed = client.post(
            f"/api/shared-memory/{item['id']}/review",
            json={"decision": "approve", "note": "Owner-reviewed source evidence"},
            headers=client.auth_headers,
        )
        assert reviewed.status_code == 200, reviewed.text
        assert reviewed.json()["status"] == "approved"
        assert jarvis.shared_memory.search("Forge AI engineering loop", project="Forge AI")


def test_agent_memory_proposals_enforce_project_scope_and_payload_safety(jarvis):
    token = jarvis.settings.api_token()
    with TestClient(create_app(jarvis)) as client:
        client.auth_headers = {"Authorization": f"Bearer {token}"}
        created = register(client)
        headers = {"Authorization": f"Bearer {created['token']}"}

        denied = client.post("/api/agent/v1/memory/proposals", json={
            "content": "A fact from another project",
            "scope": "project", "project": "EDIT2",
        }, headers=headers)
        assert denied.status_code == 403

        secret = client.post("/api/agent/v1/memory/proposals", json={
            "content": "api_key=sk-12345678901234567890",
            "scope": "project", "project": "Forge AI",
        }, headers=headers)
        assert secret.status_code == 400

        too_large = client.post("/api/agent/v1/memory/proposals", json={
            "content": "x" * 13000, "scope": "project", "project": "Forge AI",
        }, headers=headers)
        assert too_large.status_code == 413


def test_control_plane_memory_search_uses_separate_read_only_token(jarvis, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: jarvis.settings.data_dir.parent))
    token_path = Path.home() / ".jarvis" / "integrations" / "control-plane.token"
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text("b" * 64, encoding="utf-8")

    global_item = jarvis.shared_memory.propose(
        "The owner wants approved shared memory available to WhatsApp",
        source_agent="user",
    )
    project_item = jarvis.shared_memory.propose(
        "Forge AI uses a reviewed shared memory contract",
        scope="project", project="Forge AI", source_agent="claude-code",
    )
    pending = jarvis.shared_memory.propose(
        "Forge AI unreviewed proposal must stay hidden",
        scope="project", project="Forge AI", source_agent="claude-code",
    )
    jarvis.shared_memory.review(global_item["id"], "approve")
    jarvis.shared_memory.review(project_item["id"], "approve")

    with TestClient(create_app(jarvis)) as client:
        denied = client.get("/api/integrations/control-plane/memory-search", params={"query": "shared memory"})
        assert denied.status_code == 401
        headers = {"X-Control-Plane-Token": "b" * 64}
        scoped = client.get(
            "/api/integrations/control-plane/memory-search",
            params={"query": "Forge AI shared memory", "project": "Forge AI"},
            headers=headers,
        )
        assert scoped.status_code == 200
        ids = {row["id"] for row in scoped.json()["memories"]}
        assert global_item["id"] in ids and project_item["id"] in ids
        assert pending["id"] not in ids

        global_only = client.get(
            "/api/integrations/control-plane/memory-search",
            params={"query": "Forge AI shared memory"},
            headers=headers,
        )
        assert project_item["id"] not in {row["id"] for row in global_only.json()["memories"]}

        cross_origin = client.get(
            "/api/integrations/control-plane/memory-search",
            params={"query": "shared memory"},
            headers={**headers, "Origin": "https://example.com"},
        )
        assert cross_origin.status_code == 403
        assert client.post("/api/integrations/control-plane/memory-search", headers=headers).status_code == 405
