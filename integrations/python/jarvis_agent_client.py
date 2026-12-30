"""Minimal standard-library client for JARVIS scoped shared memory."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request


class JarvisAgentClient:
    def __init__(self, agent_token: str | None = None, base_url: str | None = None, timeout: float = 12):
        self.base_url = (base_url or os.environ.get("JARVIS_BASE_URL", "http://127.0.0.1:8765")).rstrip("/")
        self.token = agent_token or os.environ.get("JARVIS_AGENT_TOKEN", "")
        if not self.token:
            raise ValueError("JARVIS_AGENT_TOKEN is required")
        self.timeout = timeout

    def _post(self, path: str, payload: dict | None = None) -> dict:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            method="POST",
            headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read(40000)
                return json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read(4000).decode("utf-8", "replace")
            raise RuntimeError(f"JARVIS HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Cannot reach JARVIS at {self.base_url}: {exc.reason}") from exc

    def heartbeat(self) -> dict:
        return self._post("/api/agent/v1/heartbeat")

    def get_context(self, project: str, query: str = "", limit: int = 8) -> dict:
        return self._post("/api/agent/v1/context", {
            "project": project, "query": query, "limit": limit,
        })

    def propose_memory(
        self,
        content: str,
        project: str,
        *,
        source_task_id: str = "",
        kind: str = "fact",
        confidence: float = 0.7,
        tags: list[str] | None = None,
        evidence: dict | None = None,
    ) -> dict:
        return self._post("/api/agent/v1/memory/proposals", {
            "content": content,
            "kind": kind,
            "scope": "project",
            "project": project,
            "task_id": source_task_id,
            "confidence": confidence,
            "tags": tags or [],
            "evidence": evidence or {},
        })
