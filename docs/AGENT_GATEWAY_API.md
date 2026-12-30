# JARVIS External-Agent Memory API

**Status:** Active, memory-only interface — 30 November 2026  
**Base URL:** http://127.0.0.1:8765

## Purpose

JARVIS provides personal assistance and scoped shared memory to external agents. The owner delegates work directly in each agent's own environment.

JARVIS does not create, assign, queue, claim, prioritize, update or reassign tasks for external-agent runtimes. Its own internal assistant/tool task records are separate. It does not receive external-agent progress events. Progress is written by agents to the existing device-wide JSONL ledger and read by JARVIS as a read-only projection.

## Security model

- Owner/UI endpoints require the normal JARVIS bearer token.
- External agents use separate random bearer tokens. A token is displayed once; only its SHA-256 hash is stored.
- Revoke an agent immediately to invalidate its token.
- Each agent can retrieve global memory plus project memory for projects explicitly listed in its registration. Agent-private memory is visible only to that agent.
- External agents may propose project- or agent-scoped memories. They cannot approve them.
- External-agent proposals remain pending until the owner reviews them in JARVIS.
- The gateway exposes no shell, arbitrary filesystem, desktop, browser, task-queue or event-publication capability.
- Keep JARVIS bound to localhost. Do not expose it directly to the public internet.

## Owner endpoints

All require the normal JARVIS bearer token.

| Endpoint | Purpose |
|---|---|
| GET /api/external-agents | List registered identities (no token hashes) |
| POST /api/external-agents/register | Register a scoped memory client; returns its token once |
| POST /api/external-agents/{agent_id}/revoke | Revoke an identity |
| GET /api/agent-activity | Read-only projection of the existing JSONL activity ledger |
| POST /api/shared-memory/{memory_id}/review | Approve or reject a proposal |

Example registration body:

```json
{
  "id": "claude-code",
  "name": "Claude Code",
  "kind": "coding",
  "projects": ["Forge AI", "EDIT2"],
  "capabilities": ["coding", "git", "testing"]
}
```

The capabilities field is retained as registration metadata for compatibility; it does not grant task-claim or execution rights.

## External-agent endpoints

Every endpoint requires Authorization: Bearer jv_agent_....

| Endpoint | Purpose |
|---|---|
| POST /api/agent/v1/heartbeat | Validate identity and update last-seen |
| POST /api/agent/v1/context | Retrieve approved, project-scoped shared memory and read-only activity context |
| POST /api/agent/v1/memory/proposals | Propose a durable project or agent memory item |

### Retrieve context

```json
{
  "project": "Forge AI",
  "query": "engineering loop and current architecture",
  "limit": 8
}
```

Project names are checked against the exact normalized scopes in the agent's registration. A request for an unregistered project is rejected.

### Propose memory

```json
{
  "content": "Forge AI verifies changed files with the project's test suite.",
  "kind": "decision",
  "scope": "project",
  "project": "Forge AI",
  "confidence": 0.9,
  "tags": ["verification", "engineering-loop"],
  "evidence": {"source": "apps/api/app/agents/workflow.py"}
}
```

The proposal is stored with its source agent and optional source_task_id provenance. It remains proposed until the owner reviews it. It is not returned by normal memory search before approval.

## Progress reporting

The authoritative external-agent progress source is:

D:\spideyy\.agent-control\agent-events.jsonl

Agents report through the existing hooks or D:\spideyy\agent-report.ps1. JARVIS reads a metadata-only projection through agent_activity.py. Do not publish a second lifecycle stream to JARVIS.

Forge AI's detailed run status remains in its own run store; its lifecycle summary is written to the shared JSONL ledger through agent-report.ps1. Its JARVIS bridge is limited to memory retrieval and proposals.

## WhatsApp control-plane integration

The WhatsApp control plane has a separate read-only endpoint:

GET /api/integrations/control-plane/memory-search

It requires X-Control-Plane-Token, is restricted to local requests, returns at most five approved memories, and cannot propose, review or mutate memory. It is not the general JARVIS API token.

## Retired interface

The following external-agent coordination routes are no longer exposed:

- /api/agent-tasks
- /api/agent/v1/tasks/claim
- /api/agent/v1/tasks/{task_id}/update
- /api/agent/v1/events

The old SQLite task/event tables are left in place as dormant legacy storage. This cleanup does not delete existing database records.

## Operational rules

1. The owner chooses the agent and delegates the task.
2. The agent reports progress through the shared JSONL ledger.
3. The agent reads only approved memory within its registered project scope.
4. The agent may submit durable knowledge as a proposal.
5. The owner reviews and approves/rejects the proposal in JARVIS.
6. Revoke retired agent identities; never place agent tokens in source files, prompts or Git.
7. Use `RECOVERY.md` for WAL-safe backups, ledger reconciliation and restore/rollback procedures.
