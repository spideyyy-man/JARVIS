"""Provenance-aware shared memory for JARVIS and connected agents.

Personal memories remain in knowledge.Memory. This store is for cross-agent operational
knowledge: project facts, decisions, constraints, lessons and artifact references.
Proposals are excluded from normal retrieval until JARVIS reviews them.
"""
from __future__ import annotations

import json
import math
import re
import time
from typing import Any

import numpy as np

from .db import Database, new_id
from .knowledge import QueryEmbeddingCache, lexical_scores
from .security import looks_secret

KINDS = {"fact", "decision", "constraint", "lesson", "pattern", "project_state", "artifact"}
SCOPES = {"global", "project", "agent"}
STATUSES = {"proposed", "approved", "rejected", "superseded"}


class SharedMemory:
    def __init__(self, db: Database, embedder):
        self.db, self.embedder = db, embedder

    @staticmethod
    def _clean(value: str, limit: int, label: str) -> str:
        value = str(value or "").strip()
        if not value:
            raise ValueError(f"{label} is required")
        if len(value) > limit:
            raise ValueError(f"{label} must be {limit} characters or fewer")
        return value

    def propose(
        self,
        content: str,
        *,
        kind: str = "fact",
        scope: str = "global",
        project: str = "",
        owner_agent: str = "",
        source_agent: str = "unknown",
        source_task_id: str = "",
        source_conversation_id: str = "",
        confidence: float = 0.5,
        tags: list[str] | None = None,
        evidence: dict[str, Any] | None = None,
        expires: float | None = None,
    ) -> dict:
        content = self._clean(content, 4000, "content")
        if looks_secret(content):
            raise ValueError("Shared memory cannot contain credentials or secret-shaped values")
        if kind not in KINDS:
            raise ValueError(f"kind must be one of: {', '.join(sorted(KINDS))}")
        if scope not in SCOPES:
            raise ValueError(f"scope must be one of: {', '.join(sorted(SCOPES))}")
        project = self._clean(project, 160, "project") if project else ""
        owner_agent = self._clean(owner_agent, 80, "owner_agent") if owner_agent else ""
        if scope == "project" and not project:
            raise ValueError("project is required for project-scoped memory")
        if scope == "agent" and not owner_agent:
            raise ValueError("owner_agent is required for agent-scoped memory")
        confidence = float(confidence)
        if not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0:
            raise ValueError("confidence must be between 0 and 1")
        if tags is not None and not isinstance(tags, list):
            raise ValueError("tags must be a list")
        if evidence is not None and not isinstance(evidence, dict):
            raise ValueError("evidence must be an object")
        clean_tags = list(dict.fromkeys(self._clean(t, 40, "tag") for t in (tags or [])[:20]))
        evidence = evidence or {}
        if looks_secret(json.dumps({"evidence": evidence, "tags": clean_tags}, ensure_ascii=False, default=str)):
            raise ValueError("Shared memory evidence cannot contain credentials or secret-shaped values")
        source_agent = self._clean(source_agent, 80, "source_agent")
        source_task_id = str(source_task_id or "").strip()[:160]
        source_conversation_id = str(source_conversation_id or "").strip()[:160]
        if expires is not None:
            expires = float(expires)
            if not math.isfinite(expires) or expires <= time.time():
                raise ValueError("expires must be a future timestamp")
        vector = self.embedder.embed([content])[0].astype(np.float32)

        now = time.time()
        row = {
            "id": new_id("sm_"), "scope": scope, "project": project, "owner_agent": owner_agent,
            "kind": kind, "content": content, "tags": clean_tags, "evidence": evidence,
            "source_agent": source_agent, "source_task_id": source_task_id, "source_conversation_id": source_conversation_id,
            "confidence": confidence, "status": "proposed", "created": now, "updated": now,
            "reviewed_by": "", "reviewed_at": None, "review_note": "", "supersedes_id": "", "expires": expires,
            "vector": vector.tobytes(),
        }

        # Serialize duplicate detection and insertion. Two agents proposing the same item at once
        # must not create duplicate durable records.
        with self.db._lock:
            conn = self.db._conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                duplicate = conn.execute(
                    "SELECT id, status FROM shared_memories WHERE lower(content)=lower(?) AND scope=? AND project=? AND owner_agent=? "
                    "AND status IN ('proposed','approved') ORDER BY created DESC LIMIT 1",
                    (content, scope, project, owner_agent),
                ).fetchone()
                if duplicate:
                    conn.execute("COMMIT")
                    return {"id": duplicate["id"], "status": duplicate["status"], "duplicate": True}
                self.db.insert("shared_memories", row)
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        return {k: v for k, v in row.items() if k != "vector"}

    def search(self, query: str, *, project: str = "", agent: str = "", limit: int = 8, query_vector: np.ndarray | None = None,
               query_cache: QueryEmbeddingCache | None = None) -> list[dict]:
        """Retrieve approved memories with lexical + vector evidence, without weakening scope rules.

        Hash embeddings are useful for cheap overlap but can rank collisions above the right memory.
        IDF-weighted lexical relevance provides an independent signal and makes tags searchable.
        """
        query = self._clean(query, 1000, "query")
        limit = max(1, min(int(limit), 20))
        clauses = ["status='approved'", "(expires IS NULL OR expires>?)"]
        params: list[Any] = [time.time()]
        visibility = ["scope='global'"]
        if project:
            visibility.append("(scope='project' AND project=?)")
            params.append(project)
        if agent:
            visibility.append("(scope='agent' AND owner_agent=?)")
            params.append(agent)
        clauses.append("(" + " OR ".join(visibility) + ")")
        sql = (
            "SELECT id, scope, project, owner_agent, kind, content, tags, evidence, source_agent, source_task_id, "
            "source_conversation_id, confidence, status, created, updated, vector FROM shared_memories WHERE "
            + " AND ".join(clauses)
        )
        with self.db._lock:
            rows = [dict(r) for r in self.db._conn.execute(sql, params).fetchall()]
        if not rows:
            return []
        decoded = []
        for row in rows:
            raw = row.pop("vector", None)
            for key in ("tags", "evidence"):
                try:
                    row[key] = json.loads(row.get(key) or ("[]" if key == "tags" else "{}"))
                except (TypeError, ValueError):
                    row[key] = [] if key == "tags" else {}
            decoded.append((row, raw))
        lexical = lexical_scores(query, [row["content"] + " " + " ".join(row["tags"]) for row, _ in decoded])
        if query_vector is not None:
            qvec = np.asarray(query_vector, dtype=np.float32)
        elif query_cache is not None:
            qvec = query_cache.get(self.embedder, query)
        else:
            qvec = self.embedder.embed([query])[0]
        scored = []
        for (row, raw), lex in zip(decoded, lexical):
            sim = 0.0
            if raw:
                vec = np.frombuffer(raw, dtype=np.float32)
                if vec.shape == qvec.shape:
                    sim = float(vec @ qvec)
            # A hashing collision alone is not enough to retrieve an unrelated project decision.
            if lex < 0.12 and sim < 0.18:
                continue
            relevance = 0.65 * lex + 0.35 * max(0.0, sim) + 0.02 * float(row["confidence"])
            scored.append({**row, "similarity": round(sim, 3), "lexical_score": round(lex, 3),
                           "relevance": round(relevance, 4)})
        return sorted(scored, key=lambda r: (r["relevance"], r["updated"]), reverse=True)[:limit]

    def project_scopes(self, query: str, *, default_project: str = "", limit: int = 3) -> list[str]:
        """Resolve explicitly mentioned project names to their stored scope keys.

        A default project must not hide another project the user named in the current request.
        Only approved project-memory scopes are considered; this does not scan arbitrary folders.
        """
        rows = self.db.query(
            "SELECT DISTINCT project FROM shared_memories WHERE scope='project' AND status='approved' "
            "AND (expires IS NULL OR expires>?) AND project<>''",
            (time.time(),),
        )
        text = str(query or "").lower()
        matches = []
        for row in rows:
            project = str(row["project"])
            alias = project.rstrip("/").rsplit("/", 1)[-1].rsplit(chr(92), 1)[-1].strip()
            aliases = [project.strip().lower(), alias.lower()]
            positions = []
            for candidate in set(aliases):
                if len(candidate) < 2:
                    continue
                match = re.search(rf"(?<![a-z0-9]){re.escape(candidate)}(?![a-z0-9])", text)
                if match:
                    positions.append(match.start())
            if positions:
                matches.append((min(positions), -len(alias), project))
        if matches:
            ordered = []
            for _pos, _length, project in sorted(matches):
                if project not in ordered:
                    ordered.append(project)
            return ordered[:max(1, min(int(limit), 8))]
        return [default_project] if default_project else [""]

    def pending(self, limit: int = 50) -> list[dict]:
        return self.db.query(
            "SELECT id, scope, project, owner_agent, kind, content, tags, evidence, source_agent, source_task_id, "
            "source_conversation_id, confidence, status, created FROM shared_memories WHERE status='proposed' "
            "ORDER BY created DESC LIMIT ?", (max(1, min(int(limit), 100)),)
        )

    def review(self, memory_id: str, decision: str, *, reviewer: str = "jarvis", note: str = "", supersede_id: str = "") -> dict:
        if decision not in {"approve", "reject"}:
            raise ValueError("decision must be approve or reject")
        reviewer = self._clean(reviewer, 80, "reviewer")
        note = str(note or "")[:500]
        with self.db._lock:
            conn = self.db._conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("SELECT * FROM shared_memories WHERE id=?", (memory_id,)).fetchone()
                if not row:
                    raise ValueError("shared memory item not found")
                row = dict(row)
                if row["status"] != "proposed":
                    raise ValueError(f"cannot review an item with status '{row['status']}'")
                now = time.time()
                status = "approved" if decision == "approve" else "rejected"
                if decision == "approve" and supersede_id:
                    if supersede_id == memory_id:
                        raise ValueError("a memory item cannot supersede itself")
                    old = conn.execute(
                        "SELECT id, status, scope, project, owner_agent FROM shared_memories WHERE id=?",
                        (supersede_id,),
                    ).fetchone()
                    if not old or old["status"] != "approved":
                        raise ValueError("superseded item must be an existing approved memory")
                    if (old["scope"], old["project"], old["owner_agent"]) != (
                        row["scope"], row["project"], row["owner_agent"]
                    ):
                        raise ValueError("cannot supersede memory from a different scope, project or agent")
                    conn.execute(
                        "UPDATE shared_memories SET status='superseded', updated=?, review_note=? WHERE id=? AND status='approved'",
                        (now, f"Superseded by {memory_id}", supersede_id),
                    )
                conn.execute(
                    "UPDATE shared_memories SET status=?, reviewed_by=?, reviewed_at=?, review_note=?, supersedes_id=?, updated=? "
                    "WHERE id=? AND status='proposed'",
                    (status, reviewer, now, note, supersede_id if decision == "approve" else "", now, memory_id),
                )
                result = conn.execute(
                    "SELECT id, scope, project, owner_agent, kind, content, tags, evidence, source_agent, source_task_id, "
                    "source_conversation_id, confidence, status, reviewed_by, reviewed_at, review_note, supersedes_id, "
                    "created, updated FROM shared_memories WHERE id=?",
                    (memory_id,),
                ).fetchone()
                conn.execute("COMMIT")
                return self.db._decode(dict(result))
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
