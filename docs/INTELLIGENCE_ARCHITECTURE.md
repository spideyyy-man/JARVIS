# JARVIS Intelligence Architecture

**Status:** Streamlined baseline — 30 November 2026  
**Scope:** Personal assistant and approved shared-memory service.

## Product definition

JARVIS is the owner's personal assistant and shared-memory service. It complements independent tools such as Claude Code, Forge AI, EDIT2, Project OS, the WhatsApp Agent Control Plane and System Command Center. JARVIS may retain internal assistant/tool workflows for its own work; those records are not assignments to external agent runtimes.

The owner personally chooses external agents and delegates work. JARVIS does not autonomously manage or orchestrate them.

## Non-negotiable decisions

1. **Human-directed delegation.** The owner chooses the worker, defines the task and decides when it is complete.
2. **One activity source.** External-agent progress is written by agents through the existing hooks/reporter to the device-wide JSONL ledger.
3. **JARVIS is read-only toward activity.** It may show a bounded metadata-only projection of the ledger. It does not write lifecycle events or duplicate the ledger.
4. **Memory has provenance.** Every shared-memory item records source, scope, confidence, review state, timestamps and optional evidence.
5. **Proposals are not facts.** External agents can propose knowledge; the owner reviews it before it becomes retrievable.
6. **Project isolation.** Global, project and agent scopes are enforced during retrieval.
7. **Least privilege.** Shared-memory access does not grant shell, filesystem, desktop, browser or task-management permissions.
8. **Local-first and resource-aware.** Memory reads, writes and permissions must not require an LLM call. Keep local CPU/RAM usage bounded.

## Active components

### 1. Personal assistant

JARVIS handles the owner's conversations, personal memory, research, knowledge base and approved tool actions. Existing tool-execution approval, path guards and audit controls remain the execution boundary.

### 2. Shared memory

The separate shared-memory store contains durable cross-agent knowledge:

- verified project facts and current state;
- architecture decisions and constraints;
- reusable patterns and lessons;
- artifact references and evidence.

Each item has source/provenance, tags, confidence, lifecycle status and optional expiry. Search returns only approved, unexpired items. Duplicate detection and supersession preserve a clear history.

### 3. External-agent memory gateway

The gateway supports only:

- scoped agent registration and revocation;
- heartbeat / identity validation;
- approved shared-memory retrieval;
- project- or agent-scoped memory proposals.

It does not expose a task queue, task claiming, task updates, assignment, prioritization, reassignment or external-agent event publication. The old task/event database tables remain dormant for compatibility and are not dropped by this cleanup.

### 4. Existing activity ledger

The existing device system owns agent lifecycle reporting:

- hooks for Claude Code, Codex, Antigravity and Gemini CLI;
- manual/agent reporting through agent-report.ps1;
- append-only ledger at D:\spideyy\.agent-control\agent-events.jsonl.

JARVIS reads a metadata-only projection through agent_activity.py. The ledger remains the source of truth. Forge AI retains its detailed run store but reports start/done/blocked lifecycle summaries to the same JSONL ledger through agent-report.ps1. Its JARVIS integration is limited to shared-memory retrieval and proposals.

### 5. WhatsApp control-plane integration

The WhatsApp Agent Control Plane remains the status and local-assistant interface. Its buddy ask path can retrieve approved JARVIS memories through a separate local, read-only token. It cannot write or review JARVIS memory. Project-catalog approvals remain a separate, owner-controlled feature of the control plane.

## Memory lifecycle

proposed -> approved -> superseded  
proposed -> rejected

- External-agent proposals require explicit owner review.
- JARVIS may auto-review only its own proposals when they are tied to a completed JARVIS task.
- High-impact or ambiguous corrections require owner confirmation.
- Corrections supersede stale entries rather than silently erasing history.
- Retrieval excludes proposed, rejected, superseded and expired items.
- Credentials, secrets, IDs and sensitive personal data are never stored.

## Data flow

1. Owner delegates directly to an agent.
2. Agent works in its own runtime and reports progress to the shared JSONL ledger.
3. Agent requests approved memory from JARVIS within its registered project scope.
4. Agent may propose durable knowledge with evidence.
5. Owner reviews the proposal in JARVIS.
6. Once approved, the item becomes available to other authorized agents and the WhatsApp assistant.

## Security and operations

- JARVIS and all local bridges remain bound to localhost.
- Agent tokens are random, shown once and stored as hashes by JARVIS.
- Revoke an identity when its integration is retired.
- The WhatsApp control-plane token grants only the narrow memory-search route.
- Agent prompts, chat bodies, credentials and private message contents do not belong in shared memory or activity logs.
- An agent's success message is not proof of completion; verify artifacts and tests in that agent's own environment.

## Success criteria

- A verified fact proposed by one agent can be retrieved by another authorized agent with provenance.
- Project A memory is not returned for Project B.
- An external agent cannot approve its own proposal.
- JARVIS can show agent activity from the existing ledger without becoming its writer.
- JARVIS being offline does not block the agent's own work.
- Shared-memory retrieval does not require a local model call.
- Existing JARVIS chat, approval, voice, personal-memory and knowledge-base behavior remains intact.
