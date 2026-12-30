import pytest
from fastapi.testclient import TestClient

from jarvis.api import create_app


@pytest.fixture
def client(jarvis):
    token = jarvis.settings.api_token()
    with TestClient(create_app(jarvis)) as c:
        c.token = token
        c.auth_headers = {"Authorization": f"Bearer {token}"}
        yield c


def test_api_requires_token_and_known_host(client):
    assert client.get("/api/status").status_code == 401
    assert client.get("/api/status", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/status", headers={**client.auth_headers, "Host": "evil.example"}).status_code == 421
    assert client.get("/api/status", headers=client.auth_headers).json()["state"] == "idle"
    assert client.get("/api/auth?token=wrong", follow_redirects=False).status_code == 401
    r = client.get(f"/api/auth?token={client.token}&next=//evil.example", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/" and "httponly" in r.headers["set-cookie"].lower() and "samesite=strict" in r.headers["set-cookie"].lower()


def test_chat_streams_over_websocket_and_approval_round_trip(client, home):
    h = client.auth_headers
    with client.websocket_connect(f"/ws?token={client.token}") as ws:
        assert ws.receive_json()["type"] == "hello"
        r = client.post("/api/chat", json={"text": "organize my downloads folder", "wait": True, "source": "voice"}, headers=h).json()
        types, deltas = [], []
        while True:
            ev = ws.receive_json()
            if ev["type"] == "metrics":
                continue
            types.append(ev["type"])
            if ev["type"] == "chat.delta":
                deltas.append(ev["text"])
            if ev["type"] == "chat.done":
                break
        assert types[0] == "chat.start" and "approval.requested" in types and "agent.status" in types and "agent.message" in types
        assert "".join(deltas).strip() == r["text"].strip()  # streamed tokens equal the final message
    pending = client.get("/api/approvals", headers=h).json()
    assert len(pending) == 1 and pending[0]["tool"] == "organize_folder" and "invoice.pdf" in pending[0]["preview"]
    done = client.post(f"/api/approvals/{pending[0]['id']}/decide", json={"approve": True}, headers=h).json()
    assert done["status"] == "executed" and (home / "Downloads" / "Documents" / "invoice.pdf").exists()
    assert client.post(f"/api/approvals/{pending[0]['id']}/decide", json={"approve": True}, headers=h).status_code == 403
    conv = client.get(f"/api/conversations/{r['conversation_id']}", headers=h).json()
    assert [m["role"] for m in conv["messages"]] == ["user", "assistant", "event"]
    assert any(a["decision"] == "approved" for a in client.get("/api/audit", headers=h).json())


def test_ws_rejects_unauthenticated(client):
    with pytest.raises(Exception):
        with client.websocket_connect("/ws"):
            pass


def test_settings_endpoints_enforce_policy(client, home):
    h = client.auth_headers
    assert client.put("/api/settings", json={"trusted_tools": ["delete_path"]}, headers=h).status_code == 403
    assert client.put("/api/settings", json={"trusted_tools": ["create_directory"]}, headers=h).json()["trusted_tools"] == ["create_directory"]
    assert client.put("/api/settings", json={"default_project": "/etc"}, headers=h).status_code == 403
    assert client.get("/api/files/read", params={"path": "/etc/passwd"}, headers=h).status_code == 403
    tools = {t["name"]: t for t in client.get("/api/tools", headers=h).json()}
    assert tools["delete_path"]["level"] == "confirm" and not tools["delete_path"]["trust_eligible"] and tools["system_stats"]["level"] == "read"


def test_voice_speech_language_setting(client):
    h = client.auth_headers
    assert client.get("/api/settings", headers=h).json()["voice"]["language"] == "auto"  # English + Tamil, follows the user
    assert client.put("/api/settings", json={"voice": {"language": "auto"}}, headers=h).status_code == 200
    assert client.put("/api/settings", json={"voice": {"language": "ta-IN"}}, headers=h).json()["voice"]["language"] == "ta-IN"
    assert client.get("/api/settings", headers=h).json()["voice"]["language"] == "ta-IN"  # persisted
    for bad in ("tamil", "ta_IN", "x" * 40, "<script>"):
        assert client.put("/api/settings", json={"voice": {"language": bad}}, headers=h).status_code == 400
    assert client.put("/api/settings", json={"voice": {"language": ""}}, headers=h).json()["voice"]["language"] == ""


def test_hotkey_asks_the_open_window_to_listen(client):
    assert client.post("/api/ui/listen").status_code == 401  # only JARVIS itself (it holds the token) may trigger this
    with client.websocket_connect(f"/ws?token={client.token}") as ws:
        assert client.post("/api/ui/listen", headers=client.auth_headers).json() == {"ok": True, "windows": 1}
        for _ in range(10):
            if ws.receive_json()["type"] == "ui.listen":
                break
        else:
            raise AssertionError("the window was not told to listen")
    assert client.get("/api/settings", headers=client.auth_headers).json()["voice"]["wake_on_start"] is True  # background assistant: listening from the start


def test_dashboard_knowledge_and_workflow_endpoints(client, home):
    h = client.auth_headers
    (home / "doc.md").write_text("# Notes\nThe deploy pipeline uses blue green releases.\n")
    assert client.post("/api/knowledge/ingest", json={"path": str(home / "doc.md"), "space": "ops"}, headers=h).json()["status"] == "indexed"
    up = client.post("/api/knowledge/upload", files={"file": ("up.txt", b"Kubernetes schedules pods onto nodes.")}, data={"space": "ops"}, headers=h).json()
    assert up["status"] == "indexed"
    hits = client.post("/api/knowledge/search", json={"query": "blue green deploy", "space": "ops"}, headers=h).json()["results"]
    assert hits[0]["title"] == "doc.md"
    wf = client.post("/api/workflows", json={"name": "stats", "schedule": {"type": "manual"}, "steps": [{"tool": "system_stats"}]}, headers=h).json()
    assert client.post(f"/api/workflows/{wf['id']}/run", headers=h).json()["status"] == "succeeded"
    assert client.post("/api/workflows", json={"name": "x", "schedule": {"type": "cron", "expr": "bad"}, "steps": [{"tool": "system_stats"}]}, headers=h).status_code == 400
    d = client.get("/api/dashboard", headers=h).json()
    assert d["metrics"]["cpu"]["cores"] >= 1 and d["workflows"][0]["name"] == "stats" and d["status"]["llm"]["degraded"]
    assert len(client.get("/api/agents", headers=h).json()) == 7
    assert client.post("/api/voice/transcribe", files={"file": ("a.wav", b"x")}, headers=h).status_code == 501


def test_personal_memory_proposals_require_owner_review(client):
    h = client.auth_headers
    assert client.post("/api/memory", json={"content": "my password is supersecret123"}, headers=h).status_code == 403
    item = client.app.state.jarvis.memory.propose(
        "The user prefers concise technical explanations", "preference", confidence=0.8,
        evidence={"source": "test", "turn": "explicit example"},
    )
    assert client.get("/api/memory", headers=h).json() == []
    pending = client.get("/api/memory/proposals", headers=h).json()
    assert pending and pending[0]["id"] == item["id"]
    assert client.get("/api/memory/proposals").status_code == 401
    reviewed = client.post(f"/api/memory/proposals/{item['id']}/review", json={"decision": "approve", "note": "Owner verified"}, headers=h)
    assert reviewed.status_code == 200 and reviewed.json()["status"] == "approved"
    assert client.get("/api/memory", headers=h).json()[0]["content"] == item["content"]
    assert client.post(f"/api/memory/proposals/{item['id']}/review", json={"decision": "approve"}, headers=h).status_code == 400


def test_shared_memory_api_proposal_review_and_scoped_search(client):
    h = client.auth_headers
    proposal = client.post("/api/shared-memory/proposals", json={
        "content": "Forge AI shares approved architecture decisions with JARVIS",
        "kind": "decision", "scope": "project", "project": "Forge AI",
        "confidence": 0.9, "tags": ["forge-ai"], "evidence": {"source": "architecture review"},
    }, headers=h)
    assert proposal.status_code == 200
    item = proposal.json()
    assert item["status"] == "proposed" and item["source_agent"] == "user"
    assert client.post("/api/shared-memory/search", json={"query": "Forge AI architecture decisions", "project": "Forge AI"}, headers=h).json()["memories"] == []
    assert any(x["id"] == item["id"] for x in client.get("/api/shared-memory/pending", headers=h).json())

    reviewed = client.post(f"/api/shared-memory/{item['id']}/review", json={"decision": "approve", "note": "Verified"}, headers=h)
    assert reviewed.status_code == 200 and reviewed.json()["status"] == "approved"
    hits = client.post("/api/shared-memory/search", json={"query": "Forge AI architecture decisions", "project": "Forge AI"}, headers=h).json()["memories"]
    assert hits and hits[0]["id"] == item["id"] and hits[0]["source_agent"] == "user"
    assert client.post("/api/shared-memory/search", json={"query": "Forge AI architecture decisions", "project": "EDIT2"}, headers=h).json()["memories"] == []
    assert client.post("/api/shared-memory/proposals", json={"content": "my password is supersecret123"}, headers=h).status_code == 400
    assert client.get("/api/shared-memory/pending").status_code == 401


def test_emergency_stop_is_authenticated_latched_and_blocks_tool_execution(client):
    import asyncio

    from jarvis.security import Level
    from jarvis.tools.registry import Tool, ToolContext

    h = client.auth_headers
    jarvis = client.app.state.jarvis
    ran = []
    jarvis.tools.register(Tool("emergency_stop_probe", "test-only probe", {}, lambda ctx: ran.append(True) or {"ran": True}, level=Level.READ))

    assert client.get("/api/status", headers=h).json()["emergency_stop"] is False
    assert client.post("/api/emergency-stop").status_code == 401
    stopped = client.post("/api/emergency-stop", headers=h)
    assert stopped.status_code == 200 and stopped.json()["stopped"] is True
    assert client.get("/api/status", headers=h).json()["emergency_stop"] is True

    blocked = asyncio.run(jarvis.executor.call("emergency_stop_probe", {}, ToolContext(jarvis)))
    assert not blocked.ok and "emergency stop is active" in blocked.error.lower() and ran == []

    assert client.post("/api/emergency-stop/reset").status_code == 401
    reset = client.post("/api/emergency-stop/reset", headers=h)
    assert reset.status_code == 200 and reset.json()["stopped"] is False
    allowed = asyncio.run(jarvis.executor.call("emergency_stop_probe", {}, ToolContext(jarvis)))
    assert allowed.ok and ran == [True]


def test_emergency_stop_cannot_reset_while_tool_worker_is_exiting(client):
    jarvis = client.app.state.jarvis
    jarvis.emergency_stop_event.set()
    jarvis.executor._active_enter()
    try:
        assert client.post("/api/emergency-stop/reset", headers=client.auth_headers).status_code == 403
        assert jarvis.emergency_stop_event.is_set()
    finally:
        jarvis.executor._active_exit()
    assert client.post("/api/emergency-stop/reset", headers=client.auth_headers).json() == {"stopped": False}


def test_duplicate_pending_approval_reuses_existing_card(client):
    import time

    from jarvis.security import Level
    from jarvis.tools.registry import Tool, ToolContext

    jarvis = client.app.state.jarvis
    now = time.time()
    jarvis.db.insert("conversations", {"id": "c_duplicate_pending", "title": "duplicate test", "summary": "", "created": now, "updated": now})
    tool = Tool("duplicate_pending_probe", "test-only action", {}, lambda ctx: {"ran": True}, level=Level.CONFIRM, preview=lambda _args: "Run the test action")
    jarvis.tools.register(tool)
    ctx = ToolContext(jarvis, agent="computer", conversation_id="c_duplicate_pending")

    first = jarvis.executor._queue(tool, {}, ctx, "test")
    second = jarvis.executor._queue(tool, {}, ctx, "test")
    assert first.pending and second.pending and first.approval_id == second.approval_id
    assert jarvis.db.one("SELECT COUNT(*) AS n FROM approvals WHERE conversation_id=? AND status='pending'", ("c_duplicate_pending",))["n"] == 1


def test_concurrent_duplicate_approval_requests_are_serialized(client):
    from concurrent.futures import ThreadPoolExecutor
    import time

    from jarvis.security import Level
    from jarvis.tools.registry import Tool, ToolContext

    jarvis = client.app.state.jarvis
    now = time.time()
    cid = "c_concurrent_duplicate_pending"
    jarvis.db.insert("conversations", {"id": cid, "title": "concurrent duplicate test", "summary": "", "created": now, "updated": now})
    tool = Tool("concurrent_duplicate_probe", "test-only action", {}, lambda ctx: {"ran": True},
                level=Level.CONFIRM, preview=lambda _args: "Run the concurrent test action")
    jarvis.tools.register(tool)
    ctx = ToolContext(jarvis, agent="computer", conversation_id=cid)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _index: jarvis.executor._queue(tool, {}, ctx, "test"), range(16)))

    ids = {result.approval_id for result in results}
    assert len(ids) == 1 and None not in ids
    assert jarvis.db.one("SELECT COUNT(*) AS n FROM approvals WHERE conversation_id=? AND status='pending'", (cid,))["n"] == 1


def test_approval_after_emergency_stop_does_not_resume_automation_or_chat(client, monkeypatch):
    import asyncio
    import time

    from jarvis.tools.registry import ToolResult

    jarvis = client.app.state.jarvis
    cid = "c_approval_after_stop"
    now = time.time()
    jarvis.db.insert("conversations", {"id": cid, "title": "stopped approval test", "summary": "", "created": now, "updated": now})
    called = []

    async def resume_automation(_approval, _result):
        called.append("automation")

    monkeypatch.setattr(jarvis.automation, "on_approval", resume_automation)
    jarvis.emergency_stop_event.set()
    try:
        asyncio.run(jarvis.on_approval_decided({
            "id": "ap_after_stop", "tool": "test_action", "status": "failed",
            "preview": "Run test action", "conversation_id": cid,
        }, ToolResult(False, error="Emergency stop active")))
        assert called == []
        assert not jarvis._background
        assert jarvis.db.one("SELECT COUNT(*) AS n FROM messages WHERE conversation_id=? AND role='event'", (cid,))["n"] == 1
    finally:
        jarvis.emergency_stop_event.clear()
