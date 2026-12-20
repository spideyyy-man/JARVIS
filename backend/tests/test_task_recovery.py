import asyncio
import time

from conftest import ScriptedLLM, make, run
from test_plan_dependencies import setup_task


def test_unknown_outcome_is_not_replayed(jarvis, ctx):
    setup_task(jarvis, ctx)
    trace = [{"kind": "batch_started", "batch_id": "b1", "count": 1}]
    jarvis.db.update("tasks", ctx.task_id, trace=trace)
    task = jarvis.db.one("SELECT * FROM tasks WHERE id=?", (ctx.task_id,))
    before = dict(task)
    report = jarvis.agents.recovery_status(task)
    assert report["state"] == "outcome_unknown"
    assert report["unfinished_batches"] == ["b1"]
    assert report["automatic_replay"] is False
    assert jarvis.db.one("SELECT * FROM tasks WHERE id=?", (ctx.task_id,)) == before
    jarvis.agents.active[ctx.task_id] = {}
    assert jarvis.agents.recovery_status(task)["state"] == "active"


def test_legacy_running_task_is_unconfirmed(jarvis, ctx):
    setup_task(jarvis, ctx)
    task = jarvis.db.one("SELECT * FROM tasks WHERE id=?", (ctx.task_id,))
    assert jarvis.agents.recovery_status(task)["state"] == "running_unconfirmed"


def test_cancellation_preserves_dispatch_marker(home, tmp_path, monkeypatch):
    llm = ScriptedLLM([("", [("disk_usage", {})])])
    j = make(home, tmp_path, providers=[llm])
    async def interrupted(name, args, ctx):
        task = j.db.one("SELECT * FROM tasks WHERE id=?", (ctx.task_id,))
        assert task["trace"][-1]["kind"] == "batch_started"
        raise asyncio.CancelledError()
    monkeypatch.setattr(j.executor, "call", interrupted)
    async def scenario():
        try:
            await j.agents.run("assistant", "Check disk", conversation_id=None)
        except asyncio.CancelledError:
            pass
        else:
            assert False, "Expected cancellation"
    run(scenario())
    task = j.db.one("SELECT * FROM tasks WHERE agent='assistant'")
    assert task["status"] == "cancelled"
    assert j.agents.recovery_status(task)["state"] == "outcome_unknown"


def test_completed_batch_is_not_reported_unknown(home, tmp_path):
    llm = ScriptedLLM([("", [("disk_usage", {})]), ("Done.", [])])
    j = make(home, tmp_path, providers=[llm])
    result = run(j.agents.run("assistant", "Check disk", conversation_id=None))
    task = j.db.one("SELECT * FROM tasks WHERE id=?", (result.task_id,))
    assert task["status"] == "done"
    assert j.agents.recovery_status(task)["state"] == "no_interruption_detected"
    markers = [e for e in task["trace"] if e.get("kind") in ("batch_started", "batch_finished")]
    assert [e["kind"] for e in markers] == ["batch_started", "batch_finished"]
    assert markers[0]["batch_id"] == markers[1]["batch_id"]



def test_pending_and_uncertain_approval_states(jarvis, ctx, home):
    call = setup_task(jarvis, ctx)
    async def scenario():
        queued = await call("write_file", path=str(home / "recovery.txt"), content="test")
        assert queued.pending
        jarvis.db.update("tasks", ctx.task_id, status="incomplete")
        task = jarvis.db.one("SELECT * FROM tasks WHERE id=?", (ctx.task_id,))
        assert jarvis.agents.recovery_status(task)["state"] == "waiting_approval"
        # Simulate a process stopping after claiming an approval, before a final result.
        jarvis.db.update("approvals", queued.approval_id, status="approved")
        report = jarvis.agents.recovery_status(task)
        assert report["state"] == "outcome_unknown"
        assert report["uncertain_approvals"] == [queued.approval_id]
        assert not (home / "recovery.txt").exists()
    run(scenario())


def test_recovery_api_retains_authentication(jarvis, ctx):
    from fastapi.testclient import TestClient
    from jarvis.api import create_app
    setup_task(jarvis, ctx)
    token = jarvis.settings.api_token()
    # No production service or real credentials are used.
    with TestClient(create_app(jarvis)) as client:
        url = f"/api/tasks/{ctx.task_id}"
        assert client.get(url).status_code == 401
        response = client.get(url, headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200
        assert response.json()["recovery"]["state"] == "running_unconfirmed"
        assert response.json()["recovery"]["automatic_replay"] is False


def test_resume_api_refuses_unknown_action_outcome(jarvis, ctx):
    from fastapi.testclient import TestClient
    from jarvis.api import create_app

    setup_task(jarvis, ctx)
    jarvis.db.update("tasks", ctx.task_id, status="cancelled",
                     trace=[{"kind": "batch_started", "batch_id": "uncertain-batch", "count": 1}])
    token = jarvis.settings.api_token()
    with TestClient(create_app(jarvis)) as client:
        response = client.post(f"/api/tasks/{ctx.task_id}/resume",
                               headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 409
    assert "outcome_unknown" in response.json()["detail"]


def test_resume_api_refuses_to_replay_action_tools(jarvis, ctx):
    from fastapi.testclient import TestClient
    from jarvis.api import create_app

    setup_task(jarvis, ctx)
    jarvis.db.update("tasks", ctx.task_id, status="cancelled",
                     trace=[{"step": 1, "tool": "write_file", "args": {"path": "review-before-resume.txt"}}])
    token = jarvis.settings.api_token()
    with TestClient(create_app(jarvis)) as client:
        response = client.post(f"/api/tasks/{ctx.task_id}/resume",
                               headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 409
    assert "write_file" in response.json()["detail"]


def test_resume_api_checks_delegated_subtask_actions(jarvis, ctx):
    from fastapi.testclient import TestClient
    from jarvis.api import create_app

    setup_task(jarvis, ctx)
    jarvis.db.update("tasks", ctx.task_id, status="cancelled", trace=[])
    jarvis.db.insert("tasks", {
        "id": "child-task", "conversation_id": None, "parent_id": ctx.task_id,
        "agent": "computer", "title": "Completed delegated action", "status": "done",
        "plan": [], "result": "Done", "evaluation": {},
        "trace": [{"step": 1, "tool": "write_file", "args": {"path": "child.txt"}}],
        "created": time.time(), "updated": time.time(),
    })
    token = jarvis.settings.api_token()
    with TestClient(create_app(jarvis)) as client:
        response = client.post(f"/api/tasks/{ctx.task_id}/resume",
                               headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 409
    assert "write_file" in response.json()["detail"]
