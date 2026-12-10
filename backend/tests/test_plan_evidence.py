import time

from conftest import ScriptedLLM, make, run
from jarvis.db import new_id
from test_plan_dependencies import setup_task


def test_three_tool_workflow_records_evidence(home, tmp_path):
    llm = ScriptedLLM([
        ("", [("create_plan", {"title": "Inspect", "steps": [
            {"title": "Disk", "required_tool": "disk_usage"},
            {"title": "System", "depends_on": [1], "required_tool": "system_stats"},
            {"title": "Processes", "depends_on": [2], "required_tool": "list_processes"}]})]),
        ("", [("disk_usage", {})]),
        ("", [("update_plan", {"step": 1, "status": "done"})]),
        ("", [("system_stats", {})]),
        ("", [("update_plan", {"step": 2, "status": "done"})]),
        ("", [("list_processes", {"limit": 3})]),
        ("", [("update_plan", {"step": 3, "status": "done"})]),
        ("Inspection complete.", []),
    ])
    j = make(home, tmp_path, providers=[llm])
    # Use the flat assistant, whose existing tool boundary includes all these read tools.
    r = run(j.agents.run("assistant", "Inspect the disk, system and processes", conversation_id=None))
    task = j.db.one("SELECT status, plan, trace FROM tasks WHERE id=?", (r.task_id,))
    assert task["status"] == "done", (task["plan"], r.errors)
    ids = {e["id"] for e in task["trace"] if e.get("kind") == "outcome" and e["ok"]}
    assert len({p["evidence_id"] for p in task["plan"]}) == 3
    assert all(p["evidence_id"] in ids for p in task["plan"])


def test_evidence_is_task_scoped_and_single_use(jarvis, ctx):
    call = setup_task(jarvis, ctx)
    async def scenario():
        assert (await call("create_plan", title="Check", steps=[
            {"title": "A", "required_tool": "disk_usage"},
            {"title": "B", "required_tool": "disk_usage", "depends_on": [1]}])).ok
        assert not (await call("update_plan", step=1, status="done", note="I did it")).ok
        jarvis.db.update("tasks", ctx.task_id, trace=[
            {"kind": "outcome", "id": "ev_bad", "at": time.time(), "ok": False, "outcome_tool": "disk_usage"}])
        assert not (await call("update_plan", step=1, status="done")).ok
        jarvis.db.update("tasks", ctx.task_id, trace=[
            {"kind": "outcome", "id": "ev_good", "at": time.time(), "ok": True, "outcome_tool": "disk_usage"}])
        assert (await call("update_plan", step=1, status="done")).ok
        assert not (await call("update_plan", step=2, status="done")).ok
    run(scenario())


def test_approval_is_not_execution(home, tmp_path):
    target = home / "approved.txt"
    llm = ScriptedLLM([
        ("", [("write_file", {"path": str(target), "content": "test"})]),
        ("Waiting for approval.", []),
    ])
    j = make(home, tmp_path, providers=[llm])
    r = run(j.agents.run("assistant", "Write a test file", conversation_id=None))
    task = j.db.one("SELECT status, evaluation, trace FROM tasks WHERE id=?", (r.task_id,))
    assert r.pending_approvals and not target.exists()
    assert task["status"] == "incomplete"
    assert task["evaluation"]["pending_approvals"] == 1
    assert not any(e["ok"] for e in task["trace"] if e.get("kind") == "outcome" and e["outcome_tool"] == "write_file")




def test_unrelated_task_approval_cannot_satisfy_plan_evidence(jarvis, ctx):
    call = setup_task(jarvis, ctx)
    async def scenario():
        assert (await call("create_plan", title="Scoped", steps=[
            {"title": "Read disk", "required_tool": "disk_usage"}])).ok
        unrelated = new_id("t_")
        now = time.time()
        jarvis.db.insert("tasks", {"id": unrelated, "conversation_id": None, "parent_id": None,
                                   "agent": "monitoring", "title": "Unrelated task", "status": "done",
                                   "plan": [], "result": "", "evaluation": {}, "trace": [],
                                   "created": now, "updated": now})
        jarvis.db.insert("approvals", {"id": new_id("ap_"), "tool": "disk_usage", "args": {},
                                       "preview": "disk usage", "agent": "monitoring", "task_id": unrelated,
                                       "conversation_id": None, "origin": {}, "status": "executed",
                                       "result": "success", "created": now, "decided": now})
        result = await call("update_plan", step=1, status="done")
        assert not result.ok and "from this task" in result.error
    run(scenario())

def test_approved_file_action_is_evidence_but_denial_is_not(jarvis, ctx, home):
    call = setup_task(jarvis, ctx)
    async def scenario():
        assert (await call("create_plan", title="Write", steps=[
            {"title": "Write file", "required_tool": "write_file"}])).ok
        denied = await call("write_file", path=str(home / "denied.txt"), content="fixture")
        assert denied.pending
        assert not (await call("update_plan", step=1, status="done")).ok
        await jarvis.executor.decide(denied.approval_id, False)
        assert not (await call("update_plan", step=1, status="done")).ok
        approved = await call("write_file", path=str(home / "approved.txt"), content="fixture")
        assert approved.pending
        outcome = await jarvis.executor.decide(approved.approval_id, True)
        assert outcome["status"] == "executed"
        assert (home / "approved.txt").read_text() == "fixture"
        assert not (home / "denied.txt").exists()
        assert (await call("update_plan", step=1, status="done")).ok
        plan = jarvis.db.one("SELECT plan FROM tasks WHERE id=?", (ctx.task_id,))["plan"]
        assert plan[0]["evidence_id"] == approved.approval_id
    run(scenario())


def test_out_of_order_evidence_is_rejected(jarvis, ctx):
    call = setup_task(jarvis, ctx)
    async def scenario():
        assert (await call("create_plan", title="Ordered", steps=[
            {"title": "First"}, {"title": "Second", "required_tool": "disk_usage", "depends_on": [1]}])).ok
        jarvis.db.update("tasks", ctx.task_id, trace=[
            {"kind": "outcome", "id": "ev_early", "at": time.time(), "ok": True, "outcome_tool": "disk_usage"}])
        assert (await call("update_plan", step=1, status="done")).ok
        assert not (await call("update_plan", step=2, status="done")).ok
        jarvis.db.update("tasks", ctx.task_id, trace=[
            {"kind": "outcome", "id": "ev_late", "at": time.time(), "ok": True, "outcome_tool": "disk_usage"}])
        assert (await call("update_plan", step=2, status="done")).ok
    run(scenario())
