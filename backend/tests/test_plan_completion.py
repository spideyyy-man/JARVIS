from conftest import ScriptedLLM, make, run


def test_unfinished_plan_is_not_recorded_as_done(home, tmp_path):
    llm = ScriptedLLM([
        ("", [("create_plan", {"title": "Check", "steps": [{"title": "Inspect"}, {"title": "Report"}]})]),
        ("", [("update_plan", {"step": 1, "status": "done"})]),
        ("Finished.", []),
    ])
    j = make(home, tmp_path, providers=[llm])
    r = run(j.chat("check the disk and report"))
    task = j.db.one("SELECT status, evaluation FROM tasks WHERE id=?", (r["task_id"],))
    assert task["status"] == "incomplete"
    assert task["evaluation"]["ok"] is False
    assert task["evaluation"]["unfinished_plan_steps"] == [2]
