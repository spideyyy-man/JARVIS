"""Isolated end-to-end test for the Windows agent hook -> report -> JSONL pipeline.

All writes happen under a temporary directory. The live device ledger and hook state are never touched.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEVICE_ROOT = Path(r"D:\spideyy")
HOOK_SOURCE = DEVICE_ROOT / "agent-hook.ps1"
REPORT_SOURCE = DEVICE_ROOT / "agent-report.ps1"
PROJECT = Path(r"D:\spideyy\Automation and Agents\Jarvis")
PRIVATE_SENTINEL = "NEVER-PERSIST-THIS-TEST-PROMPT"


def invoke(hook: Path, provider: str, lifecycle: str, event: str, session: str) -> None:
    payload = {
        "session_id": session,
        "hook_event_name": event,
        "cwd": str(PROJECT),
        "prompt": PRIVATE_SENTINEL,
    }
    result = subprocess.run(
        [
            "powershell.exe", "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-File", str(hook),
            "-Provider", provider, "-Lifecycle", lifecycle,
        ],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        timeout=25,
    )
    if result.returncode != 0:
        raise AssertionError(f"Hook exited {result.returncode}: {result.stderr[-1000:]}")


def read_ledger(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="agent-hook-e2e-") as temp:
        root = Path(temp)
        hook = root / "agent-hook.ps1"
        report = root / "agent-report.ps1"
        source = HOOK_SOURCE.read_text(encoding="utf-8")
        expected = "$root = 'D:\\spideyy'"
        if expected not in source:
            raise RuntimeError("The production hook root anchor changed; refusing to patch an unknown file")
        hook.write_text(source.replace(expected, "$root = $PSScriptRoot", 1), encoding="utf-8")
        shutil.copy2(REPORT_SOURCE, report)

        session = "fixture-" + uuid.uuid4().hex
        invoke(hook, "Claude", "Start", "UserPromptSubmit", session)
        state_files = list((root / ".agent-control" / "hook-sessions").glob("Claude-*.json"))
        if len(state_files) != 1:
            raise AssertionError("SessionStart did not create exactly one isolated hook state")
        state = json.loads(state_files[0].read_text(encoding="utf-8"))
        state["last_reported"] = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        state_files[0].write_text(json.dumps(state), encoding="utf-8")

        invoke(hook, "Claude", "Heartbeat", "PostToolUse", session)
        invoke(hook, "Claude", "Done", "Stop", session)
        invoke(hook, "Claude", "Done", "SessionEnd", session)
        ledger = root / ".agent-control" / "agent-events.jsonl"
        events = read_ledger(ledger)
        actual = [row["event"] for row in events]
        if actual != ["start", "heartbeat", "idle", "done"]:
            raise AssertionError(f"Unexpected lifecycle sequence: {actual}")
        if any(PRIVATE_SENTINEL in json.dumps(row) for row in events):
            raise AssertionError("Prompt sentinel leaked into the ledger")
        if list((root / ".agent-control" / "hook-sessions").glob("Claude-*.json")):
            raise AssertionError("Ended session state was not removed")

        # Simulate a crash-corrupted state file. The next hook must recover the session
        # using the stable session hash, then allow SessionEnd to close it.
        crash_session = "fixture-crash-" + uuid.uuid4().hex
        invoke(hook, "Claude", "Start", "UserPromptSubmit", crash_session)
        crash_state = list((root / ".agent-control" / "hook-sessions").glob("Claude-*.json"))
        if len(crash_state) != 1:
            raise AssertionError("Could not isolate crash fixture state")
        crash_task_id = json.loads(crash_state[0].read_text(encoding="utf-8"))["task_id"]
        crash_state[0].write_text("{truncated state", encoding="utf-8")
        invoke(hook, "Claude", "Heartbeat", "PostToolUse", crash_session)
        invoke(hook, "Claude", "Done", "SessionEnd", crash_session)

        events = read_ledger(ledger)
        crash_events = [row for row in events if row.get("task_id") == crash_task_id]
        if not any(row.get("event") == "start" and row.get("confidence") == "inferred" for row in crash_events):
            raise AssertionError("Corrupted hook state did not recover as an inferred start")
        if not any(row.get("event") == "done" for row in crash_events):
            raise AssertionError("Recovered session did not reach a done event")
        if any(PRIVATE_SENTINEL in p.read_text(encoding="utf-8", errors="replace")
               for p in (root / ".agent-control").rglob("*") if p.is_file()):
            raise AssertionError("Prompt sentinel leaked into isolated hook files")
        diagnostics = [json.loads(line) for line in
                       (root / ".agent-control" / "hook-diagnostics.jsonl").read_text(encoding="utf-8").splitlines()]
        outcomes = [row["result"] for row in diagnostics]
        if not any(item.startswith("reported-") for item in outcomes):
            raise AssertionError("Hook diagnostics did not record successful writes")
        if not any(row.get("event") == "done" for row in events):
            raise AssertionError("Recovered session did not write a final done event")

        print(json.dumps({
            "status": "PASS",
            "lifecycle": actual,
            "crash_state_recovered": True,
            "session_end_cleanup": True,
            "prompt_content_excluded": True,
            "isolated_temp_root": True,
            "diagnostic_events": len(diagnostics),
        }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
