# JARVIS and Agent Control Plane Recovery Runbook

**Last verified:** 2026-12-01  
**Scope:** JARVIS SQLite database, external-agent lifecycle ledger, hook diagnostics and project catalog snapshots.

## 1. Source-of-truth boundaries

- D:\spideyy\.agent-control\agent-events.jsonl is the canonical external agent lifecycle ledger. Claude, Codex, Antigravity and Gemini hooks plus manual agent reports append events here.
- JARVIS agent_activity.py reads a metadata-only projection of that ledger. It does not duplicate lifecycle events into SQLite.
- JARVIS tasks and agent_messages are its internal orchestration records; they are a separate data domain.
- external_agent_tasks and external_agent_events are dormant legacy tables. The current external-agent gateway is memory-only and does not queue, claim or publish task events. Do not merge these tables with the lifecycle ledger.
- The dashboard's process observer is context only; it must never be counted as confirmed work.

## 2. Create and verify a backup

Run from D:\spideyy\Automation and Agents\Jarvis:

    backend\.venv\Scripts\python.exe scripts\backup_and_recovery_drill.py

Optional backup destination:

    backend\.venv\Scripts\python.exe scripts\backup_and_recovery_drill.py --backup-root D:\spideyy\_backups

The script:
- Uses SQLite's online backup API for the live WAL database; it never copies the live .db file directly.
- Captures the activity ledger, hook diagnostics, hook session state, project catalog and project registry.
- Writes a SHA-256 and byte count for each artifact in manifest.json.
- Verifies SQLite integrity, foreign-key checks and table counts.
- Records valid/malformed JSONL line counts and lifecycle counts.
- Runs an isolated restore, corrupt-backup rejection, rollback and re-apply drill in a temporary directory.
- Excludes API tokens, .env, browser profiles, private WhatsApp data and other credentials.

The script does not restore over the live database and does not schedule itself. Keep the backup directory and manifest together.

## 3. Restore drill versus production restore

The automated drill is deliberately isolated. A PASS proves that the backup is readable, a corrupt candidate is rejected before replacing the target, the staged restore matches the backup's table counts, and a rollback copy can recover the previous target.

A production restore is a separate, owner-controlled operation:

1. Stop JARVIS and any process using %USERPROFILE%\.jarvis\jarvis.db. Stop hook-producing AI apps before restoring the JSONL ledger.
2. Select a backup directory and verify its manifest.json and SHA-256 values. Do not use a directory without a complete manifest.
3. Move the current jarvis.db, jarvis.db-wal and jarvis.db-shm (if present) into a timestamped rollback directory. Do not delete them.
4. Copy the verified standalone jarvis.db from the backup into %USERPROFILE%\.jarvis\jarvis.db.
5. Run PRAGMA integrity_check and PRAGMA foreign_key_check against the restored database before restarting JARVIS.
6. Restore agent-events.jsonl, hook diagnostics and hook-session state only if those artifacts also need recovery. Preserve the current files in the rollback directory first; stop hooks so no append races occur.
7. Start JARVIS and run backend\.venv\Scripts\python.exe -m jarvis.doctor from the Jarvis project root with PYTHONPATH=backend.
8. If verification fails, stop JARVIS again and restore the original database and its matching WAL/SHM sidecars from the rollback directory.

**Never restore a live SQLite database by copying over it.** The verified backup is standalone (journal_mode=delete); the live database remains in WAL mode.

## 4. Ledger recovery and reconciliation

- Treat the JSONL file as an append-only event history, not a relational task database.
- A malformed/truncated final line is ignored by the readers; preserve the original file and record the malformed-line count before any repair.
- The newest valid timestamp per task_id determines the visible state. Future-dated events more than two minutes ahead are unknown, not active.
- JARVIS returns only task/session metadata. It does not expose prompts, transcripts, tool arguments, window titles or raw event details.
- Do not reconcile by matching agent names or project names alone. Use the stable task_id; internal JARVIS task IDs remain separate.
- Dormant legacy external-agent tables are retained for compatibility and are not authoritative.

## 5. Latest verification record — 2026-12-01

- JARVIS full backend suite after ledger hardening: **631 passed, 4 skipped, 0 failed** (635 collected; 561.87 seconds).
- Focused ledger/gateway regression after future-timestamp and truncated-line hardening: **9 passed**.
- Agent Control Plane Node tests: **14 passed, 0 failed**.
- Isolated PowerShell hook integration: **PASS** for start -> heartbeat -> idle -> done, corrupted state recovery, session cleanup and prompt exclusion.
- Live source audit: Claude, Codex, Antigravity and Gemini hook configurations present; Codex hook trust entries present. One Antigravity lock-timeout occurred in the last 24 hours; Gemini and Claude had no recent hook signal at audit time.
- SQLite live integrity: ok; foreign-key violations: 0.
- Backup/restore/rollback drill: **PASS**; live database not modified.

The latest backup path is recorded in the AI Engineering Ecosystem recovery evidence. Re-run the full backend suite after any subsequent changes before marking the hardening release fully green.
