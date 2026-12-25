"""Scoped external-agent access to JARVIS shared memory.

The owner delegates work directly in the agent's own environment. This gateway
provides identity, project-scoped memory retrieval and memory proposals only.
Agent progress remains in the existing device-wide JSONL activity ledger.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time

from .db import Database

AGENT_ID = re.compile(r"^[a-z][a-z0-9-]{1,47}$")


class AgentGateway:
    def __init__(self, db: Database, shared_memory):
        self.db, self.shared_memory = db, shared_memory

    @staticmethod
    def _token_hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    @staticmethod
    def _clean(value: str, label: str, limit: int = 200) -> str:
        value = str(value or "").strip()
        if not value or len(value) > limit:
            raise ValueError(f"{label} is required and must be at most {limit} characters")
        return value

    def register(self, agent_id: str, name: str, kind: str, projects: list[str], capabilities: list[str]) -> dict:
        agent_id = self._clean(agent_id, "agent_id", 48).lower()
        if not AGENT_ID.fullmatch(agent_id):
            raise ValueError("agent_id must be a lowercase slug (letters, digits and hyphens)")
        name = self._clean(name, "name", 100)
        if kind not in {"coding", "research", "editing", "automation", "general"}:
            raise ValueError("unsupported agent kind")
        projects = list(dict.fromkeys(self._clean(p, "project", 160) for p in projects[:30]))
        if not projects:
            raise ValueError("at least one project scope is required")
        capabilities = list(dict.fromkeys(self._clean(c, "capability", 60) for c in capabilities[:30]))
        if self.db.one("SELECT id FROM external_agents WHERE id=?", (agent_id,)):
            raise ValueError(f"agent '{agent_id}' is already registered")
        token = "jv_agent_" + secrets.token_urlsafe(32)
        now = time.time()
        self.db.insert("external_agents", {
            "id": agent_id, "name": name, "kind": kind, "projects": projects, "capabilities": capabilities,
            "token_hash": self._token_hash(token), "status": "active", "created": now, "updated": now,
            "last_seen": None, "revoked_at": None,
        })
        return {
            "agent": self.public_agent(self.get(agent_id)),
            "token": token,
            "token_notice": "Shown once. Store it in the agent's local secret store; Spideyy stores only its hash.",
        }

    @staticmethod
    def public_agent(row: dict | None) -> dict:
        if not row:
            return {}
        return {k: row.get(k) for k in (
            "id", "name", "kind", "projects", "capabilities", "status", "created", "updated", "last_seen"
        )}

    def get(self, agent_id: str) -> dict | None:
        return self.db.one("SELECT * FROM external_agents WHERE id=?", (agent_id,))

    def list_agents(self) -> list[dict]:
        return [self.public_agent(row) for row in self.db.query("SELECT * FROM external_agents ORDER BY created")]

    def authenticate(self, authorization: str | None) -> dict:
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not token.startswith("jv_agent_"):
            raise PermissionError("Missing agent bearer token")
        token_hash = self._token_hash(token)
        row = self.db.one("SELECT * FROM external_agents WHERE token_hash=? AND status='active'", (token_hash,))
        if not row or not hmac.compare_digest(row["token_hash"], token_hash):
            raise PermissionError("Invalid or revoked agent token")
        now = time.time()
        self.db.update("external_agents", row["id"], last_seen=now, updated=now)
        row["last_seen"] = now
        return row

    def revoke(self, agent_id: str) -> dict:
        row = self.get(agent_id)
        if not row:
            raise ValueError("agent not found")
        self.db.update("external_agents", agent_id, status="revoked", revoked_at=time.time(), updated=time.time())
        return {"id": agent_id, "status": "revoked"}

    @staticmethod
    def _project_key(project: str) -> str:
        return re.sub(r"[^a-z0-9]+", "", str(project or "").lower())

    def require_project(self, agent: dict, project: str) -> str:
        if not project:
            raise PermissionError("A project scope is required")
        target = self._project_key(project)
        for allowed in agent.get("projects") or []:
            if target == self._project_key(allowed):
                return allowed
        raise PermissionError(f"Agent '{agent['id']}' is not authorized for project '{project}'")

    def context(self, agent: dict, project: str, query: str, limit: int = 8) -> dict:
        canonical_project = self.require_project(agent, project)
        memories = self.shared_memory.search(
            query, project=canonical_project, agent=agent["id"], limit=limit
        ) if query else []
        return {"agent": self.public_agent(agent), "project": canonical_project, "memories": memories}
