import time
from conftest import run


def setup_task(jarvis, ctx):
    jarvis.db.insert("tasks", {"id": ctx.task_id, "agent": "test", "title": "Dependency test",
                             "status": "running", "plan": [], "created": time.time(), "updated": time.time()})
    async def call(name, **args):
        return await jarvis.executor.call(name, args, ctx)
    return call


def test_three_steps_block_and_recover(jarvis, ctx):
    call = setup_task(jarvis, ctx)
    async def scenario():
        result = await call("create_plan", title="Three steps", steps=[
            {"title": "Read"}, {"title": "Check", "depends_on": [1]},
            {"title": "Report", "depends_on": [1, 2]}])
        assert result.ok
        result = await call("update_plan", step=3, status="done")
        assert not result.ok and "blocked" in result.error
        result = await call("update_plan", step=1, status="failed")
        assert result.ok and result.data["ready_steps"] == [1]
        assert result.data["blocked_steps"] == {"2": [1], "3": [1, 2]}
        assert (await call("update_plan", step=1, status="in_progress")).ok
        result = await call("update_plan", step=1, status="done")
        assert result.ok and result.data["ready_steps"] == [2]
        assert (await call("update_plan", step=2, status="done")).ok
        result = await call("update_plan", step=3, status="done")
        assert result.ok and result.data["all_done"]
        assert not (await call("update_plan", step=1, status="failed")).ok
    run(scenario())


def test_bad_dependencies_do_not_replace_plan(jarvis, ctx):
    call = setup_task(jarvis, ctx)
    async def scenario():
        assert (await call("create_plan", title="Valid", steps=[{"title": "A"}])).ok
        for deps in ([1], [2], [0], [1, 1]):
            result = await call("create_plan", title="Invalid", steps=[{"title": "B", "depends_on": deps}])
            assert not result.ok
        assert jarvis.db.one("SELECT plan FROM tasks WHERE id=?", (ctx.task_id,))["plan"][0]["title"] == "A"
    run(scenario())


def test_skipped_prerequisite_blocks_dependents(jarvis, ctx):
    call = setup_task(jarvis, ctx)
    async def scenario():
        assert (await call("create_plan", title="Check", steps=[
            {"title": "A"}, {"title": "B", "depends_on": [1]}, {"title": "Independent"}])).ok
        assert (await call("update_plan", step=1, status="skipped")).ok
        assert not (await call("update_plan", step=2, status="in_progress")).ok
        assert (await call("update_plan", step=3, status="done")).ok
    run(scenario())
