"""Read-only adapter for the existing Spideyy Agent Control Plane lifecycle ledger.

The JSONL ledger remains the source of truth for IDE/CLI session hooks. JARVIS consumes a
small metadata-only projection; it does not duplicate or rewrite the ledger.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path


def _key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


class AgentActivity:
    def __init__(self, allowed_roots: list[Path]):
        self.allowed_roots = [Path(p).resolve() for p in allowed_roots]
        self.explicit = os.environ.get("JARVIS_AGENT_ACTIVITY_FILE", "").strip()

    def _path(self) -> Path | None:
        if self.explicit:
            candidate = Path(self.explicit).expanduser().resolve()
            if any(candidate.is_relative_to(root) for root in self.allowed_roots):
                return candidate
            return None
        for root in self.allowed_roots:
            candidate = root / ".agent-control" / "agent-events.jsonl"
            if candidate.is_file():
                return candidate
        return None

    @staticmethod
    def _status(event: str, age: float) -> str:
        if event in {"start", "progress", "heartbeat"}:
            return "active" if age <= 600 else "stale"
        if event == "idle":
            return "idle" if age <= 43200 else "expired"
        return {
            "interrupted": "interrupted", "blocked": "blocked",
            "permission": "waiting", "done": "completed",
        }.get(event, "unknown")

    def snapshot(self, project: str = "", limit: int = 20) -> dict:
        path = self._path()
        if not path or not path.is_file():
            return {"available": False, "source": "agent-control-plane-ledger", "tasks": [], "counts": {}}
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-10000:]
        except OSError:
            return {"available": False, "source": "agent-control-plane-ledger", "tasks": [], "counts": {}}
        now = time.time()
        latest: dict[str, dict] = {}
        for line in lines:
            try:
                row = json.loads(line)
                task_id = str(row.get("task_id") or "")
                timestamp = str(row.get("timestamp") or "")
                if not task_id or not timestamp:
                    continue
                from datetime import datetime, timezone
                parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                at = parsed.timestamp()
                if task_id not in latest or at >= latest[task_id]["_at"]:
                    event = str(row.get("event") or "").lower()
                    age = now - at
                    status = "unknown" if age < -120 else self._status(event, max(0.0, age))
                    latest[task_id] = {
                        "task_id": task_id,
                        "agent": str(row.get("agent") or "Unknown")[:80],
                        "provider": str(row.get("provider") or "")[:40],
                        "app": str(row.get("app") or row.get("agent") or "Unknown")[:60],
                        "project": str(row.get("project") or "Unassigned")[:120],
                        "event": event[:24],
                        "status": status,
                        "source": str(row.get("source") or "manual")[:20],
                        "confidence": "inferred" if row.get("confidence") == "inferred" else "confirmed",
                        "updated_at": timestamp,
                        "_at": at,
                    }
            except (ValueError, TypeError, json.JSONDecodeError):
                continue
        rows = list(latest.values())
        if project:
            target = _key(project)
            leaf = _key(Path(project).name)
            rows = [r for r in rows if _key(r["project"]) in {target, leaf} or _key(Path(r["project"]).name) in {target, leaf}]
        rows = [r for r in rows if r["status"] != "expired"]
        rows.sort(key=lambda r: r["_at"], reverse=True)
        counts = {name: sum(1 for r in rows if r["status"] == name) for name in
                  ("active", "stale", "idle", "blocked", "waiting", "interrupted", "completed")}
        clean = [{k: v for k, v in row.items() if k != "_at"} for row in rows[:max(1, min(limit, 50))]]
        return {"available": True, "source": "agent-control-plane-ledger", "tasks": clean, "counts": counts}
