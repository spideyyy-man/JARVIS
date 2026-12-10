from conftest import run
from jarvis.tools.registry import ToolContext


def test_proposals_are_not_retrievable_until_reviewed(jarvis):
    row = jarvis.shared_memory.propose(
        "Forge AI uses JARVIS shared memory for project decisions",
        scope="project", project="D:/spideyy/forge-ai", kind="decision",
        source_agent="coding", source_task_id="task-123", confidence=0.91,
        tags=["forge-ai", "architecture"], evidence={"artifact": "docs/architecture.md"},
    )
    assert row["status"] == "proposed"
    assert jarvis.shared_memory.search("Forge AI shared memory project decisions", project="D:/spideyy/forge-ai") == []
    assert jarvis.shared_memory.pending()[0]["id"] == row["id"]

    reviewed = jarvis.shared_memory.review(row["id"], "approve", reviewer="jarvis", note="Verified against project architecture")
    assert reviewed["status"] == "approved"
    assert reviewed["reviewed_by"] == "jarvis"
    assert reviewed["source_agent"] == "coding"
    assert reviewed["source_task_id"] == "task-123"

    hits = jarvis.shared_memory.search("Forge AI shared memory project decisions", project="D:/spideyy/forge-ai")
    assert hits and hits[0]["id"] == row["id"]
    assert hits[0]["scope"] == "project"
    assert hits[0]["evidence"]["artifact"] == "docs/architecture.md"
    assert jarvis.shared_memory.search("Forge AI shared memory project decisions") == []


def test_scope_visibility_isolation(jarvis):
    global_row = jarvis.shared_memory.propose("User prefers concise engineering status reports", source_agent="user")
    project_row = jarvis.shared_memory.propose(
        "EDIT2 pipeline uses transcript approval before rendering",
        scope="project", project="EDIT2", source_agent="editing-agent",
    )
    agent_row = jarvis.shared_memory.propose(
        "Coding agent prefers running focused tests before full suite",
        scope="agent", owner_agent="coding", source_agent="coding",
    )
    for row in (global_row, project_row, agent_row):
        jarvis.shared_memory.review(row["id"], "approve")

    assert any(x["id"] == global_row["id"] for x in jarvis.shared_memory.search("concise engineering status reports"))
    assert any(x["id"] == project_row["id"] for x in jarvis.shared_memory.search("transcript approval rendering", project="EDIT2"))
    assert not any(x["id"] == project_row["id"] for x in jarvis.shared_memory.search("transcript approval rendering", project="Forge AI"))
    assert any(x["id"] == agent_row["id"] for x in jarvis.shared_memory.search("focused tests", agent="coding"))
    assert not any(x["id"] == agent_row["id"] for x in jarvis.shared_memory.search("focused tests", agent="research"))


def test_duplicate_proposals_and_rejection(jarvis):
    first = jarvis.shared_memory.propose("Use SQLite WAL for durable local state", source_agent="coding")
    duplicate = jarvis.shared_memory.propose("Use SQLite WAL for durable local state", source_agent="research")
    assert duplicate["duplicate"] is True
    assert duplicate["id"] == first["id"]

    rejected = jarvis.shared_memory.propose("Never store credentials in shared memory", source_agent="coding")
    jarvis.shared_memory.review(rejected["id"], "reject", note="Policy note already exists elsewhere")
    assert all(x["id"] != rejected["id"] for x in jarvis.shared_memory.search("credentials shared memory"))


def test_approved_memory_can_be_superseded_without_erasing_provenance(jarvis):
    old = jarvis.shared_memory.propose("EDIT2 uses a two-stage rendering workflow", scope="project", project="EDIT2", source_agent="editing-agent")
    jarvis.shared_memory.review(old["id"], "approve")
    new = jarvis.shared_memory.propose("EDIT2 uses a four-stage workflow with transcript, B-roll, motion graphics and final render approvals",
                                       scope="project", project="EDIT2", source_agent="editing-agent")
    jarvis.shared_memory.review(new["id"], "approve", supersede_id=old["id"], note="Workflow expanded")
    assert jarvis.db.one("SELECT status FROM shared_memories WHERE id=?", (old["id"],))["status"] == "superseded"
    assert jarvis.db.one("SELECT status, supersedes_id FROM shared_memories WHERE id=?", (new["id"],)) == {
        "status": "approved", "supersedes_id": old["id"]
    }


def test_agent_tools_record_provenance_and_limit_review_authority(jarvis):
    jarvis.db.insert("tasks", {
        "id": "t-code", "conversation_id": "c-code", "parent_id": None, "agent": "coding",
        "title": "Record verified Sentinel finding", "status": "done", "plan": [], "result": "Verified",
        "evaluation": {}, "created": 1.0, "updated": 1.0,
    })
    ctx = ToolContext(jarvis, agent="coding", actor="agent", task_id="t-code", conversation_id="c-code")
    proposed = run(jarvis.executor.call("shared_memory_propose", {
        "content": "Sentinel Phase 10 added Python SQL construction analysis",
        "kind": "project_state", "scope": "project", "project": "Sentinel",
        "confidence": 0.95, "tags": ["sentinel", "security"],
        "evidence": {"source": "test report"},
    }, ctx))
    assert proposed.ok
    row = jarvis.db.one("SELECT source_agent, source_task_id, status FROM shared_memories WHERE id=?", (proposed.data["id"],))
    assert row == {"source_agent": "coding", "source_task_id": "t-code", "status": "proposed"}

    denied = run(jarvis.executor.call("shared_memory_review", {
        "memory_id": proposed.data["id"], "decision": "approve"
    }, ctx))
    assert not denied.ok
    assert jarvis.db.one("SELECT status FROM shared_memories WHERE id=?", (proposed.data["id"],))["status"] == "proposed"

    # Durable memory review is owner-only through the authenticated UI/API, never a model tool.
    assert "shared_memory_review" not in {tool.name for tool in jarvis.tools.all()}
    assert jarvis.db.one("SELECT status FROM shared_memories WHERE id=?", (proposed.data["id"],))["status"] == "proposed"

