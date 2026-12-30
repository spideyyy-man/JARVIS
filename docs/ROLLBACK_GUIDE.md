# JARVIS source rollback guide
2026-12-02
- Phase 2 checkpoint: backend/jarvis/agents.py.pre-dependencies-20261202.bak.
- Phase 1 checkpoint: backend/jarvis/agents.py.pre-plan-completion-20261202.bak.
- Before rollback, preserve the current agents.py and inspect subsequent edits. Restore only the intended checkpoint to agents.py; do not reset the dirty repository.
- Remove or revert only the corresponding new regression test after reviewing it; do not delete user data.
- Compile and run focused tests, then reload through the existing controlled restart procedure.
- No database migration was introduced. See RECOVERY.md for separate database recovery.

- Phase 3 checkpoint: backend/jarvis/agents.py.pre-outcome-evidence-20261202.bak. Reverting this checkpoint restores Phase 2; remove/revert test_plan_evidence.py only after inspecting current edits.

- Phase 4: exact pre-change backups with suffix .pre-recovery-20261202.bak for agents.py, api.py, automation.py, tools/registry.py, tools/system.py, tests/test_automation.py and tests/test_robust.py. Inspect newer edits before restoring; revert only Phase 4 changes and corresponding new tests. No database migration.

- Phase 5 backups: backend/jarvis/knowledge.py.pre-query-cache-20261202.bak, shared_memory.py.pre-query-cache-20261202.bak, app.py.pre-query-cache-20261202.bak (before phase 5), and app.py.pre-instant-context-20261202.bak (before exact small-talk bypass). Restore only after preserving current edits. New tests: backend/tests/test_query_embedding_cache.py.
