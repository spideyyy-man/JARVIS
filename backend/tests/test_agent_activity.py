import json
from datetime import datetime, timedelta, timezone

from jarvis.agent_activity import AgentActivity


def stamp(minutes_ago=0):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()


def test_reads_existing_hook_ledger_as_metadata_only(tmp_path):
    control = tmp_path / ".agent-control"
    control.mkdir()
    ledger = control / "agent-events.jsonl"
    rows = [
        {"schema": 2, "timestamp": stamp(20), "event": "start", "task_id": "hook-claude-1",
         "agent": "Claude Code (abc)", "provider": "Claude", "app": "Claude Code",
         "project": "Forge AI", "detail": "PRIVATE PROMPT MUST NOT BE RETURNED"},
        {"schema": 2, "timestamp": stamp(1), "event": "heartbeat", "task_id": "hook-claude-1",
         "agent": "Claude Code (abc)", "provider": "Claude", "app": "Claude Code", "project": "Forge AI"},
        {"schema": 2, "timestamp": stamp(2), "event": "idle", "task_id": "hook-codex-2",
         "agent": "Codex (def)", "provider": "Codex", "app": "ChatGPT / Codex", "project": "EDIT2"},
    ]
    ledger.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")

    view = AgentActivity([tmp_path]).snapshot("Forge AI")
    assert view["available"] is True
    assert len(view["tasks"]) == 1
    assert view["tasks"][0]["task_id"] == "hook-claude-1"
    assert view["tasks"][0]["status"] == "active"
    assert "detail" not in view["tasks"][0]
    assert view["counts"]["active"] == 1


def test_ledger_stale_and_idle_states_and_project_isolation(tmp_path):
    control = tmp_path / ".agent-control"
    control.mkdir()
    ledger = control / "agent-events.jsonl"
    rows = [
        {"timestamp": stamp(30), "event": "progress", "task_id": "stale", "agent": "Claude", "project": "Forge AI"},
        {"timestamp": stamp(60), "event": "idle", "task_id": "idle", "agent": "Codex", "project": "Forge AI"},
        {"timestamp": stamp(1), "event": "start", "task_id": "other", "agent": "Gemini", "project": "EDIT2"},
    ]
    ledger.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    view = AgentActivity([tmp_path]).snapshot("Forge AI")
    assert {r["status"] for r in view["tasks"]} == {"stale", "idle"}
    assert view["counts"]["stale"] == 1 and view["counts"]["idle"] == 1


def test_explicit_activity_path_must_remain_inside_allowed_roots(tmp_path, monkeypatch):
    outside = tmp_path.parent / "outside-ledger.jsonl"
    outside.write_text("", encoding="utf-8")
    monkeypatch.setenv("JARVIS_AGENT_ACTIVITY_FILE", str(outside))
    assert AgentActivity([tmp_path]).snapshot()["available"] is False


def test_truncated_ledger_and_future_or_out_of_order_events_recover_safely(tmp_path):
    control = tmp_path / ".agent-control"
    control.mkdir()
    ledger = control / "agent-events.jsonl"
    rows = [
        {"timestamp": stamp(1), "event": "idle", "task_id": "ordered", "agent": "Claude", "project": "Forge AI"},
        {"timestamp": stamp(5), "event": "start", "task_id": "ordered", "agent": "Claude", "project": "Forge AI"},
        {"timestamp": stamp(-10), "event": "heartbeat", "task_id": "future", "agent": "Codex", "project": "Forge AI"},
        {"timestamp": "not-a-timestamp", "event": "start", "task_id": "invalid", "agent": "Gemini", "project": "Forge AI"},
    ]
    ledger.write_text("\n".join(json.dumps(row) for row in rows) + "\n{truncated", encoding="utf-8")

    view = AgentActivity([tmp_path]).snapshot("Forge AI")
    states = {row["task_id"]: row["status"] for row in view["tasks"]}
    assert states["ordered"] == "idle"  # newest timestamp wins, not last physical line
    assert states["future"] == "unknown"  # future events never inflate active work
    assert "invalid" not in states
    assert view["counts"]["active"] == 0
    assert view["counts"]["idle"] == 1