def test_agent_scope_cannot_supersede_another_agents_memory(jarvis):
    old = jarvis.shared_memory.propose(
        "Coding agent uses focused tests before full suite",
        scope="agent", owner_agent="coding", source_agent="coding",
    )
    jarvis.shared_memory.review(old["id"], "approve")
    new = jarvis.shared_memory.propose(
        "Research agent uses focused tests before full suite",
        scope="agent", owner_agent="research", source_agent="research",
    )
    try:
        jarvis.shared_memory.review(new["id"], "approve", supersede_id=old["id"])
        assert False, "cross-agent supersession must be rejected"
    except ValueError as exc:
        assert "different scope, project or agent" in str(exc)
    assert jarvis.db.one("SELECT status FROM shared_memories WHERE id=?", (old["id"],))["status"] == "approved"
    assert jarvis.db.one("SELECT status FROM shared_memories WHERE id=?", (new["id"],))["status"] == "proposed"


def test_failed_supersession_is_atomic_and_self_supersession_is_rejected(jarvis):
    old = jarvis.shared_memory.propose("Project uses SQLite WAL", scope="project", project="Project A", source_agent="user")
    jarvis.shared_memory.review(old["id"], "approve")
    new = jarvis.shared_memory.propose("Project uses SQLite WAL with verified backups", scope="project", project="Project A", source_agent="user")
    try:
        jarvis.shared_memory.review(new["id"], "approve", supersede_id=new["id"])
        assert False, "self-supersession must be rejected"
    except ValueError as exc:
        assert "cannot supersede itself" in str(exc)
    assert jarvis.db.one("SELECT status FROM shared_memories WHERE id=?", (old["id"],))["status"] == "approved"
    assert jarvis.db.one("SELECT status FROM shared_memories WHERE id=?", (new["id"],))["status"] == "proposed"


def test_shared_memory_rejects_secret_shaped_content_and_invalid_expiry(jarvis):
    import pytest
    with pytest.raises(ValueError, match="credentials"):
        jarvis.shared_memory.propose("Set API_KEY=sk-abcdefghijklmnopqrstuvwxyz123456", source_agent="coding")
    with pytest.raises(ValueError, match="future timestamp"):
        jarvis.shared_memory.propose("A harmless fact", source_agent="coding", expires=1)


def test_concurrent_duplicate_proposals_are_serialized(jarvis):
    from concurrent.futures import ThreadPoolExecutor
    content = "Use deterministic memory retrieval with provenance"
    with ThreadPoolExecutor(max_workers=8) as pool:
        rows = list(pool.map(lambda i: jarvis.shared_memory.propose(content, source_agent=f"agent-{i}"), range(8)))
    assert len({row["id"] for row in rows}) == 1
    assert sum(not row.get("duplicate", False) for row in rows) == 1



def test_shared_memory_hybrid_retrieval_finds_paraphrased_project_decisions(jarvis):
    right = jarvis.shared_memory.propose(
        "EDIT2 requires transcript approval before the final video render",
        scope="project", project="EDIT2", kind="constraint", source_agent="user",
        tags=["editing", "approval", "rendering"],
    )
    wrong = jarvis.shared_memory.propose(
        "Sentinel scans Python dependency manifests for known vulnerabilities",
        scope="project", project="EDIT2", kind="fact", source_agent="user",
    )
    jarvis.shared_memory.review(right["id"], "approve")
    jarvis.shared_memory.review(wrong["id"], "approve")
    hits = jarvis.shared_memory.search(
        "when can the final video be rendered after transcript sign-off?",
        project="EDIT2",
    )
    assert hits and hits[0]["id"] == right["id"]
    assert hits[0]["lexical_score"] > 0


def test_explicit_project_reference_overrides_default_memory_scope(jarvis):
    sentinel = jarvis.shared_memory.propose(
        "Sentinel uses cross-file taint analysis for Python security findings",
        scope="project", project=r"D:\spideyy\Sentinel", source_agent="user",
    )
    forge = jarvis.shared_memory.propose(
        "Forge AI uses a local-first execution manager",
        scope="project", project="D:/spideyy/Forge AI", source_agent="user",
    )
    jarvis.shared_memory.review(sentinel["id"], "approve")
    jarvis.shared_memory.review(forge["id"], "approve")

    assert jarvis.shared_memory.project_scopes(
        "What did we decide for Sentinel?", default_project="D:/spideyy/Forge AI"
    ) == [r"D:\spideyy\Sentinel"]
    assert jarvis.shared_memory.project_scopes(
        "Compare Sentinel and Forge AI", default_project="D:/spideyy/Forge AI"
    ) == [r"D:\spideyy\Sentinel", "D:/spideyy/Forge AI"]


def test_project_name_matching_does_not_confuse_edit_with_edit2(jarvis):
    edit = jarvis.shared_memory.propose(
        "EDIT is the manual video editing tool", scope="project", project="EDIT", source_agent="user"
    )
    edit2 = jarvis.shared_memory.propose(
        "EDIT2 is the autonomous AI video editing pipeline", scope="project", project="EDIT2", source_agent="user"
    )
    jarvis.shared_memory.review(edit["id"], "approve")
    jarvis.shared_memory.review(edit2["id"], "approve")
    assert jarvis.shared_memory.project_scopes("What is the status of EDIT2?") == ["EDIT2"]
    assert jarvis.shared_memory.project_scopes("What is the status of EDIT?") == ["EDIT"]
